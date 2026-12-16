-- Dedicated integration DB schema. No operational or accounting mutations.
BEGIN;
CREATE TABLE IF NOT EXISTS commerce_inbox (
  provider text NOT NULL, site_key text NOT NULL, event_id text NOT NULL,
  external_order_id text NOT NULL, revision bigint NOT NULL,
  payload jsonb NOT NULL, raw_body bytea NOT NULL, received_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(provider,site_key,event_id)
);
CREATE TABLE IF NOT EXISTS commerce_delivery (
  provider text NOT NULL, site_key text NOT NULL, event_id text NOT NULL,
  state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','leased','done','dead')),
  attempts integer NOT NULL DEFAULT 0, next_attempt_at timestamptz NOT NULL DEFAULT now(),
  lease_token text, lease_until timestamptz, last_error text,
  mp_receipt jsonb, erp_receipt jsonb,
  PRIMARY KEY(provider,site_key,event_id),
  FOREIGN KEY(provider,site_key,event_id) REFERENCES commerce_inbox(provider,site_key,event_id)
);
CREATE INDEX IF NOT EXISTS commerce_delivery_ready ON commerce_delivery(state,next_attempt_at);
ALTER TABLE commerce_delivery
  ADD COLUMN IF NOT EXISTS financial_attempts integer NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS financial_next_attempt_at timestamptz,
  ADD COLUMN IF NOT EXISTS financial_lease_token text,
  ADD COLUMN IF NOT EXISTS financial_lease_until timestamptz,
  ADD COLUMN IF NOT EXISTS financial_completed_at timestamptz;
CREATE INDEX IF NOT EXISTS commerce_inbox_order_receipts
  ON commerce_inbox(provider,site_key,external_order_id,received_at,event_id);
