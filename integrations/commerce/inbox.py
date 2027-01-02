"""Durable authenticated receipt and leased, retryable MP -> ERP delivery.

HTTP receipt only acknowledges durable storage. Cross-system effects are at-least
once: downstream operations MUST use the event/order identities idempotently.
"""
import json
import re
from pathlib import Path
from random import randint
import uuid
from customer_signals import ERPRequestError
from guided_decisions import DECISION_REVIEW_CODES
from orders import TAX_REVIEW_ACTIONS, OrderReview, authenticate, normalize_order, normalize_woo, woo_source


class StaleOrderRevisionError(ValueError):
    """Submitted decision targets an outdated order revision or receipt."""


class DecisionConflictError(ValueError):
    """A conflicting operator decision already exists for this exact receipt."""


ADMISSION_LIMIT_REVIEW = 'above_automatic_admission_limit'
ORDER_REVIEW_CODES = TAX_REVIEW_ACTIONS.keys() | DECISION_REVIEW_CODES | {
    'order_status_review', 'order_payload_review', 'gateway_review', 'item_unmapped',
    'item_disabled', 'item_mapping_review', 'customer_mapping_review', 'commercial_review',
    'cash_tender_review', 'draft_review', 'revision_conflict', 'inventory_review', 'tax_review', 'channel_tax_review',
    'channel_tax_configuration_review', 'destination_jurisdiction_review', 'promotion_policy_review',
    'routine_exception_review', 'owner_distribution_review', ADMISSION_LIMIT_REVIEW,
}
# Everything that fail() may store. Each code needs an explanation in guided_decisions.ADMIN_EXPLANATIONS.
DELIVERY_ERROR_CODES = ORDER_REVIEW_CODES | {'target_error', 'mapping_review'} | {
    f'{target}:{classification}' for target in ('erp_preflight', 'erp_staging')
    for classification in ('transport', 'http_error', 'invalid_response', 'permission', 'native_pricing', 'tax_class')
}
FINANCIAL_MAX_ATTEMPTS = 5
FINANCIAL_REVIEW_CODES = ('routine_financial_review', 'routine_financial_retry_exhausted')


def same_receipt(stored, incoming):
    if incoming.get('order_intake_mode') == 'unpaid_pilot_pending':
        # The raw SHA is the receipt identity. A worker may already have
        # materialized the signed source against the reviewed mappings.
        return all(stored.get(key) == value for key, value in incoming.items()
                   if key != 'order_intake_mode')
    # A replay of a pre-upgrade order has the same authenticated raw hash.
    # Older normalized rows omitted the registered/guest field.
    if stored.get('provider') == 'woocommerce' and 'external_customer_id' not in stored:
        incoming = {key: value for key, value in incoming.items() if key != 'external_customer_id'}
    return stored == incoming


# Checkout-quote fields derived from the receipt identity itself. ERP already
# excludes them from the approved commercial fingerprint.
RECEIPT_DERIVED_QUOTE_KEYS = ('source_event', 'quote_id')


def business_basis(event):
    """Normalized order event without fields derived from its own receipt identity."""
    basis = {key: value for key, value in event.items() if key != 'event_id'}

    def strip(quote):
        if not isinstance(quote, dict):
            return quote
        return {key: value for key, value in quote.items() if key not in RECEIPT_DERIVED_QUOTE_KEYS}

    for key in ('channel_tax_evidence', 'tax_quote'):
        if key in basis:
            basis[key] = strip(basis[key])
    if isinstance(basis.get('compiled_draft'), dict) and 'quote' in basis['compiled_draft']:
        basis['compiled_draft'] = dict(basis['compiled_draft'], quote=strip(basis['compiled_draft']['quote']))
    return basis


def equivalent_receipt(db, event):
    """Earlier receipt of the same Woo revision whose normalized business event is identical.

    Woo can re-render an unchanged order revision with a different body, for example
    after its log cleanup removes internal meta. The authenticated body differs, but
    nothing the order path reads has changed, so the earlier receipt stays authoritative.
    """
    if (event.get('provider') != 'woocommerce' or 'external_order_id' not in event
            or 'revision' not in event or event.get('order_intake_mode') == 'unpaid_pilot_pending'):
        return None
    basis = business_basis(event)
    rows = db.execute('''SELECT event_id,payload FROM commerce_inbox
        WHERE provider=%s AND site_key=%s AND external_order_id=%s AND revision=%s AND event_id<>%s
        ORDER BY received_at,event_id''',
        (event['provider'], event['site_key'], event['external_order_id'], event['revision'],
         event['event_id'])).fetchall()
    for event_id, payload in rows:
        stored = payload if isinstance(payload, dict) else json.loads(payload)
        if stored.get('order_intake_mode') != 'unpaid_pilot_pending' and business_basis(stored) == basis:
            return event_id
    return None


