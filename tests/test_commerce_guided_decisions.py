"""Comprehensive tests for guided operator admission decisions and automatic resumption.

Covers:
- Automatic admission: ordinary paid, free-shipping coupon, free merchandise + paid shipping
- Guided decisions: owner gift, promotional distribution, discretionary shipping exception
- Hard-stop administrator review: contradictory payment, unsupported tax, refunds, fees,
  unmapped/disabled items, cancellation, unapproved coupons, missing policies
- Server-side delegated authorization: owner/accounting allowed, cultivator/blank/system denied,
  token isolation (optional COMMERCE_ORDER_DECISION_TOKEN)
- Stale revision/digest/policy rejection, duplicate idempotency, conflicting decision rejection
- ERPNext signed attestation verification, stock-neutral zero-balance invoice (no Payment Entry),
  historical gift_only preservation, and interrupted-admission crash recovery
- Redaction / zero-PII / zero-secret verification
"""
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
sys.path.insert(0, str(ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'))

from channel_tax import woo_evidence  # noqa: E402
from destination_jurisdiction import address_identity  # noqa: E402
from draft_mapping import compile_draft  # noqa: E402
from guided_decisions import (  # noqa: E402
    ADMIN_EXPLANATIONS,
    actor_roles_for,
    evaluate_admission,
    sign_decision_attestation,
    verify_decision_attestation,
)
from inbox import (  # noqa: E402
    DELIVERY_ERROR_CODES,
    FINANCIAL_REVIEW_CODES,
    DecisionConflictError,
    StaleOrderRevisionError,
    deliver_one,
)
from operator_admission import mount_operator_admission, sign_operator_identity  # noqa: E402
from orders import OrderReview, normalize_order, woo_source  # noqa: E402
from production_order import admission_status, routine_cycle  # noqa: E402

SITE = 'danks.store'
ERP_ORIGIN = 'https://erp.danks.store'
SHIPPING_ITEM = 'SHIPPING-USPS'
ITEM_CODE = 'DRIED-LM-1OZ'
SIGNING_KEY = 's' * 48
IDENTITY_SIGNING_KEY = 'i' * 48
OPERATOR_TOKEN = 'op_' + 'A' * 48
DECISION_TOKEN = 'dec_' + 'B' * 48
ACTOR_TOKENS = {
    'act_owner_' + 'O' * 43: 'owner@danks.store',
    'act_acct_' + 'C' * 44: 'accountant@danks.store',
    'act_lead_' + 'L' * 44: 'lead@danks.store',
    'act_cult_' + 'U' * 44: 'cultivator@danks.store',
}
TOKEN_BY_ACTOR = {email: tok for tok, email in ACTOR_TOKENS.items()}

SHIPPING_ADDR = {
    'first_name': 'PrivateFirst',
    'last_name': 'PrivateLast',
    'address_1': '123 Secret Street',
    'address_2': 'Apt 4',
    'city': 'Austin',
    'state': 'TX',
    'postcode': '78701',
    'country': 'US',
}
_, ADDR_REF = address_identity(SHIPPING_ADDR)

MAPPINGS = {
    '101': {
        'product_id': 101,
        'sku': 'LM-1OZ',
        'erp_item_code': ITEM_CODE,
        'ecommerce_id': 62,
        'enabled': True,
    }
}

CHANNEL_POLICY = {
    'version': 2,
    'enabled': True,
    'site_key': SITE,
    'policy_id': 'rel-b-guided-v2',
    'merchant_id': 'MERCH-SYNTHETIC',
    'address_basis': 'shipping',
    'prepayment_required': False,
    'valid_from': '2026-12-01',
    'valid_through': '2026-12-31',
    'shipping_item': SHIPPING_ITEM,
    'approved_coupons': ['freeship', 'freemerch100', 'ownergift', 'promogift', 'compchoice'],
    'coupon_funding': {
        'freeship': 'seller',
        'freemerch100': 'seller',
        'ownergift': 'seller',
        'promogift': 'seller',
        'compchoice': 'seller',
    },
    'item_classes': {ITEM_CODE: 'grocery_food', SHIPPING_ITEM: 'shipping'},
    'destinations': {
        ADDR_REF: {
            'evidence_id': 'tx-no-collection-2026',
            'valid_from': '2026-12-01',
            'valid_through': '2026-12-31',
            'shipping_methods': ['free_shipping:1', 'flat_rate:2'],
            'rounding': 'line',
            'retail_delivery_fee': {'disposition': 'not_due', 'review_reference': 'REV-TX-RDF'},
            'freight_review_reference': 'REV-TX-FREIGHT',
            'source_references': ['TX-NEXUS-REVIEW-2026'],
            'rates': {},
            'classes': {
                'grocery_food': {'rate_ids': [], 'zero_reason': 'no_collection_obligation'},
                'shipping': {'rate_ids': [], 'zero_reason': 'no_collection_obligation'},
            },
        }
    },
}

DRAFT_POLICY = {
    'company': 'Dank Mushrooms LLC',
    'currency': 'USD',
    'selling_price_list': 'Standard Selling',
    'guest_customer': 'Web Guest',
    'shipping_item': SHIPPING_ITEM,
}

GUIDED_POLICY = {
    'authorities': {
        'roles': {
            'owner': ['owner@danks.store'],
            'accounting': ['accountant@danks.store'],
            'fulfillment_manager': ['lead@danks.store'],
        }
    },
    'owner_distribution': {
        'enabled': True,
        'version': 1,
        'policy_id': 'owner-gift-2026',
        'review_reference': 'REV-OWNER-GIFT-2026',
        'valid_from': '2026-12-01',
        'valid_through': '2026-12-31',
        'max_discount': '250.00',
        'coupon_codes': ['ownergift', 'compchoice'],
        'items': [ITEM_CODE],
        'shipping_methods': ['free_shipping:1'],
        'required_roles': ['owner', 'accounting'],
    },
    'promotional_expense': {
        'enabled': True,
        'version': 1,
        'policy_id': 'promo-dist-2026',
        'review_reference': 'REV-PROMO-2026',
        'valid_from': '2026-12-01',
        'valid_through': '2026-12-31',
        'max_discount': '100.00',
        'coupon_codes': ['promogift', 'compchoice'],
        'items': [ITEM_CODE],
        'shipping_methods': ['free_shipping:1'],
        'required_roles': ['owner', 'accounting'],
    },
    'shipping_discrepancy': {
        'enabled': True,
        'version': 1,
        'policy_id': 'ship-exception-2026',
        'review_reference': 'REV-SHIP-EXC-2026',
        'valid_from': '2026-12-01',
        'valid_through': '2026-12-31',
        'max_shipping_variance': '15.00',
        'allowed_shipping_methods': ['flat_rate:99'],
        'required_roles': ['owner', 'accounting', 'fulfillment_manager'],
    },
}

BASE_CONFIG = {
    'mode': 'review',
    'enabled': True,
    'not_before_gmt': '2026-12-01T00:00:00',
    'site_key': SITE,
    'catalog_mode': 'legacy_24',
    'automation_enabled': True,
    'automatic_capture': True,
    'mappings': MAPPINGS,
    'approved_item_codes': [ITEM_CODE],
    'draft_policy': DRAFT_POLICY,
    'channel_tax_policy': CHANNEL_POLICY,
    'routine_order_policy': {
        'enabled': True,
        'version': 1,
        'policy_id': 'routine-2026',
        'tax_policy_id': CHANNEL_POLICY['policy_id'],
        'merchant_id': 'MERCH-SYNTHETIC',
        'posting_date_basis': 'same_utc_checkout_and_paid_day',
    },
    'guided_decisions': GUIDED_POLICY,
}


def make_woo_order(
    order_id,
    *,
    status='processing',
    subtotal='24.00',
    line_total='24.00',
    shipping_total='0.00',
    shipping_method='free_shipping',
    shipping_instance=1,
    coupons=None,
    payment_method='clover_payments',
    transaction_id='CLV-SYN-1',
    refunds=None,
    fee_lines=None,
    modified='2026-12-14T15:01:00',
    shipping_addr=None,
    total_tax='0.00',
    shipping_tax='0.00',
    cart_tax='0.00',
):
    sub_d = Decimal(subtotal)
    net_d = Decimal(line_total)
    ship_d = Decimal(shipping_total)
    tax_d = Decimal(total_tax)
    disc_d = sub_d - net_d
    grand_d = net_d + ship_d + tax_d
    addr = shipping_addr or SHIPPING_ADDR
    return {
        'id': order_id,
        'number': str(order_id),
        'status': status,
        'currency': 'USD',
        'prices_include_tax': False,
        'date_created_gmt': '2026-12-14T15:00:00',
        'date_modified_gmt': modified,
        'date_paid_gmt': '2026-12-14T15:01:00' if grand_d > 0 else '',
        'customer_id': 0,
        'payment_method': payment_method,
        'transaction_id': transaction_id,
        'discount_total': format(disc_d, '.2f'),
        'discount_tax': '0.00',
        'shipping_total': format(ship_d, '.2f'),
        'shipping_tax': shipping_tax,
        'cart_tax': cart_tax,
        'total_tax': total_tax,
        'total': format(grand_d, '.2f'),
        'shipping': addr,
        'billing': {**addr, 'email': 'private-customer@example.invalid', 'phone': '555-0199'},
        'line_items': [{
            'id': 5001,
            'product_id': 101,
            'variation_id': 0,
            'sku': 'LM-1OZ',
            'name': 'Dried Lions Mane 1 oz',
            'quantity': 1,
            'subtotal': format(sub_d, '.2f'),
            'total': format(net_d, '.2f'),
            'subtotal_tax': '0.00',
            'total_tax': cart_tax,
            'taxes': [],
        }],
        'shipping_lines': [{
            'id': 6001,
            'method_id': shipping_method,
            'instance_id': shipping_instance,
            'method_title': 'Shipping',
            'total': format(ship_d, '.2f'),
            'total_tax': shipping_tax,
            'taxes': [],
        }],
        'coupon_lines': coupons or [],
        'fee_lines': fee_lines or [],
        'tax_lines': [],
        'refunds': refunds or [],
        'meta_data': [],
    }


class InMemoryInbox:
    """Deterministic in-memory Inbox matching the PostgreSQL Inbox contract."""

    def __init__(self):
        self.receipts = {}  # key -> list of receipt dicts
        self.decisions = {}  # key -> list of decision dicts

    def add_order(self, order):
        raw = json.dumps(order, sort_keys=True).encode()
        event_id = hashlib.sha256(raw).hexdigest()
        parsed, identity = woo_source(raw, SITE, event_id)
        key = ('woocommerce', SITE, str(order['id']))
        row = {
            'event_id': event_id,
            'revision': identity['revision'],
            'state': 'pending',
            'attempts': 0,
            'last_error': None,
            'mushroomprocess': None,
            'erp': None,
            'financial_attempts': 0,
            'financial_next_attempt_at': None,
            'financial_completed_at': None,
            'payload': {**identity, 'order_intake_mode': 'unpaid_pilot_pending'},
            'raw_body': raw,
        }
        # Supersede prior pending decisions when a new revision arrives
        for d in self.decisions.get(key, []):
            if (d['revision'], d['event_id']) != (row['revision'], row['event_id']) and d['status'] == 'approved' and d['outcome'] in ('pending', 'processing'):
                d['status'] = 'superseded'
                d['outcome'] = 'superseded'
        self.receipts.setdefault(key, []).append(row)
        return key, row

    def order_status(self, key):
        return [
            {k: r[k] for k in ('event_id', 'revision', 'state', 'last_error', 'mushroomprocess', 'erp', 'financial_attempts', 'financial_next_attempt_at')}
            for r in self.receipts.get(key, [])
        ]

    def latest_order_source(self, key):
        rows = self.receipts.get(key, [])
        if not rows:
            raise ValueError('No signed receipt')
        latest = max(enumerate(rows), key=lambda p: (p[1]['revision'], p[0]))[1]
        return woo_source(latest['raw_body'], key[1], latest['event_id'])

    def latest_order_context(self, key):
        rows = self.receipts.get(key, [])
        if not rows:
            return None, None, None
        latest = max(enumerate(rows), key=lambda p: (p[1]['revision'], p[0]))[1]
        raw_order, identity = woo_source(latest['raw_body'], key[1], latest['event_id'])
        return raw_order, identity, latest['payload']

    def order_decisions(self, key):
        return list(reversed(self.decisions.get(key, [])))

    def approved_decision(self, key, revision, event_id):
        for d in reversed(self.decisions.get(key, [])):
            if d['revision'] == revision and d['event_id'] == event_id and d['status'] == 'approved':
                return dict(d)
        return None

    def record_operator_decision(
        self, key, *, revision, event_id, commercial_sha256, blocker_code, decision,
        treatment, policy_id, policy_version, policy_reference, actor, actor_roles,
        reason, supporting_reference, status,
    ):
        rows = self.receipts.get(key, [])
        if not rows:
            raise StaleOrderRevisionError('Order not found')
        latest = max(enumerate(rows), key=lambda p: (p[1]['revision'], p[0]))[1]
        if latest['revision'] != revision or latest['event_id'] != event_id:
            raise StaleOrderRevisionError('A newer WooCommerce order revision has arrived')
        for d in self.decisions.get(key, []):
            if d['revision'] == revision and d['event_id'] == event_id and d['status'] in ('approved', 'escalated'):
                if (d['decision'] == decision and d['policy_id'] == policy_id
                        and d['policy_version'] == policy_version and d['treatment'] == treatment
                        and d['commercial_sha256'] == commercial_sha256):
                    return 'duplicate', dict(d)
                raise DecisionConflictError('Conflicting decision already recorded')
        for d in self.decisions.get(key, []):
            if d['status'] == 'approved' and d['outcome'] in ('pending', 'processing'):
                d['status'] = 'superseded'
                d['outcome'] = 'superseded'
        record = {
            'decision_id': str(uuid.uuid4()),
            'provider': key[0],
            'site_key': key[1],
            'external_order_id': key[2],
            'revision': revision,
            'event_id': event_id,
            'commercial_sha256': commercial_sha256,
            'blocker_code': blocker_code,
            'decision': decision,
            'treatment': treatment,
            'policy_id': policy_id,
            'policy_version': policy_version,
            'policy_reference': policy_reference,
            'actor': actor,
            'actor_roles': list(actor_roles),
            'reason': reason,
            'supporting_reference': supporting_reference or None,
            'status': status,
            'outcome': 'pending' if status == 'approved' else 'escalated',
            'outcome_detail': None,
            'decided_at': '2026-12-14T15:05:00Z',
            'outcome_updated_at': '2026-12-14T15:05:00Z',
        }
        self.decisions.setdefault(key, []).append(record)
        if status == 'approved':
            if latest['state'] in ('dead', 'pending'):
                latest['state'] = 'pending'
                latest['attempts'] = 0
                latest['last_error'] = None
            elif latest['state'] == 'done' and latest['financial_completed_at'] is None:
                latest['financial_attempts'] = 0
                latest['last_error'] = None
        else:
            if latest['state'] != 'done':
                latest['state'] = 'dead'
                latest['last_error'] = 'operator_escalated_review'
        return 'accepted', dict(record)

    def note_decision_outcome(self, decision_id, *, outcome, detail=None):
        for rows in self.decisions.values():
            for d in rows:
                if d['decision_id'] == decision_id:
                    d['outcome'] = outcome
                    d['outcome_detail'] = detail

    def routine_order_ids(self, site, cutoff, *, due_only=False, cash=False):
        return sorted({key[2] for key in self.receipts if key[1] == site})

    def claim(self, lease_seconds=60, *, provider='woocommerce', site=None, order_id=None, event_id=None):
        key = (provider, site or SITE, order_id)
        for r in self.receipts.get(key, []):
            if r['state'] == 'pending' and (event_id is None or r['event_id'] == event_id):
                r['state'] = 'leased'
                r['attempts'] += 1
                raw_pending = r['raw_body'] if r['payload'].get('order_intake_mode') == 'unpaid_pilot_pending' else None
                return {
                    'key': (provider, site or SITE, r['event_id']),
                    'order_key': key,
                    'row': r,
                    'payload': r['payload'],
                    'mp_receipt': r['mushroomprocess'],
                    'erp_receipt': r['erp'],
                    'raw_pending': raw_pending,
                    'token': 'lease',
                }
        return None

    def materialize_order(self, claim, event):
        claim['row']['payload'] = event

    def record(self, claim, target, receipt):
        claim['row']['mushroomprocess' if target == 'mp' else 'erp'] = receipt

    def finish(self, claim):
        claim['row']['state'] = 'done'
        claim['row']['last_error'] = None

    def fail(self, claim, error_code, max_attempts=5, retry_seconds=30):
        claim['row']['last_error'] = error_code
        claim['row']['state'] = 'dead' if claim['row']['attempts'] >= max_attempts else 'pending'

    def completed_woo_payment_source(self, key):
        rows = self.receipts.get(key, [])
        latest = max(enumerate(rows), key=lambda p: (p[1]['revision'], p[0]))[1]
        if latest['state'] != 'done':
            raise ValueError('Not done')
        source, _ = woo_source(latest['raw_body'], key[1], latest['event_id'])
        return latest['payload'], source['number']

    def completed_order(self, key):
        event, _ = self.completed_woo_payment_source(key)
        return event

    def claim_routine_finance(self, key, event_id):
        for r in self.receipts.get(key, []):
            if r['event_id'] == event_id and r['state'] == 'done' and r['financial_completed_at'] is None:
                r['financial_attempts'] += 1
                return ('fin-token', r['financial_attempts'])
        return None

    def note_routine_financial_result(self, key, event_id, claim, *, retryable=None):
        code = None
        if retryable is True:
            code = 'routine_financial_retry'
        elif retryable is False:
            code = 'routine_financial_review'
        for r in self.receipts.get(key, []):
            if r['event_id'] == event_id:
                r['last_error'] = code
                if code is None:
                    r['financial_completed_at'] = '2026-12-14T15:06:00Z'
        return code

    def note_confirmed_ledger(self, key, event_id):
        for r in self.receipts.get(key, []):
            if r['event_id'] == event_id:
                r['financial_completed_at'] = '2026-12-14T15:06:00Z'
                r['last_error'] = None

    def requeue_held_order(self, key, event_id):
        for r in self.receipts.get(key, []):
            if (r['event_id'] == event_id and r['state'] == 'dead' and r['erp'] is None
                    and (r['mushroomprocess'] or {}).get('status') in ('applied', 'duplicate')):
                r['state'] = 'pending'
                r['attempts'] = 0
                r['last_error'] = None
                return True
        return False

    def requeue_routine_finance(self, key, event_id):
        return False


def call_wsgi(app, method, path, *, token=OPERATOR_TOKEN, actor=None, body=None,
              verified_actor=None, identity_key=None, identity_timestamp=None, extra_headers=None):
    headers = {}
    if token is not None:
        headers['HTTP_AUTHORIZATION'] = 'Bearer ' + token
    if actor is not None:
        headers['HTTP_X_OPERATOR_ACTOR'] = actor
    if verified_actor is not None and identity_key is not None:
        import time as _time
        ts = int(_time.time()) if identity_timestamp is None else int(identity_timestamp)
        headers['HTTP_X_OPERATOR_VERIFIED_ACTOR'] = verified_actor
        headers['HTTP_X_OPERATOR_VERIFIED_TIMESTAMP'] = str(ts)
        headers['HTTP_X_OPERATOR_VERIFIED_SIGNATURE'] = sign_operator_identity(
            verified_actor, method, path, ts, identity_key,
        )
    if extra_headers:
        headers.update(extra_headers)
    raw = b''
    if body is not None:
        raw = json.dumps(body).encode()
        headers['CONTENT_TYPE'] = 'application/json'
        headers['CONTENT_LENGTH'] = str(len(raw))
    environ = {
        'REQUEST_METHOD': method,
        'PATH_INFO': path,
        'QUERY_STRING': '',
        'wsgi.input': io.BytesIO(raw),
        **headers,
    }
    captured = []
    out, = app(environ, lambda status, hdrs: captured.append((status, hdrs)))
    return captured[0][0], json.loads(out)


class GuidedDecisionsAcceptanceTests(unittest.TestCase):
    def make_app(self, inbox, ledgers, *, config=None, decision_token=DECISION_TOKEN,
                 actor_tokens=None, identity_signing_key=IDENTITY_SIGNING_KEY, resume_trigger=None):
        return mount_operator_admission(
            Mock(), inbox, Mock(), SITE, OPERATOR_TOKEN,
            admission_status,
            lambda mp, key: ledgers.get(key, {'mp_status': 'missing'}),
            erp_origin=ERP_ORIGIN,
            config=config if config is not None else BASE_CONFIG,
            decision_token=decision_token,
            actor_tokens=ACTOR_TOKENS if actor_tokens is None else actor_tokens,
            identity_signing_key=identity_signing_key,
            resume_trigger=resume_trigger,
        )

    def _run_deliver(self, inbox, key, *, mp_calls=None, erp_calls=None, config=None, operator_decision=None):
        cfg = config or BASE_CONFIG
        mp_calls = mp_calls if mp_calls is not None else []
        erp_calls = erp_calls if erp_calls is not None else []

        def mp_target(operational):
            self.assertNotIn('operator_decision', operational)
            mp_calls.append(operational)
            return {'status': 'applied', 'provider': 'woocommerce', 'site_key': SITE, 'external_order_id': key[2]}

        mp_target.has_admitted_order = lambda ident: False
        mp_target.link_erp = lambda event, erp: None

        class StubERP:
            production = True
            mapping_policy = {**DRAFT_POLICY, 'routine': True, 'gift_only': False}

            def mapped_draft(self, event):
                return compile_draft(event, DRAFT_POLICY)

            def validate_production(self, event):
                return True

            def __call__(self, event, mp_receipt):
                erp_calls.append(event)
                return {
                    'status': 'staged',
                    'sales_order': f'SO-SYN-{key[2]}',
                    'tax_evidence': 'channel_checkout_validated',
                }

        pilot_cfg = {
            'mappings': MAPPINGS,
            'gateways': {'clover_payments': 'clover', '': 'manual_unpaid', 'cod': 'cash'},
            'pilot_items': frozenset([ITEM_CODE]),
            'reviewed_mapping': True,
            'clover_capture_pilot': True,
            'production': True,
            'channel_tax_policy': CHANNEL_POLICY,
            'guided_config': cfg,
        }
        if operator_decision is not None:
            pilot_cfg['operator_decision'] = operator_decision
        deliver_one(inbox, mp_target, StubERP(), site=SITE, order_id=key[2], pilot_configs={SITE: pilot_cfg})
        return mp_calls, erp_calls

    def test_automatic_paid_free_shipping_and_free_merchandise_orders_need_no_approval(self):
        cases = [
            ('ordinary_paid', make_woo_order(301, subtotal='24.00', line_total='24.00', shipping_total='6.00', shipping_method='flat_rate', shipping_instance=2)),
            ('free_shipping_coupon', make_woo_order(302, subtotal='24.00', line_total='24.00', shipping_total='0.00', shipping_method='free_shipping', shipping_instance=1, coupons=[{'code': 'freeship', 'discount': '0.00', 'discount_tax': '0.00'}])),
            ('free_merch_paid_shipping', make_woo_order(303, subtotal='24.00', line_total='0.00', shipping_total='6.00', shipping_method='flat_rate', shipping_instance=2, coupons=[{'code': 'freemerch100', 'discount': '24.00', 'discount_tax': '0.00'}])),
        ]
        for label, order in cases:
            with self.subTest(case=label):
                inbox = InMemoryInbox()
                key, _ = inbox.add_order(order)
                mp_calls, erp_calls = self._run_deliver(inbox, key)
                self.assertEqual(len(mp_calls), 1)
                self.assertEqual(len(erp_calls), 1)
                self.assertEqual(inbox.order_status(key)[0]['state'], 'done')
                self.assertIsNone(inbox.order_status(key)[0]['last_error'])

    def test_owner_gift_guided_approval_and_automatic_resumption_end_to_end(self):
        inbox = InMemoryInbox()
        ledgers = {}
        resumed = []
        gift = make_woo_order(
            401, subtotal='48.00', line_total='0.00', shipping_total='0.00',
            shipping_method='free_shipping', shipping_instance=1,
            coupons=[{'code': 'ownergift', 'discount': '48.00', 'discount_tax': '0.00'}],
            payment_method='', transaction_id='',
        )
        key, row = inbox.add_order(gift)

        # 1. Initial automatic cycle holds BEFORE reserving inventory or creating ERP Sales Order.
        mp_calls, erp_calls = self._run_deliver(inbox, key)
        self.assertEqual(len(mp_calls), 0)
        self.assertEqual(len(erp_calls), 0)
        self.assertEqual(inbox.order_status(key)[0]['last_error'], 'owner_distribution_decision_required')

        app = self.make_app(inbox, ledgers, resume_trigger=lambda k, ev: resumed.append((k, ev)) or True)

        # 2. Cultivator inspects GET: sees exact business question, amounts, policy, and unauthorized flag.
        status, body = call_wsgi(app, 'GET', '/operator/admission/401', actor='cultivator@danks.store')
        self.assertEqual(status, '200 OK')
        self.assertEqual(body['operational_state'], 'decision_required')
        self.assertEqual(body['operational_label'], 'Decision required')
        self.assertEqual(body['blocker']['question'], 'Is this order a personal gift from the owner?')
        self.assertEqual(body['amounts']['subtotal'], '48.00')
        self.assertEqual(body['amounts']['discount_total'], '48.00')
        self.assertEqual(body['amounts']['total'], '0.00')
        self.assertEqual(body['blocker']['policy']['policy_id'], 'owner-gift-2026')
        self.assertFalse(body['blocker']['authorization']['actor_authorized'])
        # Ensure ZERO customer PII or secret leakage
        dumped = json.dumps(body)
        for secret_or_pii in ('PrivateFirst', 'PrivateLast', '123 Secret Street', 'private-customer@example.invalid', '555-0199', OPERATOR_TOKEN, 'owner@danks.store'):
            self.assertNotIn(secret_or_pii, dumped)

        # 3. Cultivator attempting POST /decision is rejected server-side with 403 Forbidden.
        decision_body = {
            'event_id': body['order_identity']['event_id'],
            'revision': body['order_identity']['revision'],
            'commercial_sha256': body['order_identity']['commercial_sha256'],
            'decision': 'approve_owner_gift',
            'policy_id': 'owner-gift-2026',
            'policy_version': 1,
            'actor': 'cultivator@danks.store',
            'reason': 'Trying to self-approve gift',
        }
        status, denied = call_wsgi(app, 'POST', '/operator/admission/401/decision', token=TOKEN_BY_ACTOR['cultivator@danks.store'], actor='cultivator@danks.store', body=decision_body)
        self.assertEqual(status, '403 Forbidden')
        self.assertEqual(denied['error'], 'unauthorized_actor')
        self.assertEqual(len(inbox.order_decisions(key)), 0)

        # 4. Authorized Owner inspects GET and approves personal owner gift.
        status, owner_view = call_wsgi(app, 'GET', '/operator/admission/401', actor='owner@danks.store')
        self.assertEqual(status, '200 OK')
        self.assertTrue(owner_view['blocker']['authorization']['actor_authorized'])

        owner_body = dict(decision_body, actor='owner@danks.store', reason='Personal gift for family friend', supporting_reference='GIFT-MEMO-401')
        status, accepted = call_wsgi(app, 'POST', '/operator/admission/401/decision', token=TOKEN_BY_ACTOR['owner@danks.store'], actor='owner@danks.store', body=owner_body)
        self.assertEqual(status, '202 Accepted')
        self.assertFalse(accepted['idempotent'])
        self.assertTrue(accepted['resumption']['queued'])
        self.assertTrue(accepted['resumption']['triggered'])
        self.assertEqual(len(resumed), 1)
        self.assertEqual(inbox.order_status(key)[0]['state'], 'pending')

        # 5. Duplicate submission is idempotent (200 OK, no duplicate decision or trigger).
        status, dup = call_wsgi(app, 'POST', '/operator/admission/401/decision', token=TOKEN_BY_ACTOR['owner@danks.store'], actor='owner@danks.store', body=owner_body)
        self.assertEqual(status, '200 OK')
        self.assertTrue(dup['idempotent'])
        self.assertEqual(len(inbox.order_decisions(key)), 1)
        self.assertEqual(len(resumed), 1)

        # 6. Conflicting decision on the same revision is rejected (409 Conflict).
        conflict_body = dict(owner_body, decision='escalate_administrator')
        status, conflict = call_wsgi(app, 'POST', '/operator/admission/401/decision', token=TOKEN_BY_ACTOR['owner@danks.store'], actor='owner@danks.store', body=conflict_body)
        self.assertEqual(status, '409 Conflict')
        self.assertEqual(conflict['error'], 'decision_conflict')

        # 7. Background cycle automatically resumes with signed operator decision and completes without Payment Entry.
        approved = inbox.approved_decision(key, row['revision'], row['event_id'])
        envelope = sign_decision_attestation(approved, SIGNING_KEY)
        mp_calls, erp_calls = self._run_deliver(inbox, key, operator_decision=envelope)
        self.assertEqual(len(mp_calls), 1)
        self.assertEqual(len(erp_calls), 1)
        self.assertEqual(erp_calls[0]['operator_decision'], envelope)

        # Simulate ERP zero-balance invoice & MP confirmation (no Payment Entry!)
        ledgers[key] = {
            'mp_status': 'processing',
            'reservation_confirmed': True,
            'inventory_committed': False,
            'sales_order': 'SO-SYN-401',
            'sales_invoice': 'SI-SYN-401',
            'payment_entry': None,
            'revision': row['revision'],
            'held_units': 1,
            'shipped_units': 0,
        }
        inbox.note_decision_outcome(approved['decision_id'], outcome='completed', detail={'sales_order': 'SO-SYN-401', 'sales_invoice': 'SI-SYN-401', 'payment_entry': None})

        status, ready = call_wsgi(app, 'GET', '/operator/admission/401', actor='cultivator@danks.store')
        self.assertEqual(status, '200 OK')
        self.assertEqual(ready['operational_state'], 'ready_for_fulfillment')
        self.assertTrue(ready['fulfillment_prerequisites_verified'])
        self.assertTrue(ready['erp_links']['sales_order'])
        self.assertTrue(ready['erp_links']['sales_invoice'])
        self.assertFalse(ready['erp_links']['payment_entry'])
        self.assertEqual(ready['active_decision']['outcome'], 'completed')

    def test_changed_order_revision_rejects_stale_decision_and_supersedes_pending(self):
        inbox = InMemoryInbox()
        ledgers = {}
        gift_v1 = make_woo_order(
            402, subtotal='24.00', line_total='0.00', shipping_total='0.00',
            coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}],
            payment_method='', transaction_id='', modified='2026-12-14T15:01:00',
        )
        key, row_v1 = inbox.add_order(gift_v1)
        self._run_deliver(inbox, key)
        app = self.make_app(inbox, ledgers)
        _, view_v1 = call_wsgi(app, 'GET', '/operator/admission/402', actor='owner@danks.store')

        # Order changes in WooCommerce (new revision arrives before approval submitted)
        gift_v2 = make_woo_order(
            402, subtotal='48.00', line_total='0.00', shipping_total='0.00',
            coupons=[{'code': 'ownergift', 'discount': '48.00', 'discount_tax': '0.00'}],
            payment_method='', transaction_id='', modified='2026-12-14T15:05:00',
        )
        inbox.add_order(gift_v2)

        stale_payload = {
            'event_id': view_v1['order_identity']['event_id'],
            'revision': view_v1['order_identity']['revision'],
            'commercial_sha256': view_v1['order_identity']['commercial_sha256'],
            'decision': 'approve_owner_gift',
            'policy_id': 'owner-gift-2026',
            'policy_version': 1,
            'actor': 'owner@danks.store',
            'reason': 'Approving stale snapshot',
        }
        status, err = call_wsgi(app, 'POST', '/operator/admission/402/decision', token=TOKEN_BY_ACTOR['owner@danks.store'], actor='owner@danks.store', body=stale_payload)
        self.assertEqual(status, '409 Conflict')
        self.assertEqual(err['error'], 'stale_order_revision')

    def test_every_stored_error_and_open_step_has_its_own_actionable_message(self):
        """A new code without an explanation would reach the operator as "ask an administrator"."""
        order = make_woo_order(510, subtotal='24.00', line_total='24.00')
        ledger = {'sales_order': 'SO-SYN-510', 'revision': 1, 'mp_status': 'processing'}
        receipt = {'event_id': 'synthetic', 'revision': 1, 'mushroomprocess': {'status': 'applied'},
                   'erp': {'status': 'staged'}}

        def report(ledger, **state):
            receipts = [{**receipt, 'last_error': None, **state}]
            return evaluate_admission(admission_status(receipts, ledger), receipts=receipts, ledger=ledger,
                                      raw_order=order, config={}, site=SITE, order_id='510')

        codes = DELIVERY_ERROR_CODES | set(FINANCIAL_REVIEW_CODES)
        self.assertEqual(codes - ADMIN_EXPLANATIONS.keys(), set())
        for code in sorted(codes):
            with self.subTest(code=code):
                blocker = report({}, state='dead', last_error=code, mushroomprocess=None, erp=None)['blocker']
                self.assertEqual((blocker['code'], blocker['title'], blocker['next_action'], blocker['allowed_decisions']),
                                 (code, *ADMIN_EXPLANATIONS[code], []))

        steps = [
            ('review_and_admit', report({}, state='dead', mushroomprocess=None, erp=None)),
            ('finish_erp_target', report({}, state='dead', erp=None)),
            ('review_order_status', report({**ledger, 'mp_status': 'cancelled'}, state='done')),
            ('reconcile_delivery_revision', report({**ledger, 'revision': 2}, state='done')),
            ('verify_financial_evidence_and_reservation', report(ledger, state='done')),
            ('verify_invoice_link', report({**ledger, 'reservation_confirmed': True}, state='done')),
        ]
        for step, shown in steps:
            with self.subTest(step=step):
                self.assertFalse(shown['fulfillment_prerequisites_verified'])
                self.assertEqual((shown['next_step'], shown['blocker']['title'], shown['blocker']['next_action']),
                                 (step, *ADMIN_EXPLANATIONS[step]))

    def test_hard_stop_exceptions_cannot_be_overridden_by_any_approval_button(self):
        bad_orders = [
            ('contradictory_payment_on_zero', make_woo_order(501, subtotal='24.00', line_total='0.00', coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}], payment_method='clover_payments', transaction_id='CLV-BOGUS')),
            ('refund_present', make_woo_order(502, subtotal='24.00', line_total='0.00', coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}], payment_method='', transaction_id='', refunds=[{'id': 9, 'total': '0.00'}])),
            ('fee_present', make_woo_order(503, subtotal='24.00', line_total='0.00', coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}], payment_method='', transaction_id='', fee_lines=[{'id': 1, 'total': '0.00'}])),
            ('unapproved_coupon', make_woo_order(504, subtotal='24.00', line_total='0.00', coupons=[{'code': 'mystery_coupon', 'discount': '24.00', 'discount_tax': '0.00'}], payment_method='', transaction_id='')),
            ('cancelled_status', make_woo_order(505, status='cancelled', subtotal='24.00', line_total='0.00', coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}], payment_method='', transaction_id='')),
            ('exceeds_max_discount', make_woo_order(506, subtotal='500.00', line_total='0.00', coupons=[{'code': 'ownergift', 'discount': '500.00', 'discount_tax': '0.00'}], payment_method='', transaction_id='')),
            ('unknown_destination_tax', make_woo_order(507, subtotal='24.00', line_total='0.00', coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}], payment_method='', transaction_id='', shipping_addr={**SHIPPING_ADDR, 'address_1': '999 Unreviewed Rd', 'state': 'AK', 'postcode': '99501'})),
        ]
        for label, order in bad_orders:
            with self.subTest(case=label):
                inbox = InMemoryInbox()
                key, row = inbox.add_order(order)
                self._run_deliver(inbox, key)
                app = self.make_app(inbox, {})
                status, body = call_wsgi(app, 'GET', f'/operator/admission/{order["id"]}', actor='owner@danks.store')
                self.assertEqual(status, '200 OK')
                self.assertEqual(body['operational_state'], 'administrator_review_required')
                self.assertEqual(body['blocker']['allowed_decisions'], [])

                # Even Owner force-POSTing an approval decision is rejected 409 Conflict
                attempt = {
                    'event_id': row['event_id'],
                    'revision': row['revision'],
                    'commercial_sha256': body['order_identity']['commercial_sha256'],
                    'decision': 'approve_owner_gift',
                    'policy_id': 'owner-gift-2026',
                    'policy_version': 1,
                    'actor': 'owner@danks.store',
                    'reason': 'Attempting forbidden override',
                }
                post_status, post_body = call_wsgi(app, 'POST', f'/operator/admission/{order["id"]}/decision', token=TOKEN_BY_ACTOR['owner@danks.store'], actor='owner@danks.store', body=attempt)
                self.assertEqual(post_status, '409 Conflict')
                self.assertEqual(post_body['error'], 'decision_not_allowed')

    def test_promotional_and_shipping_exception_guided_decisions(self):
        # 1. Promotional distribution
        inbox = InMemoryInbox()
        promo = make_woo_order(
            601, subtotal='30.00', line_total='0.00', shipping_total='0.00',
            coupons=[{'code': 'promogift', 'discount': '30.00', 'discount_tax': '0.00'}],
            payment_method='', transaction_id='',
        )
        key, _ = inbox.add_order(promo)
        self._run_deliver(inbox, key)
        app = self.make_app(inbox, {})
        _, view = call_wsgi(app, 'GET', '/operator/admission/601', actor='accountant@danks.store')
        self.assertEqual(view['operational_state'], 'decision_required')
        self.assertEqual(view['blocker']['allowed_decisions'][0]['decision'], 'approve_promotional_distribution')
        self.assertTrue(view['blocker']['allowed_decisions'][0]['actor_authorized'])

        # 2. Discretionary shipping discrepancy within policy
        inbox2 = InMemoryInbox()
        ship_exc = make_woo_order(
            602, subtotal='24.00', line_total='24.00', shipping_total='10.00',
            shipping_method='flat_rate', shipping_instance=99,
            payment_method='clover_payments', transaction_id='CLV-602',
        )
        key2, row2 = inbox2.add_order(ship_exc)
        self._run_deliver(inbox2, key2)
        self.assertEqual(inbox2.order_status(key2)[0]['last_error'], 'shipping_discrepancy_decision_required')
        app2 = self.make_app(inbox2, {})
        _, view2 = call_wsgi(app2, 'GET', '/operator/admission/602', actor='lead@danks.store')
        self.assertEqual(view2['operational_state'], 'decision_required')
        self.assertEqual(view2['blocker']['allowed_decisions'][0]['decision'], 'approve_shipping_exception')
        self.assertTrue(view2['blocker']['allowed_decisions'][0]['actor_authorized'])

        st, _ = call_wsgi(app2, 'POST', '/operator/admission/602/decision', token=TOKEN_BY_ACTOR['lead@danks.store'], actor='lead@danks.store', body={
            'event_id': row2['event_id'],
            'revision': row2['revision'],
            'commercial_sha256': None,
            'decision': 'approve_shipping_exception',
            'policy_id': 'ship-exception-2026',
            'policy_version': 1,
            'actor': 'lead@danks.store',
            'reason': 'Approved flat-rate shipping exception under policy',
        })
        self.assertEqual(st, '202 Accepted')
        approved = inbox2.approved_decision(key2, row2['revision'], row2['event_id'])
        envelope = sign_decision_attestation(approved, SIGNING_KEY)
        mp_calls, erp_calls = self._run_deliver(inbox2, key2, operator_decision=envelope)
        self.assertEqual(len(mp_calls), 1)
        self.assertEqual(len(erp_calls), 1)
        self.assertEqual(inbox2.order_status(key2)[0]['state'], 'done')

    def test_separate_decision_token_isolates_read_from_write_capability(self):
        inbox = InMemoryInbox()
        gift = make_woo_order(
            650, subtotal='24.00', line_total='0.00',
            coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}],
            payment_method='', transaction_id='',
        )
        key, row = inbox.add_order(gift)
        self._run_deliver(inbox, key)
        app = self.make_app(inbox, {}, decision_token=DECISION_TOKEN)

        # Read works with OPERATOR_TOKEN
        st, view = call_wsgi(app, 'GET', '/operator/admission/650', token=OPERATOR_TOKEN, actor='owner@danks.store')
        self.assertEqual(st, '200 OK')
        payload = {
            'event_id': row['event_id'],
            'revision': row['revision'],
            'commercial_sha256': view['order_identity']['commercial_sha256'],
            'decision': 'approve_owner_gift',
            'policy_id': 'owner-gift-2026',
            'policy_version': 1,
            'actor': 'owner@danks.store',
            'reason': 'Owner gift approval',
        }
        # Read-only token CANNOT submit decision even with spoofed browser actor header/body
        st, err = call_wsgi(app, 'POST', '/operator/admission/650/decision', token=OPERATOR_TOKEN, actor='owner@danks.store', body=payload)
        self.assertEqual(st, '403 Forbidden')
        self.assertEqual(err['error'], 'unverified_operator_identity')
        # DECISION_TOKEN without server-signed identity assertion is also rejected
        st, err = call_wsgi(app, 'POST', '/operator/admission/650/decision', token=DECISION_TOKEN, actor='owner@danks.store', body=payload)
        self.assertEqual(st, '403 Forbidden')
        self.assertEqual(err['error'], 'unverified_operator_identity')
        # DECISION_TOKEN + valid HMAC-signed server identity assertion succeeds
        st, _ = call_wsgi(app, 'POST', '/operator/admission/650/decision', token=DECISION_TOKEN,
                          verified_actor='owner@danks.store', identity_key=IDENTITY_SIGNING_KEY, body=payload)
        self.assertEqual(st, '202 Accepted')

    def test_spoofed_browser_actor_and_role_claims_are_rejected(self):
        inbox = InMemoryInbox()
        gift = make_woo_order(
            651, subtotal='36.00', line_total='0.00',
            coupons=[{'code': 'ownergift', 'discount': '36.00', 'discount_tax': '0.00'}],
            payment_method='', transaction_id='',
        )
        key, row = inbox.add_order(gift)
        self._run_deliver(inbox, key)
        app = self.make_app(inbox, {})
        _, view = call_wsgi(app, 'GET', '/operator/admission/651', actor='cultivator@danks.store')
        base_payload = {
            'event_id': row['event_id'],
            'revision': row['revision'],
            'commercial_sha256': view['order_identity']['commercial_sha256'],
            'decision': 'approve_owner_gift',
            'policy_id': 'owner-gift-2026',
            'policy_version': 1,
            'reason': 'Spoofed browser approval attempt',
        }
        # 1. Cultivator token spoofing owner in body['actor'] is rejected 403 spoofed_actor
        st, err = call_wsgi(
            app, 'POST', '/operator/admission/651/decision',
            token=TOKEN_BY_ACTOR['cultivator@danks.store'],
            body=dict(base_payload, actor='owner@danks.store'),
        )
        self.assertEqual(st, '403 Forbidden')
        self.assertEqual(err['error'], 'spoofed_actor')

        # 2. Cultivator token spoofing owner in X-Operator-Actor header is rejected 403 spoofed_actor
        st, err = call_wsgi(
            app, 'POST', '/operator/admission/651/decision',
            token=TOKEN_BY_ACTOR['cultivator@danks.store'],
            actor='owner@danks.store',
            body=base_payload,
        )
        self.assertEqual(st, '403 Forbidden')
        self.assertEqual(err['error'], 'spoofed_actor')

        # 3. Signed proxy identity for cultivator spoofing owner in header/body is rejected 403 spoofed_actor
        st, err = call_wsgi(
            app, 'POST', '/operator/admission/651/decision',
            token=DECISION_TOKEN,
            verified_actor='cultivator@danks.store',
            identity_key=IDENTITY_SIGNING_KEY,
            actor='owner@danks.store',
            body=base_payload,
        )
        self.assertEqual(st, '403 Forbidden')
        self.assertEqual(err['error'], 'spoofed_actor')

        # 4. Expired or tampered server identity signature is rejected 403 unverified_operator_identity
        st, err = call_wsgi(
            app, 'POST', '/operator/admission/651/decision',
            token=DECISION_TOKEN,
            verified_actor='owner@danks.store',
            identity_key=IDENTITY_SIGNING_KEY,
            identity_timestamp=1700000000,
            body=base_payload,
        )
        self.assertEqual(st, '403 Forbidden')
        self.assertEqual(err['error'], 'unverified_operator_identity')

        # 5. Browser-supplied role or authorization fields are rejected 400 untrusted_authorization_fields
        st, err = call_wsgi(
            app, 'POST', '/operator/admission/651/decision',
            token=TOKEN_BY_ACTOR['cultivator@danks.store'],
            body=dict(base_payload, actor_roles=['owner'], actor_authorized=True),
        )
        self.assertEqual(st, '400 Bad Request')
        self.assertEqual(err['error'], 'untrusted_authorization_fields')
        self.assertEqual(len(inbox.order_decisions(key)), 0)

    def test_above_admission_limit_hold_is_hard_stop_and_safe_error_code(self):
        from inbox import ADMISSION_LIMIT_REVIEW, ORDER_REVIEW_CODES
        self.assertIn(ADMISSION_LIMIT_REVIEW, ORDER_REVIEW_CODES)
        inbox = InMemoryInbox()
        paid = make_woo_order(652, subtotal='600.00', line_total='600.00', shipping_total='0.00')
        key, row = inbox.add_order(paid)
        row['state'] = 'dead'
        row['last_error'] = ADMISSION_LIMIT_REVIEW
        app = self.make_app(inbox, {})
        st, view = call_wsgi(app, 'GET', '/operator/admission/652', actor='owner@danks.store')
        self.assertEqual(st, '200 OK')
        self.assertEqual(view['operational_state'], 'administrator_review_required')
        self.assertEqual(view['blocker']['code'], ADMISSION_LIMIT_REVIEW)
        self.assertIn('ceiling', view['blocker']['title'].lower())
        self.assertEqual(view['blocker']['allowed_decisions'], [])
        self.assertEqual(view['safe_retry_event_id'], row['event_id'])

    def test_erp_verify_guided_decision_enforces_hmac_policy_and_zero_balance_invariants(self):
        fake_frappe = SimpleNamespace(
            conf={'commerce_channel_tax_evidence_key': SIGNING_KEY},
            local=SimpleNamespace(site='erp.danks.store'),
        )
        with patch.dict(sys.modules, {'frappe': fake_frappe}):
            import importlib
            import rootedops_commerce.routine_order as erp_routine
            importlib.reload(erp_routine)

            gift = make_woo_order(
                701, subtotal='48.00', line_total='0.00',
                coupons=[{'code': 'ownergift', 'discount': '48.00', 'discount_tax': '0.00'}],
                payment_method='', transaction_id='',
            )
            raw = json.dumps(gift, sort_keys=True).encode()
            event_id = hashlib.sha256(raw).hexdigest()
            parsed, identity = woo_source(raw, SITE, event_id)
            event = normalize_order(
                parsed, identity, MAPPINGS, {'clover_payments': 'clover', '': 'manual_unpaid'},
                pilot_items=frozenset([ITEM_CODE]), reviewed_mapping=True,
                clover_capture_pilot=True, production=True, channel_tax_policy=CHANNEL_POLICY,
            )
            quote = event['channel_tax_evidence']
            erp_policy = {
                'version': 1,
                'enabled': True,
                'policy_id': 'routine-2026',
                'tax_policy_id': CHANNEL_POLICY['policy_id'],
                'company': DRAFT_POLICY['company'],
                'selling_price_list': DRAFT_POLICY['selling_price_list'],
                'guest_customer': DRAFT_POLICY['guest_customer'],
                'posting_date_basis': 'same_utc_checkout_and_paid_day',
                'valid_from': '2026-12-01',
                'valid_through': '2026-12-31',
                'guided_decisions': GUIDED_POLICY,
            }
            decision_rec = {
                'decision_id': str(uuid.uuid4()),
                'provider': 'woocommerce',
                'site_key': SITE,
                'external_order_id': '701',
                'revision': event['revision'],
                'event_id': event['event_id'],
                'commercial_sha256': event['commercial_sha256'],
                'decision': 'approve_owner_gift',
                'treatment': 'owner_distribution',
                'policy_id': 'owner-gift-2026',
                'policy_version': 1,
                'policy_reference': 'REV-OWNER-GIFT-2026',
                'actor': 'owner@danks.store',
                'reason': 'Owner personal gift',
                'supporting_reference': 'MEMO-701',
                'decided_at': '2026-12-14T15:05:00Z',
            }
            envelope = sign_decision_attestation(decision_rec, SIGNING_KEY)
            review = erp_routine.verify_guided_decision(event, quote, erp_policy, envelope, day='2026-12-14')
            self.assertEqual(review['treatment'], 'owner_distribution')
            self.assertEqual(review['review_reference'], 'REV-OWNER-GIFT-2026')
            self.assertEqual(review['actor'], 'owner@danks.store')

            # Tampered signature rejected
            tampered = {'decision': dict(envelope['decision'], actor='attacker@example.invalid'), 'signature': envelope['signature']}
            with self.assertRaisesRegex(ValueError, 'signature'):
                erp_routine.verify_guided_decision(event, quote, erp_policy, tampered, day='2026-12-14')

            # Wrong revision rejected
            wrong_rev = sign_decision_attestation(dict(decision_rec, revision=event['revision'] + 1), SIGNING_KEY)
            with self.assertRaisesRegex(ValueError, 'exact order revision'):
                erp_routine.verify_guided_decision(event, quote, erp_policy, wrong_rev, day='2026-12-14')

            # Historical gift_only workflow still works identically without operator_decision
            hist_policy = dict(
                erp_policy,
                gift_only=True,
                owner_distribution={
                    'coupon_code': 'ownergift',
                    'review_reference': 'HIST-GIFT-2026',
                    'items': [ITEM_CODE],
                    'max_discount': '250.00',
                    'destinations': {ADDR_REF: 'tx-no-collection-2026'},
                },
            )
            hist_review = erp_routine.zero_checkout_review(event, quote, hist_policy)
            self.assertEqual(hist_review, {'treatment': 'owner_distribution', 'review_reference': 'HIST-GIFT-2026'})

    def test_interrupted_admission_recovers_existing_hold_and_erp_without_duplicates(self):
        inbox = InMemoryInbox()
        gift = make_woo_order(
            801, subtotal='24.00', line_total='0.00',
            coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}],
            payment_method='', transaction_id='',
        )
        key, row = inbox.add_order(gift)
        # Simulate crash after MP inventory hold applied, before ERP staging finished
        row['state'] = 'dead'
        row['last_error'] = 'erp_staging:transport'
        row['mushroomprocess'] = {'status': 'applied', 'provider': 'woocommerce', 'site_key': SITE, 'external_order_id': '801'}
        row['erp'] = None

        app = self.make_app(inbox, {key: {'mp_status': 'processing', 'held_units': 1, 'reservation_confirmed': False}})
        st, body = call_wsgi(app, 'GET', '/operator/admission/801', actor='cultivator@danks.store')
        self.assertEqual(st, '200 OK')
        self.assertEqual(body['operational_state'], 'automatic_retry_pending')
        self.assertEqual(body['safe_retry_event_id'], row['event_id'])

        # Safe retry requeues ONLY the paused receipt; mp_target is NOT called again!
        st, retried = call_wsgi(app, 'POST', f'/operator/admission/801/retry/{row["event_id"]}')
        self.assertEqual(st, '202 Accepted')
        self.assertTrue(retried['resumption']['queued'])
        self.assertEqual(row['state'], 'pending')

        # Prepare materialized payload and deliver: MP is skipped because mp_receipt already exists
        raw_order, identity = woo_source(row['raw_body'], SITE, row['event_id'])
        event = normalize_order(
            raw_order, identity, MAPPINGS, {'clover_payments': 'clover', '': 'manual_unpaid'},
            pilot_items=frozenset([ITEM_CODE]), reviewed_mapping=True, clover_capture_pilot=True,
            production=True, channel_tax_policy=CHANNEL_POLICY,
        )
        draft, quote = compile_draft(event, DRAFT_POLICY)
        event['compiled_draft'] = {'draft': draft, 'quote': quote}
        row['payload'] = event

        mp_calls, erp_calls = self._run_deliver(inbox, key)
        self.assertEqual(len(mp_calls), 0)  # Existing MP hold preserved — zero duplicate hold!
        self.assertEqual(len(erp_calls), 1)
        self.assertEqual(row['state'], 'done')

    def test_interim_shared_authorized_principal_via_server_decision_token(self):
        import os
        from unittest.mock import patch
        import production_order

        interim_token = 'I' * 64
        interim_principal = 'appsmith-operator@danks.store'
        with patch.dict(os.environ, {
            'COMMERCE_ORDER_DECISION_TOKEN': interim_token,
            'COMMERCE_ORDER_DECISION_PRINCIPAL': interim_principal,
        }, clear=False):
            os.environ.pop('COMMERCE_OPERATOR_IDENTITY_KEY', None)
            os.environ.pop('COMMERCE_ORDER_ACTOR_TOKENS_FILE', None)
            tokens = production_order._load_operator_actor_tokens()
            proxy_tok = production_order._proxy_decision_token()
        self.assertEqual(tokens, {interim_token: interim_principal})
        self.assertIsNone(proxy_tok)

        inbox = InMemoryInbox()
        gift = make_woo_order(
            805, subtotal='24.00', line_total='0.00',
            coupons=[{'code': 'ownergift', 'discount': '24.00', 'discount_tax': '0.00'}],
            payment_method='', transaction_id='',
        )
        key, row = inbox.add_order(gift)
        row['state'] = 'dead'
        row['last_error'] = 'owner_distribution_decision_required'
        cfg = {
            **BASE_CONFIG,
            'guided_decisions': {
                **GUIDED_POLICY,
                'authorities': {
                    'roles': {
                        **GUIDED_POLICY['authorities']['roles'],
                        'owner': [*GUIDED_POLICY['authorities']['roles']['owner'], interim_principal],
                    },
                },
            },
        }
        ro_token = 'R' * 64
        app = mount_operator_admission(
            lambda e, sr: (sr('404 Not Found', []), [b''])[1],
            inbox, {}, SITE, ro_token,
            admission_status, lambda mp, k: {},
            erp_origin='https://erp.danks.store',
            config=cfg,
            actor_tokens=tokens,
        )
        # Browser sends NO X-Operator-Actor header and NO body.actor; server derives principal from server token!
        st, status_body = call_wsgi(app, 'GET', '/operator/admission/805', token=interim_token)
        self.assertEqual(st, '200 OK')
        self.assertTrue(status_body['blocker']['authorization']['actor_authorized'])
        self.assertEqual(status_body['blocker']['authorization']['actor'], interim_principal)

        opt = status_body['blocker']['allowed_decisions'][0]
        payload = {
            'event_id': row['event_id'],
            'revision': row['revision'],
            'commercial_sha256': status_body['order_identity']['commercial_sha256'],
            'decision': opt['decision'],
            'policy_id': opt['policy_id'],
            'policy_version': opt['policy_version'],
            'reason': 'Owner authorized personal gift via interim Appsmith principal',
            'supporting_reference': 'GIFT-805',
        }
        # Read-only token still fails closed
        st_ro, body_ro = call_wsgi(app, 'POST', '/operator/admission/805/decision', token=ro_token, body=payload)
        self.assertEqual(st_ro, '403 Forbidden')
        self.assertEqual(body_ro['error'], 'unverified_operator_identity')

        # Spoofed browser actor header still rejected
        st_spoof, body_spoof = call_wsgi(
            app, 'POST', '/operator/admission/805/decision', token=interim_token,
            actor='someoneelse@danks.store', body=payload,
        )
        self.assertEqual(st_spoof, '403 Forbidden')
        self.assertEqual(body_spoof['error'], 'spoofed_actor')

        # Clean server-side interim principal succeeds and records actual shared principal!
        st_ok, body_ok = call_wsgi(app, 'POST', '/operator/admission/805/decision', token=interim_token, body=payload)
        self.assertEqual(st_ok, '202 Accepted')
        self.assertEqual(body_ok['decision']['actor'], interim_principal)


if __name__ == '__main__':
    unittest.main()