CREATE TABLE IF NOT EXISTS commerce_operator_decisions (
  decision_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  provider text NOT NULL,
  site_key text NOT NULL,
  external_order_id text NOT NULL,
  revision bigint NOT NULL,
  event_id text NOT NULL,
  commercial_sha256 text,
  blocker_code text NOT NULL,
  decision text NOT NULL,
  treatment text,
  policy_id text NOT NULL,
  policy_version integer NOT NULL,
  policy_reference text NOT NULL,
  actor text NOT NULL,
  actor_roles jsonb NOT NULL DEFAULT '[]'::jsonb,
  reason text NOT NULL,
  supporting_reference text,
  status text NOT NULL DEFAULT 'approved' CHECK (status IN ('approved', 'escalated', 'superseded')),
  outcome text NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending', 'processing', 'completed', 'failed', 'escalated', 'superseded')),
  outcome_detail jsonb,
  decided_at timestamptz NOT NULL DEFAULT now(),
  outcome_updated_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (provider, site_key, event_id) REFERENCES commerce_inbox(provider, site_key, event_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS commerce_operator_decisions_active_receipt
  ON commerce_operator_decisions(provider, site_key, external_order_id, revision, event_id)
  WHERE status IN ('approved', 'escalated');
CREATE INDEX IF NOT EXISTS commerce_operator_decisions_order_idx
  ON commerce_operator_decisions(provider, site_key, external_order_id, decided_at DESC);

CREATE OR REPLACE FUNCTION public.commerce_operator_record_decision(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  v_provider text := p->>'provider';
  v_site text := p->>'site_key';
  v_order text := p->>'external_order_id';
  v_rev bigint := (p->>'revision')::bigint;
  v_event text := p->>'event_id';
  v_digest text := NULLIF(p->>'commercial_sha256', '');
  v_status text := p->>'status';
  v_target record;
  v_existing public.commerce_operator_decisions%ROWTYPE;
  v_saved public.commerce_operator_decisions%ROWTYPE;
  v_outcome text;
BEGIN
  IF v_status NOT IN ('approved', 'escalated') THEN
    RAISE EXCEPTION 'Invalid operator decision status';
  END IF;
  IF coalesce(p->>'decision', '') NOT IN (
    'approve_owner_gift', 'approve_promotional_distribution',
    'approve_shipping_exception', 'escalate_administrator'
  ) THEN
    RAISE EXCEPTION 'Invalid operator decision type';
  END IF;
  IF NULLIF(p->>'treatment', '') IS NOT NULL
     AND (p->>'treatment') NOT IN ('owner_distribution', 'promotional_expense', 'shipping_policy_exception') THEN
    RAISE EXCEPTION 'Invalid operator decision treatment';
  END IF;
  IF lower(trim(coalesce(p->>'actor', ''))) IN ('', 'system')
     OR length(trim(coalesce(p->>'reason', ''))) < 3 THEN
    RAISE EXCEPTION 'Verified operator actor and reason required';
  END IF;
  SELECT i.revision, i.received_at, d.state, d.financial_completed_at
    INTO v_target
  FROM public.commerce_inbox i
  JOIN public.commerce_delivery d USING (provider, site_key, event_id)
  WHERE i.provider = v_provider AND i.site_key = v_site
    AND i.external_order_id = v_order AND i.event_id = v_event
  FOR UPDATE OF i, d;

  IF NOT FOUND OR v_target.revision <> v_rev THEN
    RAISE EXCEPTION 'STALE_ORDER_REVISION: Order revision or receipt no longer matches';
  END IF;

  IF v_target.financial_completed_at IS NOT NULL THEN
    RAISE EXCEPTION 'ALREADY_COMPLETED: Order financial admission is already complete';
  END IF;

  IF EXISTS (
    SELECT 1 FROM public.commerce_inbox n
    WHERE n.provider = v_provider AND n.site_key = v_site AND n.external_order_id = v_order
      AND (n.revision, n.received_at, n.event_id) > (v_target.revision, v_target.received_at, v_event)
  ) THEN
    RAISE EXCEPTION 'STALE_ORDER_REVISION: A newer WooCommerce order revision has arrived';
  END IF;

  SELECT * INTO v_existing
  FROM public.commerce_operator_decisions
  WHERE provider = v_provider AND site_key = v_site AND external_order_id = v_order
    AND revision = v_rev AND event_id = v_event AND status IN ('approved', 'escalated')
  LIMIT 1;

  IF FOUND THEN
    IF v_existing.decision = (p->>'decision')
       AND v_existing.policy_id = (p->>'policy_id')
       AND v_existing.policy_version = (p->>'policy_version')::integer
       AND v_existing.treatment IS NOT DISTINCT FROM NULLIF(p->>'treatment', '')
       AND v_existing.commercial_sha256 IS NOT DISTINCT FROM v_digest THEN
      RETURN jsonb_build_object(
        'outcome', 'duplicate',
        'decision', jsonb_build_object(
          'decision_id', v_existing.decision_id::text,
          'provider', v_existing.provider,
          'site_key', v_existing.site_key,
          'external_order_id', v_existing.external_order_id,
          'revision', v_existing.revision,
          'event_id', v_existing.event_id,
          'commercial_sha256', v_existing.commercial_sha256,
          'blocker_code', v_existing.blocker_code,
          'decision', v_existing.decision,
          'treatment', v_existing.treatment,
          'policy_id', v_existing.policy_id,
          'policy_version', v_existing.policy_version,
          'policy_reference', v_existing.policy_reference,
          'actor', v_existing.actor,
          'actor_roles', v_existing.actor_roles,
          'reason', v_existing.reason,
          'supporting_reference', v_existing.supporting_reference,
          'status', v_existing.status,
          'outcome', v_existing.outcome,
          'outcome_detail', v_existing.outcome_detail,
          'decided_at', to_char(v_existing.decided_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
          'outcome_updated_at', to_char(v_existing.outcome_updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
        )
      );
    END IF;
    RAISE EXCEPTION 'DECISION_CONFLICT: A different operator decision already exists for this receipt';
  END IF;

  UPDATE public.commerce_operator_decisions
  SET status = 'superseded', outcome = 'superseded', outcome_updated_at = now()
  WHERE provider = v_provider AND site_key = v_site AND external_order_id = v_order
    AND status = 'approved' AND outcome IN ('pending', 'processing');

  v_outcome := CASE WHEN v_status = 'approved' THEN 'pending' ELSE 'escalated' END;
  INSERT INTO public.commerce_operator_decisions(
    provider, site_key, external_order_id, revision, event_id, commercial_sha256,
    blocker_code, decision, treatment, policy_id, policy_version, policy_reference,
    actor, actor_roles, reason, supporting_reference, status, outcome
  ) VALUES (
    v_provider, v_site, v_order, v_rev, v_event, v_digest,
    p->>'blocker_code', p->>'decision', NULLIF(p->>'treatment', ''),
    p->>'policy_id', (p->>'policy_version')::integer, p->>'policy_reference',
    p->>'actor', coalesce(p->'actor_roles', '[]'::jsonb), p->>'reason',
    NULLIF(p->>'supporting_reference', ''), v_status, v_outcome
  ) RETURNING * INTO v_saved;

  IF v_status = 'approved' THEN
    IF v_target.state IN ('dead', 'pending') THEN
      UPDATE public.commerce_delivery
      SET state = 'pending', attempts = 0, next_attempt_at = now(), last_error = NULL
      WHERE provider = v_provider AND site_key = v_site AND event_id = v_event;
    ELSIF v_target.state = 'done' AND v_target.financial_completed_at IS NULL THEN
      UPDATE public.commerce_delivery
      SET financial_attempts = 0, last_error = NULL, financial_next_attempt_at = NULL,
          financial_lease_token = NULL, financial_lease_until = NULL
      WHERE provider = v_provider AND site_key = v_site AND event_id = v_event;
    END IF;
  ELSIF v_target.state <> 'done' THEN
    UPDATE public.commerce_delivery
    SET state = 'dead', last_error = 'operator_escalated_review',
        lease_token = NULL, lease_until = NULL
    WHERE provider = v_provider AND site_key = v_site AND event_id = v_event;
  END IF;

  RETURN jsonb_build_object(
    'outcome', 'accepted',
    'decision', jsonb_build_object(
      'decision_id', v_saved.decision_id::text,
      'provider', v_saved.provider,
      'site_key', v_saved.site_key,
      'external_order_id', v_saved.external_order_id,
      'revision', v_saved.revision,
      'event_id', v_saved.event_id,
      'commercial_sha256', v_saved.commercial_sha256,
      'blocker_code', v_saved.blocker_code,
      'decision', v_saved.decision,
      'treatment', v_saved.treatment,
      'policy_id', v_saved.policy_id,
      'policy_version', v_saved.policy_version,
      'policy_reference', v_saved.policy_reference,
      'actor', v_saved.actor,
      'actor_roles', v_saved.actor_roles,
      'reason', v_saved.reason,
      'supporting_reference', v_saved.supporting_reference,
      'status', v_saved.status,
      'outcome', v_saved.outcome,
      'outcome_detail', v_saved.outcome_detail,
      'decided_at', to_char(v_saved.decided_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
      'outcome_updated_at', to_char(v_saved.outcome_updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
    )
  );
END $$;

REVOKE ALL ON TABLE public.commerce_operator_decisions FROM PUBLIC;
REVOKE ALL ON FUNCTION public.commerce_operator_record_decision(jsonb) FROM PUBLIC;

-- Narrow SECURITY DEFINER RPC so the restricted operator role (commerce_status_reader)
-- can perform bounded retry/requeue on the latest eligible receipt without holding any
-- direct INSERT/UPDATE/DELETE privileges on public.commerce_delivery.
CREATE OR REPLACE FUNCTION public.commerce_operator_requeue_delivery(
  p_provider text,
  p_site_key text,
  p_external_order_id text,
  p_event_id text,
  p_mode text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  v_updated text;
BEGIN
  IF p_mode = 'held_order' THEN
    UPDATE public.commerce_delivery d
    SET state = 'pending', attempts = 0, next_attempt_at = now(), last_error = NULL
    FROM public.commerce_inbox i
    WHERE (d.provider, d.site_key, d.event_id) = (i.provider, i.site_key, i.event_id)
      AND (i.provider, i.site_key, i.external_order_id, i.event_id) = (p_provider, p_site_key, p_external_order_id, p_event_id)
      AND d.state = 'dead' AND d.erp_receipt IS NULL
      AND d.lease_token IS NULL
      AND (d.lease_until IS NULL OR d.lease_until <= now())
      AND ((d.last_error IS DISTINCT FROM 'routine_exception_review'
            AND d.mp_receipt->>'status' IN ('applied', 'duplicate'))
           OR (d.last_error = 'admission_limit_review' AND d.mp_receipt IS NULL))
      AND NOT EXISTS (
          SELECT 1 FROM public.commerce_inbox n
          WHERE (n.provider, n.site_key, n.external_order_id) = (i.provider, i.site_key, i.external_order_id)
            AND (n.revision, n.received_at, n.event_id) > (i.revision, i.received_at, i.event_id))
    RETURNING d.event_id INTO v_updated;
    RETURN v_updated IS NOT NULL;
  ELSIF p_mode = 'routine_finance' THEN
    UPDATE public.commerce_delivery d
    SET financial_attempts = 0,
        last_error = NULL,
        financial_next_attempt_at = NULL,
        financial_lease_until = NULL,
        financial_lease_token = NULL
    FROM public.commerce_inbox i
    WHERE (d.provider, d.site_key, d.event_id) = (i.provider, i.site_key, i.event_id)
      AND (i.provider, i.site_key, i.external_order_id, i.event_id) = (p_provider, p_site_key, p_external_order_id, p_event_id)
      AND d.state = 'done'
      AND d.last_error IN ('routine_financial_retry_exhausted', 'routine_financial_review')
      AND d.financial_lease_token IS NULL
      AND (d.financial_lease_until IS NULL OR d.financial_lease_until <= now())
      AND d.financial_completed_at IS NULL
      AND i.payload ? 'channel_tax_evidence'
      AND NOT EXISTS (
          SELECT 1 FROM public.commerce_inbox n
          WHERE (n.provider, n.site_key, n.external_order_id) = (i.provider, i.site_key, i.external_order_id)
            AND (n.revision, n.received_at, n.event_id) > (i.revision, i.received_at, i.event_id))
    RETURNING d.event_id INTO v_updated;
    RETURN v_updated IS NOT NULL;
  ELSE
    RAISE EXCEPTION 'INVALID_REQUEUE_MODE: Unsupported requeue mode';
  END IF;
END $$;

REVOKE ALL ON FUNCTION public.commerce_operator_requeue_delivery(text, text, text, text, text) FROM PUBLIC;
COMMIT;