class Inbox:
    def __init__(self, connect):
        self.connect = connect

    def receive(self, raw, signature, *, secrets, site, mappings=None, gateways=None,
                tax_policy=None, unpaid_pilot=False, admit=None):
        if unpaid_pilot:
            receipt = authenticate(raw, signature, secrets)
            order, event = woo_source(raw, site, receipt)
            if admit is not None and not admit(order):
                return {'ignored': True}
            event['order_intake_mode'] = 'unpaid_pilot_pending'
        else:
            event = normalize_woo(raw, signature, secrets, site, mappings, gateways, tax_policy=tax_policy)
        return self.store(event, raw)

    def receive_customer(self, raw, signature, *, secrets, site):
        from customer_signals import normalize_signal
        return self.store(normalize_signal(raw, signature, secrets, site), raw)

    def store(self, event, raw):
        key = (event['provider'], event['site_key'], event['event_id'])
        with self.connect() as db:
            old = db.execute('SELECT payload FROM commerce_inbox WHERE provider=%s AND site_key=%s AND event_id=%s', key).fetchone()
            if old:
                if not same_receipt(old[0], event):
                    raise ValueError('Event identity/configuration drift')
                return {'event_id': event['event_id'], 'duplicate': True}
            # Serialize receipts of one order so two equivalent bodies cannot both insert.
            if 'external_order_id' in event:
                db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))',
                           (json.dumps([event['provider'], event['site_key'], event['external_order_id']]),))
            equivalent = equivalent_receipt(db, event)
            if equivalent is not None:
                return {'event_id': event['event_id'], 'duplicate': True, 'equivalent_event_id': equivalent}
            inserted = db.execute('''INSERT INTO commerce_inbox(provider,site_key,event_id,external_order_id,revision,payload,raw_body)
                VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s) ON CONFLICT DO NOTHING RETURNING event_id''',
                (*key,event['external_order_id'],event['revision'],json.dumps(event),raw)).fetchone()
            if not inserted:
                old = db.execute('SELECT payload FROM commerce_inbox WHERE provider=%s AND site_key=%s AND event_id=%s',key).fetchone()
                if not same_receipt(old[0], event):raise ValueError('Event identity/configuration drift')
            else:
                db.execute('''UPDATE commerce_operator_decisions
                    SET status='superseded', outcome='superseded', outcome_updated_at=now()
                    WHERE provider=%s AND site_key=%s AND external_order_id=%s
                      AND (revision, event_id) <> (%s, %s)
                      AND status='approved' AND outcome IN ('pending', 'processing')''',
                    (event['provider'], event['site_key'], event['external_order_id'],
                     event['revision'], event['event_id']))
            db.execute('INSERT INTO commerce_delivery(provider,site_key,event_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',key)
        return {'event_id': event['event_id'], 'duplicate': not bool(inserted)}

    def claim(self, lease_seconds=60, *, provider="woocommerce", site=None, order_id=None, event_id=None):
        token=uuid.uuid4().hex
        with self.connect() as db:
            # A delayed or locked earlier receipt blocks later receipts for
            # the same order. Customer-signal ordering is unchanged.
            row=db.execute('''SELECT d.provider,d.site_key,d.event_id,i.payload,d.mp_receipt,d.erp_receipt,
                    CASE WHEN i.payload->>'order_intake_mode'='unpaid_pilot_pending'
                         THEN i.raw_body END
                FROM commerce_delivery d JOIN commerce_inbox i USING(provider,site_key,event_id)
                WHERE d.provider=%s AND (%s::text IS NULL OR d.site_key=%s)
                  AND (%s::text IS NULL OR i.external_order_id=%s)
                  AND (%s::text IS NULL OR (d.event_id=%s AND d.mp_receipt IS NOT NULL
                        AND d.erp_receipt IS NULL))
                  AND ((d.state='pending' AND d.next_attempt_at<=now())
                    OR (d.state='leased' AND d.lease_until<now()))
                  AND (d.provider<>'woocommerce' OR NOT EXISTS (
                    SELECT 1 FROM commerce_inbox earlier
                    JOIN commerce_delivery prior USING(provider,site_key,event_id)
                    WHERE earlier.provider=i.provider AND earlier.site_key=i.site_key
                      AND earlier.external_order_id=i.external_order_id
                      AND prior.state IN ('pending','leased')
                      AND (earlier.received_at,earlier.event_id)<(i.received_at,i.event_id)))
                ORDER BY i.received_at,i.event_id FOR UPDATE OF d SKIP LOCKED LIMIT 1''',
                (provider,site,site,order_id,order_id,event_id,event_id)).fetchone()
            if not row:return None
            db.execute('''UPDATE commerce_delivery SET state='leased',attempts=attempts+1,
                lease_token=%s,lease_until=now()+(%s * interval '1 second')
                WHERE provider=%s AND site_key=%s AND event_id=%s''',(token,lease_seconds,*row[:3]))
        return {'key':row[:3],'payload':row[3],'mp_receipt':row[4],'erp_receipt':row[5],
                'raw_pending':row[6],'token':token}

    def materialize_order(self, claim, event):
        with self.connect() as db:
            lease = db.execute('''SELECT 1 FROM commerce_delivery
                WHERE provider=%s AND site_key=%s AND event_id=%s AND state='leased'
                AND lease_token=%s AND lease_until>=now() FOR UPDATE''',
                (*claim['key'], claim['token'])).fetchone()
            if not lease:
                raise ValueError('Delivery lease lost')
            db.execute('''UPDATE commerce_inbox SET payload=%s::jsonb
                WHERE provider=%s AND site_key=%s AND event_id=%s''',
                (json.dumps(event), *claim['key']))

    def record(self, claim, target, receipt):
        if target not in ('mp','erp'):raise ValueError('Unknown target')
        # Identifier comes from a fixed internal enum, never request data.
        with self.connect() as db:
            row=db.execute(f'''UPDATE commerce_delivery SET {target}_receipt=%s::jsonb
                WHERE provider=%s AND site_key=%s AND event_id=%s AND state='leased'
                AND lease_token=%s AND lease_until>=now() RETURNING event_id''',
                (json.dumps(receipt),*claim['key'],claim['token'])).fetchone()
            if not row:raise ValueError('Delivery lease lost')

    def finish_equivalent(self, claim, event=None):
        """Complete a leased receipt already represented by an earlier, finished equivalent receipt.

        Production receipts are stored raw and normalized by the worker, so equivalence
        is decided on the normalized event before any MP or ERP write. No MP, ERP or
        financial call is made; the earlier receipts are copied with their source.
        """
        event = claim['payload'] if event is None else event
        with self.connect() as db:
            earlier = equivalent_receipt(db, event)
            if earlier is None:
                return None
            row = db.execute('''SELECT mp_receipt,erp_receipt,financial_completed_at FROM commerce_delivery
                WHERE provider=%s AND site_key=%s AND event_id=%s AND state='done'
                  AND mp_receipt IS NOT NULL AND erp_receipt IS NOT NULL''',
                (*claim['key'][:2], earlier)).fetchone()
            if not row:
                return None

            def tagged(receipt):
                receipt = receipt if isinstance(receipt, dict) else json.loads(receipt)
                return json.dumps(dict(receipt, equivalent_event_id=earlier))

            # An MP receipt already recorded for this receipt (an equal-revision duplicate) is kept.
            done = db.execute('''UPDATE commerce_delivery SET state='done',mp_receipt=coalesce(mp_receipt,%s::jsonb),
                    erp_receipt=%s::jsonb,financial_completed_at=%s,last_error=NULL,lease_token=NULL,lease_until=NULL
                WHERE provider=%s AND site_key=%s AND event_id=%s AND state='leased'
                  AND lease_token=%s AND lease_until>=now() AND erp_receipt IS NULL
                RETURNING event_id''',
                (tagged(row[0]), tagged(row[1]), row[2], *claim['key'], claim['token'])).fetchone()
            if not done:
                raise ValueError('Delivery lease lost')
        return earlier

    def finish(self, claim):
        with self.connect() as db:
            row=db.execute('''UPDATE commerce_delivery SET state='done',lease_token=NULL,lease_until=NULL,last_error=NULL
                WHERE provider=%s AND site_key=%s AND event_id=%s AND lease_token=%s
                AND state='leased' AND lease_until>=now() AND mp_receipt IS NOT NULL AND erp_receipt IS NOT NULL
                RETURNING event_id''',(*claim['key'],claim['token'])).fetchone()
            if not row:raise ValueError('Incomplete delivery or lost lease')

    def fail(self, claim, error_code, max_attempts=5, retry_seconds=30):
        # Never persist exception text, response bodies, tokens or customer data.
        if error_code not in DELIVERY_ERROR_CODES:
            raise ValueError('Use a safe error code')
        with self.connect() as db:
            db.execute('''UPDATE commerce_delivery SET state=CASE WHEN attempts>=%s THEN 'dead' ELSE 'pending' END,
                next_attempt_at=now()+(%s * interval '1 second'),last_error=%s,lease_token=NULL,lease_until=NULL
                WHERE provider=%s AND site_key=%s AND event_id=%s AND lease_token=%s''',
                (max_attempts,retry_seconds,error_code,*claim['key'],claim['token']))

    def replay(self, key):
        with self.connect() as db:
            row=db.execute('''UPDATE commerce_delivery SET state='pending',attempts=0,next_attempt_at=now(),last_error=NULL
                WHERE provider=%s AND site_key=%s AND event_id=%s AND state='dead' RETURNING event_id''',key).fetchone()
            if not row:raise ValueError('Only a dead letter can be replayed')

    def requeue_held_order(self, key, event_id):
        """Requeue the latest dead ERP target or a ceiling hold before inventory.

        Uses the narrow SECURITY DEFINER RPC so restricted operator readers
        never need direct write privileges on public.commerce_delivery.
        """
        with self.connect() as db:
            row = db.execute(
                "SELECT public.commerce_operator_requeue_delivery(%s, %s, %s, %s, 'held_order')",
                (*key, event_id),
            ).fetchone()
        return bool(row and row[0])

    def status(self):
        with self.connect() as db:
            return db.execute('''SELECT state,last_error,count(*) FROM commerce_delivery
                GROUP BY state,last_error ORDER BY state,last_error''').fetchall()

    def order_status(self, key):
        with self.connect() as db:
            rows = db.execute("""SELECT i.event_id,i.revision,d.state,d.last_error,d.mp_receipt,d.erp_receipt,
                        d.financial_attempts, to_char(d.financial_next_attempt_at AT TIME ZONE 'UTC',
                            'YYYY-MM-DD"T"HH24:MI:SS"Z"')
                FROM commerce_inbox i JOIN commerce_delivery d USING(provider,site_key,event_id)
                WHERE i.provider=%s AND i.site_key=%s AND i.external_order_id=%s
                ORDER BY i.received_at,i.event_id""", key).fetchall()
        fields = ('event_id', 'revision', 'state', 'last_error', 'mushroomprocess', 'erp',
                  'financial_attempts', 'financial_next_attempt_at')
        return [dict(zip(fields, row)) for row in rows]

    def order_queue(self, provider, site):
        """Report delivery receipts, including orders awaiting finance after intake."""
        with self.connect() as db:
            rows = db.execute("""SELECT i.external_order_id, max(i.received_at),
                       count(*) FILTER (WHERE d.state='pending'),
                       count(*) FILTER (WHERE d.state='leased'),
                       count(*) FILTER (WHERE d.state='dead'),
                       count(*) FILTER (WHERE d.state='done')
                FROM commerce_inbox i JOIN commerce_delivery d USING(provider,site_key,event_id)
                WHERE i.provider=%s AND i.site_key=%s
                GROUP BY i.external_order_id ORDER BY max(i.received_at) DESC, i.external_order_id
                """, (provider, site)).fetchall()
        fields = ('order_id', 'latest_receipt', 'pending', 'leased', 'review', 'done')
        return [dict(zip(fields, row)) for row in rows]

    def routine_order_ids(self, site, cutoff, *, due_only=False, cash=False, processors=()):
        with self.connect() as db:
            if due_only:
                rows = db.execute("""WITH scoped AS (
                    SELECT i.external_order_id,i.received_at,i.event_id,i.revision,i.payload,d.state,
                        d.next_attempt_at,d.lease_until,d.last_error,d.financial_completed_at,
                        d.financial_next_attempt_at,d.financial_lease_until
                    FROM commerce_inbox i JOIN commerce_delivery d USING(provider,site_key,event_id)
                    WHERE i.provider='woocommerce' AND i.site_key=%s AND i.received_at >= %s::timestamptz
                ), first_delivery AS (
                    SELECT DISTINCT ON (external_order_id) * FROM scoped
                    WHERE state IN ('pending','leased')
                    ORDER BY external_order_id,received_at,event_id
                ), latest AS (
                    SELECT DISTINCT ON (external_order_id) * FROM scoped
                    ORDER BY external_order_id,revision DESC,received_at DESC,event_id DESC
                ), due AS (
                    SELECT external_order_id,received_at FROM first_delivery
                    WHERE (state='pending' AND next_attempt_at<=now()) OR (state='leased' AND lease_until<now())
                    UNION ALL
                    SELECT external_order_id,received_at FROM latest
                    WHERE state='done' AND financial_completed_at IS NULL
                      AND payload ? 'channel_tax_evidence'
                      AND payload->>'status' IN ('processing','completed')
                      AND (payload->>'payment_processor' = ANY(%s)
                           OR (%s AND payload->>'payment_processor'='cash'))
                      AND payload->'refunds'='[]'::jsonb
                      AND (last_error IS NULL OR last_error='routine_financial_retry')
                      AND (financial_next_attempt_at IS NULL OR financial_next_attempt_at<=now())
                      AND (financial_lease_until IS NULL OR financial_lease_until<now())
                ) SELECT external_order_id FROM due GROUP BY external_order_id
                  ORDER BY min(received_at),external_order_id LIMIT 32""",
                    (site, cutoff, ['clover', 'no_payment_required', *sorted(processors)], cash)).fetchall()
            else:
                rows = db.execute("""SELECT DISTINCT external_order_id FROM commerce_inbox
                    WHERE provider='woocommerce' AND site_key=%s AND received_at >= %s::timestamptz
                    ORDER BY external_order_id""", (site, cutoff)).fetchall()
        return [row[0] for row in rows]

    def claim_routine_finance(self, key, event_id):
        token = uuid.uuid4().hex
        with self.connect() as db:
            # An expired final attempt may have posted before the worker stopped.
            # Surface it for scoped reconciliation instead of granting another write.
            db.execute("""UPDATE commerce_delivery SET last_error='routine_financial_retry_exhausted',
                            financial_lease_token=NULL, financial_lease_until=NULL
                          WHERE (provider,site_key,event_id)=(%s,%s,%s)
                            AND financial_attempts >= %s AND financial_lease_until < now()
                            AND financial_completed_at IS NULL""",
                       (*key[:2], event_id, FINANCIAL_MAX_ATTEMPTS))
            row = db.execute("""UPDATE commerce_delivery d
                SET financial_attempts=d.financial_attempts+1, financial_lease_token=%s,
                    financial_lease_until=now()+interval '5 minutes', financial_next_attempt_at=NULL
                FROM commerce_inbox i
                WHERE (d.provider,d.site_key,d.event_id)=(i.provider,i.site_key,i.event_id)
                  AND (i.provider,i.site_key,i.external_order_id,i.event_id)=(%s,%s,%s,%s)
                  AND d.state='done' AND d.financial_attempts < %s AND d.financial_completed_at IS NULL
                  AND (d.last_error IS NULL OR d.last_error='routine_financial_retry')
                  AND (d.financial_next_attempt_at IS NULL OR d.financial_next_attempt_at<=now())
                  AND (d.financial_lease_until IS NULL OR d.financial_lease_until<now())
                  AND NOT EXISTS (
                      SELECT 1 FROM commerce_inbox n
                      WHERE (n.provider,n.site_key,n.external_order_id)=(i.provider,i.site_key,i.external_order_id)
                        AND (n.revision,n.received_at,n.event_id)>(i.revision,i.received_at,i.event_id))
                RETURNING d.financial_attempts""", (token, *key, event_id, FINANCIAL_MAX_ATTEMPTS)).fetchone()
        return (token, row[0]) if row else None

    def note_routine_financial_result(self, key, event_id, claim, *, retryable=None):
        token, attempt = claim
        code = None
        delay = None
        if retryable is True:
            code = 'routine_financial_retry_exhausted'
            if attempt < FINANCIAL_MAX_ATTEMPTS:
                code = 'routine_financial_retry'
                base = 30 * 2 ** (attempt - 1)
                delay = base + randint(0, base // 2)
        elif retryable is False:
            code = 'routine_financial_review'
        with self.connect() as db:
            db.execute("""UPDATE commerce_delivery SET last_error=%s, financial_lease_token=NULL,
                        financial_lease_until=NULL, financial_next_attempt_at=now()+(%s * interval '1 second'),
                        financial_completed_at=CASE WHEN %s THEN now() END
                        WHERE (provider,site_key,event_id)=(%s,%s,%s)
                          AND financial_lease_token=%s AND financial_lease_until>=now()""",
                       (code, delay, code is None, *key[:2], event_id, token))
        return code

    def note_confirmed_ledger(self, key, event_id):
        """Record a successful prior reconciliation recovered from the MP ledger."""
        with self.connect() as db:
            db.execute("""UPDATE commerce_delivery SET financial_completed_at=now(),last_error=NULL,
                          financial_next_attempt_at=NULL,financial_lease_token=NULL,financial_lease_until=NULL
                WHERE (provider,site_key,event_id)=(%s,%s,%s) AND state='done'
                  AND financial_completed_at IS NULL
                  AND (financial_lease_until IS NULL OR financial_lease_until<now())""",
                       (*key[:2], event_id))

    def requeue_routine_finance(self, key, event_id):
        """Reset a final retry state for the latest fully delivered snapshot."""
        with self.connect() as db:
            row = db.execute(
                "SELECT public.commerce_operator_requeue_delivery(%s, %s, %s, %s, 'routine_finance')",
                (*key, event_id),
            ).fetchone()
        return bool(row and row[0])

    def latest_order_source(self, key):
        with self.connect() as db:
            row = db.execute("""SELECT event_id,raw_body FROM commerce_inbox
                WHERE provider=%s AND site_key=%s AND external_order_id=%s
                ORDER BY revision DESC,received_at DESC,event_id DESC LIMIT 1""", key).fetchone()
        if not row:
            raise ValueError('No signed receipt for the selected order')
        return woo_source(bytes(row[1]), key[1], row[0])

    def latest_order_context(self, key):
        with self.connect() as db:
            row = db.execute("""SELECT event_id,raw_body,payload FROM commerce_inbox
                WHERE provider=%s AND site_key=%s AND external_order_id=%s
                ORDER BY revision DESC,received_at DESC,event_id DESC LIMIT 1""", key).fetchone()
        if not row:
            return None, None, None
        raw_order, identity = woo_source(bytes(row[1]), key[1], row[0])
        return raw_order, identity, row[2]

    def order_decisions(self, key):
        fields = (
            'decision_id', 'provider', 'site_key', 'external_order_id', 'revision', 'event_id',
            'commercial_sha256', 'blocker_code', 'decision', 'treatment', 'policy_id',
            'policy_version', 'policy_reference', 'actor', 'actor_roles', 'reason',
            'supporting_reference', 'status', 'outcome', 'outcome_detail',
            'decided_at', 'outcome_updated_at',
        )
        with self.connect() as db:
            rows = db.execute("""SELECT decision_id::text, provider, site_key, external_order_id,
                    revision, event_id, commercial_sha256, blocker_code, decision, treatment,
                    policy_id, policy_version, policy_reference, actor, actor_roles, reason,
                    supporting_reference, status, outcome, outcome_detail,
                    to_char(decided_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                    to_char(outcome_updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
                FROM commerce_operator_decisions
                WHERE provider=%s AND site_key=%s AND external_order_id=%s
                ORDER BY decided_at DESC, decision_id DESC LIMIT 20""", key).fetchall()
        return [dict(zip(fields, row)) for row in rows]

    def approved_decision(self, key, revision, event_id):
        fields = (
            'decision_id', 'provider', 'site_key', 'external_order_id', 'revision', 'event_id',
            'commercial_sha256', 'blocker_code', 'decision', 'treatment', 'policy_id',
            'policy_version', 'policy_reference', 'actor', 'actor_roles', 'reason',
            'supporting_reference', 'status', 'outcome', 'outcome_detail',
            'decided_at', 'outcome_updated_at',
        )
        with self.connect() as db:
            row = db.execute("""SELECT decision_id::text, provider, site_key, external_order_id,
                    revision, event_id, commercial_sha256, blocker_code, decision, treatment,
                    policy_id, policy_version, policy_reference, actor, actor_roles, reason,
                    supporting_reference, status, outcome, outcome_detail,
                    to_char(decided_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                    to_char(outcome_updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
                FROM commerce_operator_decisions
                WHERE provider=%s AND site_key=%s AND external_order_id=%s
                  AND revision=%s AND event_id=%s AND status='approved'
                LIMIT 1""", (*key, revision, event_id)).fetchone()
        return dict(zip(fields, row)) if row else None

    def record_operator_decision(self, key, *, revision, event_id, commercial_sha256,
                                 blocker_code, decision, treatment, policy_id, policy_version,
                                 policy_reference, actor, actor_roles, reason,
                                 supporting_reference, status):
        """Atomically persist an audited decision and requeue via SECURITY DEFINER RPC."""
        packet = {
            'provider': key[0],
            'site_key': key[1],
            'external_order_id': key[2],
            'revision': int(revision),
            'event_id': event_id,
            'commercial_sha256': commercial_sha256,
            'blocker_code': blocker_code,
            'decision': decision,
            'treatment': treatment,
            'policy_id': policy_id,
            'policy_version': int(policy_version),
            'policy_reference': policy_reference,
            'actor': actor,
            'actor_roles': list(actor_roles),
            'reason': reason,
            'supporting_reference': supporting_reference or None,
            'status': status,
        }
        try:
            with self.connect() as db:
                row = db.execute(
                    'SELECT public.commerce_operator_record_decision(%s::jsonb)',
                    (json.dumps(packet),),
                ).fetchone()
        except Exception as exc:
            message = getattr(getattr(exc, 'diag', None), 'message_primary', None) or str(exc)
            if 'STALE_ORDER_REVISION:' in message:
                raise StaleOrderRevisionError(message.split('STALE_ORDER_REVISION:', 1)[1].strip()) from exc
            if 'DECISION_CONFLICT:' in message:
                raise DecisionConflictError(message.split('DECISION_CONFLICT:', 1)[1].strip()) from exc
            raise
        result = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        return result['outcome'], result['decision']

    def note_decision_outcome(self, decision_id, *, outcome, detail=None):
        with self.connect() as db:
            db.execute("""UPDATE commerce_operator_decisions
                SET outcome=%s, outcome_detail=%s::jsonb, outcome_updated_at=now()
                WHERE decision_id=%s::uuid""",
                (outcome, json.dumps(detail) if detail is not None else None, str(decision_id)))

    def completed_woo_payment_source(self, key):
        with self.connect() as db:
            row = db.execute("""SELECT i.payload,d.state,i.raw_body FROM commerce_inbox i
                JOIN commerce_delivery d USING(provider,site_key,event_id)
                WHERE i.provider=%s AND i.site_key=%s AND i.external_order_id=%s
                ORDER BY i.revision DESC,i.received_at DESC,i.event_id DESC LIMIT 1""", key).fetchone()
        if not row or row[1] != 'done':
            raise ValueError('Latest Woo snapshot must finish order delivery')
        source, _ = woo_source(bytes(row[2]), key[1], row[0]['event_id'])
        return row[0], source['number']

    def completed_order(self, key):
        with self.connect() as db:
            row=db.execute('''SELECT i.payload,d.state FROM commerce_inbox i
                JOIN commerce_delivery d USING(provider,site_key,event_id)
                WHERE i.provider=%s AND i.site_key=%s AND i.external_order_id=%s
                ORDER BY i.revision DESC,i.received_at DESC,i.event_id DESC LIMIT 1''',key).fetchone()
            if not row or row[1]!='done':raise ValueError('Latest order event must have completed delivery')
            return row[0]


def reconcile_order(inbox, mp_target, erp_target, key):
    """Refresh independently verified ERP references; no event/payment/stock replay."""
    event=inbox.completed_order(key)
    receipt=erp_target.resolve(event)
    mp_target.link_erp(event,receipt)
    return {'reconciled':True,'accounting_posted':False,'physical_fulfillment':False}


def deliver_one(inbox, mp_target, erp_target, *, max_attempts=5, retry_seconds=30, lease_seconds=60,
                tax_policies=None, pilot_configs=None, site=None, order_id=None, event_id=None):
    if event_id and (not site or not order_id):
        raise ValueError('Exact recovery requires site and order identity')
    recovery = {'event_id': event_id, 'lease_seconds': 240} if event_id else {'lease_seconds': lease_seconds}
    claim = inbox.claim(site=site, order_id=order_id, **recovery) if order_id else (
        inbox.claim(site=site) if site else inbox.claim())
    if not claim:
        return False
    event = claim['payload']
    if isinstance(inbox, Inbox) and claim.get('erp_receipt') is None and inbox.finish_equivalent(claim):
        return True
    production = getattr(erp_target, 'production', False) is True
    validated = False
    target = 'erp_preflight'
    try:
        mode = event.get('order_intake_mode')
        if mode in ('unpaid_pilot_pending', 'unpaid_pilot', 'reviewed_mapping'):
            config = (pilot_configs or {}).get(event['site_key'])
            if config is None:
                raise OrderReview('draft_review')
            if mode == 'unpaid_pilot_pending':
                order, identity = woo_source(bytes(claim['raw_pending']), event['site_key'], event['event_id'])
                try:
                    routine = config.get('channel_tax_policy') and (getattr(erp_target, 'mapping_policy', None) or {}).get('routine')
                    if (routine and config['channel_tax_policy'].get('prepayment_required') is True
                            and order['status'] == 'pending'):
                        # A native order-create notification can arrive before
                        # Woo calls the payment hook. Await the paid revision.
                        receipt = {'status': 'awaiting_checkout_completion'}
                        inbox.record(claim, 'mp', receipt)
                        inbox.record(claim, 'erp', receipt)
                        inbox.finish(claim)
                        return True
                    adverse = order['status'] in ('on-hold', 'cancelled', 'failed', 'refunded') or bool(order.get('refunds'))
                    guided_config = config.get('guided_config')
                    operator_decision = config.get('operator_decision')
                    norm_config = {
                        k: v for k, v in config.items()
                        if k not in ('guided_config', 'operator_decision')
                    }
                    if routine and adverse:
                        if not mp_target.has_admitted_order(identity):
                            raise OrderReview('routine_exception_review')
                        event = normalize_order(order, identity, **{**norm_config, 'channel_tax_policy': None})
                        if claim['mp_receipt'] is None:
                            operational = {**event, 'commercial': {k: v for k, v in event['commercial'].items()
                                                                   if k != 'line_subtotals'}}
                            inbox.record(claim, 'mp', mp_target(operational))
                        raise OrderReview('routine_exception_review')
                    try:
                        event = normalize_order(order, identity, **norm_config)
                    except OrderReview as exc:
                        if routine and exc.code == 'tax_sourcing_method_review' and guided_config:
                            from guided_decisions import _match_shipping_discrepancy_policy
                            if _match_shipping_discrepancy_policy(order, exc.code, guided_config):
                                dec = (operator_decision or {}).get('decision') or {}
                                if dec.get('treatment') == 'shipping_policy_exception':
                                    shipping_line = order['shipping_lines'][0]
                                    approved_method = f"{shipping_line['method_id']}:{shipping_line.get('instance_id', '')}"
                                    event = normalize_order(
                                        order, identity,
                                        shipping_exception_method=approved_method,
                                        **norm_config,
                                    )
                                    event['operator_decision'] = operator_decision
                                else:
                                    raise OrderReview('shipping_discrepancy_decision_required') from exc
                            else:
                                raise
                        else:
                            raise
                    if routine and event.get('payment_processor') == 'no_payment_required' and guided_config is not None:
                        from guided_decisions import (
                            _match_zero_balance_guided_policy,
                            is_automatic_zero_balance,
                        )
                        item_codes = [row['erp_item_code'] for row in event['lines']]
                        if not is_automatic_zero_balance(order, guided_config, item_codes=item_codes):
                            dec = (operator_decision or {}).get('decision') or {}
                            if (dec.get('treatment') in ('owner_distribution', 'promotional_expense')
                                    and dec.get('commercial_sha256') == event.get('commercial_sha256')
                                    and int(dec.get('revision', -1)) == int(event['revision'])
                                    and dec.get('event_id') == event['event_id']):
                                event['operator_decision'] = operator_decision
                            elif _match_zero_balance_guided_policy(order, guided_config, 'owner_distribution', item_codes=item_codes):
                                raise OrderReview('owner_distribution_decision_required')
                            elif _match_zero_balance_guided_policy(order, guided_config, 'promotional_expense', item_codes=item_codes):
                                raise OrderReview('promotional_distribution_decision_required')
                            else:
                                raise OrderReview('zero_balance_policy_review')
                except OrderReview:
                    raise
                except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
                    raise OrderReview('order_payload_review') from exc
                if event.get('order_intake_mode') == 'reviewed_mapping':
                    draft, quote = erp_target.mapped_draft(event)
                    event['compiled_draft'] = {'draft': draft, 'quote': quote}
                else:
                    erp_target.draft_for(event)
                if production:
                    erp_target.validate_production(event)
                    validated = True
                inbox.materialize_order(claim, event)
                if (isinstance(inbox, Inbox) and claim.get('erp_receipt') is None
                        and inbox.finish_equivalent(claim, event)):
                    return True
        elif tax_policies is not None:
            from tax_policy import require_approved_item
            policy = tax_policies.get(event['site_key'])
            if policy is None:
                raise ValueError('No owner-approved tax classification for site')
            for line in event['lines']:
                require_approved_item(line['erp_item_code'], policy)
        mp = claim['mp_receipt']
        if event_id:
            target = 'mp_readback'
            mp_target.verify_applied(event, mp)
            target = 'erp_preflight'
            erp_target.validate_production(event)
        if mp is None:
            if production and not validated:
                erp_target.validate_production(event)
            operational = {
                key: value for key, value in event.items()
                if key not in ('compiled_draft', 'channel_tax_evidence', 'operator_decision')
            }
            if operational.get('commercial') and 'line_subtotals' in operational['commercial']:
                operational['commercial'] = {k: v for k, v in operational['commercial'].items()
                                             if k != 'line_subtotals'}
            target = 'mp_ingest'
            mp = mp_target(operational)
            inbox.record(claim, 'mp', mp)
        if (mp.get('status') == 'stale' or
                claim['mp_receipt'] is not None and claim['erp_receipt'] is None
                and hasattr(mp_target, 'is_stale') and mp_target.is_stale(event)):
            erp = {'status': 'stale_skipped'}
        elif claim['erp_receipt'] is None:
            target = 'erp_staging'
            erp = erp_target(event, mp)
        else:
            erp = claim['erp_receipt']
        inbox.record(claim, 'erp', erp)
        if erp.get('sales_order') and hasattr(mp_target, 'link_erp'):
            target = 'mp_erp_link'
            mp_target.link_erp(event, erp)
        inbox.finish(claim)
    except OrderReview as exc:
        inbox.fail(claim, exc.code, max_attempts=1, retry_seconds=0)
    except ERPRequestError as exc:
        code = ADMISSION_LIMIT_REVIEW if exc.classification == 'admission_limit' else f'{target}:{exc.classification}'
        inbox.fail(claim, code, max_attempts if exc.retryable else 1,
                   retry_seconds if exc.retryable else 0)
    except Exception:
        inbox.fail(claim, 'target_error', max_attempts, retry_seconds)
    return True


class PostgresInventory:
    def __init__(self,connect,erp_site='erp-test.danks.store', *, production=False, destination=None):
        from staging_origin import staging_origin
        from urllib.parse import urlsplit
        from isolated_target import accepts_erp
        if production and destination is not None:
            # Production code path: the production pin or a validated isolated target (isolated_target.py).
            if not accepts_erp(destination, site=erp_site):
                raise ValueError('ERP site differs from the reviewed destination')
            self.erp_site = erp_site
        else:
            self.erp_site = (erp_site if production and erp_site == 'erp.danks.store'
                             else urlsplit(staging_origin('https://'+erp_site,'erp')).hostname)
        self.connect=connect
        self.production = production

    @staticmethod
    def admitted_snapshot(db, key):
        row = db.execute("""SELECT snapshot FROM public.mp_commerce_orders
            WHERE provider=%s AND site_key=%s AND external_order_id=%s""", key).fetchone()
        return row[0] if row else None

    def has_admitted_order(self, identity):
        key = tuple(identity[k] for k in ('provider', 'site_key', 'external_order_id'))
        with self.connect() as db:
            return self.admitted_snapshot(db, key) is not None

    def verify_admission(self, db, event):
        from catalog_mapping import validate_legacy_24_rollback
        db.execute("SELECT pg_advisory_xact_lock_shared(520074)")
        key = tuple(event[k] for k in ('provider', 'site_key', 'external_order_id'))
        prior = self.admitted_snapshot(db, key)
        if prior:
            if any(prior.get(k) != event[k] for k in ('lines', 'line_sources')):
                raise OrderReview('item_mapping_review')
            return
        config = self.catalog_config
        if config.get('catalog_mode', 'legacy_24') == 'legacy_24':
            if event.get('catalog_revision'):
                raise OrderReview('item_mapping_review')
            validate_legacy_24_rollback(self, config, site=key[1])
        else:
            cohort = db.execute("SELECT public.mp_catalog_worker(%s::jsonb)", (
                json.dumps(dict(action='active_cohort', provider=key[0], site_key=key[1])),)).fetchone()[0]
            if (config.get('catalog_mode') != 'dynamic_reviewed' or not event.get('catalog_revision')
                    or event['catalog_revision'] != cohort['cohort_revision']):
                raise OrderReview('item_mapping_review')
            enabled = {m['ecommerce_id'] for m in cohort['order_mappings'] if m['enabled'] is True}
            if any(line['ecommerce_id'] not in enabled for line in event['lines']):
                raise OrderReview('item_mapping_review')
        self.verify_pilot_mappings(db, event)

    def __call__(self,event):
        try:
            with self.connect() as db:
                if event.get('order_intake_mode') in ('unpaid_pilot', 'reviewed_mapping'):
                    if self.production:
                        self.verify_admission(db, event)
                    elif event['status'] != 'cancelled':
                        self.verify_pilot_mappings(db, event)
                # Keep review evidence in the inbox. MP compares the complete
                # business payload on retries and on equal Woo revisions.
                payload = {k: v for k, v in event.items() if k != 'catalog_revision'}
                status=db.execute('SELECT public.mp_commerce_ingest(%s::jsonb)',(json.dumps(payload),)).fetchone()[0]
        except Exception as exc:
            reason = getattr(getattr(exc, 'diag', None), 'message_primary', None)
            review_codes = {
                'Same-revision conflict; fetch current authoritative order': 'revision_conflict',
                'Unapproved operational mapping': 'item_mapping_review',
                'Insufficient sellable operational quantity': 'inventory_review',
                'Order line/currency/total edit requires manual reconciliation': 'commercial_review',
            }
            if reason in review_codes:
                raise OrderReview(review_codes[reason]) from exc
            raise
        return {'status':status,'provider':event['provider'],'site_key':event['site_key'],
                'external_order_id':event['external_order_id']}

    @staticmethod
    def verify_pilot_mappings(db, event):
        for line in event['lines']:
            source = event['line_sources'][line['line_id']]
            rows = db.execute("""SELECT ecommerce_id,erp_item_code
                FROM public.mp_ecommerce_catalog_inventory()
                WHERE provider=%s AND site_key=%s AND external_sku=%s AND external_product_id=%s
                  AND NULLIF(NULLIF(external_variation_id,''),'0') IS NOT DISTINCT FROM %s""",
                (event['provider'], event['site_key'], source['sku'], source['product_id'],
                 source['variation_id'])).fetchall()
            if rows != [(line['ecommerce_id'], line['erp_item_code'])]:
                raise OrderReview('item_mapping_review')

    def verify_applied(self, event, receipt):
        keys = ('provider', 'site_key', 'external_order_id')
        identity = tuple(event[k] for k in keys)
        if (receipt.get('status') not in ('applied', 'duplicate')
                or tuple(receipt.get(k) for k in keys) != identity):
            raise OrderReview('revision_conflict')
        with self.connect() as db:
            row = db.execute("""SELECT o.revision, o.status, e.payload, o.snapshot
                FROM public.mp_commerce_orders o JOIN public.mp_commerce_events e
                  USING(provider,site_key,external_order_id)
                WHERE o.provider=%s AND o.site_key=%s AND o.external_order_id=%s
                  AND e.event_id=%s""", (*identity, event['event_id'])).fetchone()
        if (not row or row[0] != event['revision'] or row[1] != event['status']
                or any(doc.get(k) != event.get(k) for doc in row[2:]
                       for k in ('lines', 'total', 'currency', 'status', 'revision'))):
            raise OrderReview('revision_conflict')

    def is_stale(self, event):
        with self.connect() as db:
            current = db.execute('''SELECT revision FROM public.mp_commerce_orders
                WHERE provider=%s AND site_key=%s AND external_order_id=%s''',
                tuple(event[key] for key in ('provider','site_key','external_order_id'))).fetchone()
        return current is not None and current[0] > event['revision']

    def link_erp(self,event,receipt):
        payload={k:event[k] for k in ('provider','site_key','external_order_id')}
        payload.update(erp_site=self.erp_site,sales_order=receipt['sales_order'],
                       sales_invoice=receipt.get('sales_invoice'),payment_entry=receipt.get('payment_entry'))
        with self.connect() as db:
            return db.execute('SELECT public.mp_commerce_link_erp(%s::jsonb)',(json.dumps(payload),)).fetchone()[0]


class ReviewedERP:
    """Transport adapter: order-specific commercial draft must be reviewed first."""
    def __init__(self,base,authorization,approved,request, *, mapping_policy=None, production=False,
                 destination=None):
        from staging_origin import staging_origin
        from isolated_target import accepts_erp
        if production and destination is not None:
            if not accepts_erp(destination, base=base):
                raise ValueError('ERP origin differs from the reviewed destination')
            self.base = base
        else:
            self.base = base if production and base == 'https://erp.danks.store' else staging_origin(base, 'erp')
        self.authorization, self.approved, self.request = authorization, approved, request
        self.production = production
        self.mapping_policy = mapping_policy
        self.destination = destination if production else None
    def draft_for(self, event):
        key = '|'.join(event[field] for field in ('provider', 'site_key', 'external_order_id'))
        draft = self.approved.get(key)
        if not isinstance(draft, dict):
            raise OrderReview('draft_review')
        return draft

    def mapped_draft(self, event):
        from draft_mapping import compile_draft
        if not self.mapping_policy:
            raise OrderReview('draft_review')
        try:
            return compile_draft(event, self.mapping_policy)
        except (KeyError, TypeError) as exc:
            raise OrderReview('draft_review') from exc

    def validate_production(self, event):
        if self._stage(event, preflight=True)['status'] != 'validated':
            raise OrderReview('draft_review')

    def __call__(self,event,mp_receipt):
        return self._stage(event)

    def _stage(self, event, *, preflight=False):
        operator_decision = event.get('operator_decision')
        if event.get('order_intake_mode') == 'reviewed_mapping':
            compiled = event['compiled_draft']
            draft = compiled['draft']
            event = {
                key: value for key, value in event.items()
                if key not in ('compiled_draft', 'channel_tax_evidence', 'operator_decision')
            }
            event['tax_quote'] = compiled['quote']
        else:
            event = {key: value for key, value in event.items() if key != 'operator_decision'}
            draft = self.draft_for(event)
        payload={'event':event,'reviewed_draft':draft}
        if operator_decision is not None:
            payload['operator_decision'] = operator_decision
        quote = event.get('tax_quote')
        if quote and quote.get('schema_version') == 2:
            import hmac
            import os

            secret = os.environ.get('COMMERCE_CHANNEL_TAX_EVIDENCE_KEY', '')
            if len(secret) < 32:
                raise OrderReview('channel_tax_configuration_review')
            message = json.dumps(quote, sort_keys=True, separators=(',', ':')).encode()
            payload['channel_tax_signature'] = hmac.digest(secret.encode(), message, 'sha256').hex()
            if (self.mapping_policy or {}).get('routine') is True:
                payload['routine'] = True
                if self.mapping_policy.get('gift_only') is True:
                    payload['gift_only'] = True
        if preflight:
            payload['preflight'] = True
        return self.request(self.base+'/api/method/rootedops_commerce.order_service.stage_order',
                            self.authorization,'POST',{'payload':json.dumps(payload)})['message']

    def resolve(self,event):
        identity={k:event[k] for k in ('provider','site_key','external_order_id')}
        return self.request(self.base+'/api/method/rootedops_commerce.order_service.resolve_order',
                            self.authorization,'POST',{'payload':json.dumps(identity)})['message']


def application(inbox,sites,customer_sites=None):
    """Loopback WSGI boundary; reverse-proxy deployment remains opt-in."""
    def app(environ,start_response):
        status='202 Accepted';result={}
        try:
            if environ.get('REQUEST_METHOD')!='POST':raise ValueError('method')
            if environ.get('wsgi.url_scheme')!='https' and environ.get('SERVER_NAME') not in ('127.0.0.1','localhost'):
                raise ValueError('transport')
            path=environ.get('PATH_INFO','').split('/')
            if len(path)!=4 or path[1]!='webhooks':raise ValueError('route')
            if path[2]=='woocommerce':
                receive, config = inbox.receive, sites[path[3]]
            elif path[2]=='woocommerce-customer':
                receive, config = inbox.receive_customer, (customer_sites or {})[path[3]]
            else:
                raise ValueError('route')
            size=int(environ.get('CONTENT_LENGTH',''))
            if not 0<size<=2*1024*1024:raise ValueError('size')
            if environ.get('CONTENT_TYPE','').split(';')[0]=='application/x-www-form-urlencoded' and size<=32:
                # Woo checks a delivery URL with an unsigned ping, and repeats it after every delivery until it
                # gets a 200. A ping carries no order: nothing is read from it or stored.
                if not re.fullmatch(rb'webhook_id=[0-9]{1,20}',environ['wsgi.input'].read(size)):raise ValueError('ping')
                start_response('200 OK',[('Content-Type','application/json'),('Content-Length','2')])
                return [b'{}']
            if environ.get('CONTENT_TYPE','').split(';')[0]!='application/json':raise ValueError('content type')
            raw=environ['wsgi.input'].read(size)
            if len(raw)!=size:raise ValueError('truncated')
            result=receive(raw,environ.get('HTTP_X_WC_WEBHOOK_SIGNATURE',''),
                                 site=path[3],**config)
        except (ValueError,KeyError,TypeError):
            status='400 Bad Request';result={'error':'invalid_webhook'}
        except Exception:
            status='503 Service Unavailable';result={'error':'receipt_unavailable'}
        body=json.dumps(result).encode()
        start_response(status,[('Content-Type','application/json'),('Content-Length',str(len(body)))])
        return [body]
    return app
