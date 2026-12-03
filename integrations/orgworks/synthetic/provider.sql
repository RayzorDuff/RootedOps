-- Test fixture only. Install into a disposable ledger on an internal network.
BEGIN;
CREATE SCHEMA orgworks_synthetic;
REVOKE ALL ON SCHEMA orgworks_synthetic FROM PUBLIC;

CREATE TABLE orgworks_synthetic.mailbox (
    organization text NOT NULL,
    email text NOT NULL,
    operation uuid NOT NULL UNIQUE,
    reference uuid NOT NULL DEFAULT gen_random_uuid(),
    revoked_at timestamptz,
    PRIMARY KEY (organization, email)
);

CREATE FUNCTION orgworks_synthetic.apply_step(request_key uuid, step_name text, lease_key uuid)
RETURNS TABLE (outcome orgworks.step_state, reference uuid)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, orgworks, orgworks_synthetic AS $$
DECLARE
    intent record;
    existing orgworks_synthetic.mailbox%ROWTYPE;
BEGIN
    SELECT r.organization, r.email, s.provider INTO STRICT intent
    FROM orgworks.request r JOIN orgworks.step s ON s.request_id = r.id
    WHERE r.id = request_key AND r.approved_at IS NOT NULL
      AND s.name = step_name
      AND s.state = 'running' AND s.lease = lease_key AND s.lease_until > clock_timestamp()
    FOR UPDATE OF s;

    IF step_name <> 'mailbox' OR intent.provider NOT IN ('purelymail', 'google_workspace') THEN
        RETURN QUERY SELECT 'intervention'::orgworks.step_state, NULL::uuid;
        RETURN;
    END IF;

    INSERT INTO orgworks_synthetic.mailbox AS m (organization, email, operation)
    VALUES (intent.organization, intent.email, request_key)
    ON CONFLICT (organization, email) DO NOTHING;

    SELECT * INTO STRICT existing FROM orgworks_synthetic.mailbox m
    WHERE m.organization = intent.organization AND m.email = intent.email;
    IF existing.operation = request_key AND existing.revoked_at IS NULL THEN
        RETURN QUERY SELECT 'completed'::orgworks.step_state, existing.reference;
    ELSE
        RETURN QUERY SELECT 'intervention'::orgworks.step_state, NULL::uuid;
    END IF;
END
$$;

CREATE FUNCTION orgworks_synthetic.revoke_mailbox(request_key uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, orgworks, orgworks_synthetic AS $$
DECLARE
    expected uuid;
BEGIN
    SELECT e.provider_reference INTO expected
    FROM offboarding o JOIN entitlement e USING (request_id, step)
    WHERE o.request_id = request_key AND o.step = 'mailbox'
        AND e.revoked_at IS NOT NULL FOR UPDATE OF o;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    UPDATE orgworks_synthetic.mailbox
        SET revoked_at = coalesce(revoked_at, clock_timestamp())
        WHERE operation = request_key AND reference = expected;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    PERFORM reconcile_offboarding(request_key, 'mailbox', 'confirmed');
    RETURN true;
END
$$;
REVOKE EXECUTE ON FUNCTION orgworks_synthetic.revoke_mailbox(uuid) FROM PUBLIC;
-- Only the test fixture owner can attest provider-side revocation.

REVOKE EXECUTE ON FUNCTION orgworks_synthetic.apply_step(uuid, text, uuid) FROM PUBLIC;
CREATE ROLE orgworks_synthetic_worker NOLOGIN;
GRANT USAGE ON SCHEMA orgworks_synthetic TO orgworks_synthetic_worker;
GRANT EXECUTE ON FUNCTION orgworks_synthetic.apply_step(uuid, text, uuid) TO orgworks_synthetic_worker;
COMMIT;
