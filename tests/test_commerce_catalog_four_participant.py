"""End-to-end four-participant dynamic catalog runtime, readback, probe, and recovery tests.

Covers the complete dynamic_reviewed 24->25 product lifecycle across all 4 parties
(erp, worker, woo, checkout), live loopback HTTP /health readback via
commerce_catalog_probe.py, live checkout/admission acceptance on #25, disable with
open order preserving hold, re-enable, conflict rejection, probe failure revocation,
recover(rollback=True) state restoration + subsequent clean cycle, non-publish
disable_pending zeroing, and operator live policy reload without restart.
"""
from copy import deepcopy
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
from wsgiref.simple_server import WSGIRequestHandler, make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'))

import catalog_mapping as cm  # noqa: E402
import checkout_tax as ct  # noqa: E402
import commerce_catalog_participant as participant  # noqa: E402
import commerce_catalog_probe as probe  # noqa: E402
import commerce_catalog_reconcile as reconcile  # noqa: E402
from destination_jurisdiction import address_identity, policy_digest  # noqa: E402
import mp_publication as pub  # noqa: E402
from operator_admission import mount_operator_admission  # noqa: E402
from orders import OrderReview, normalize_order, woo_source  # noqa: E402
import production_order as po  # noqa: E402

DAY = '2026-12-13'
NOW = ct.timestamp(DAY + 'T12:00:00')
SITE = 'danks.store'
MERCHANT = 'SYNTHETIC-MERCHANT'
CHECKOUT_SECRET = 'synthetic-checkout-signing-key-32bytes-min'
CHECKOUT_TOKEN = 'chk_' + 'A' * 44
OPERATOR_TOKEN = 'op_' + 'B' * 45


class QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        pass


def _review_id(item_code, day=DAY):
    return hashlib.sha256(f'{item_code}\0{day}'.encode()).hexdigest()


def _base_policy_24():
    address = dict(
        country='US', state='TX', postcode='78701', city='Austin',
        address_1='123 Test Way', address_2='',
    )
    _, addr_ref = address_identity(address)
    dates = dict(valid_from='2026-12-01', valid_through='2026-12-31')
    rule = dict(
        **dates,
        evidence_id='tx-no-collection-2026',
        rounding='line',
        shipping_methods=['free_shipping:1', 'flat_rate:17'],
        freight_review_reference='REV-TX-FREIGHT',
        source_references=['TX-NEXUS-2026'],
        retail_delivery_fee=dict(disposition='not_due', review_reference='REV-TX-RDF'),
        rates={},
        classes=dict(
            grocery_food={'rate_ids': [], 'zero_reason': 'no_collection_obligation'},
            shipping={'rate_ids': [], 'zero_reason': 'no_collection_obligation'},
        ),
    )
    item_classes = {'SHIPPING-USPS': 'shipping'}
    item_classifications = {}
    item_reviews = {}
    for ec in range(62, 86):
        code = f'ERP-{ec}'
        item_classes[code] = 'grocery_food'
        item_classifications[code] = 623
        item_reviews[code] = _review_id(code)
    policy = dict(
        **dates,
        version=2,
        prepayment_required=True,
        enabled=True,
        site_key=SITE,
        policy_id='rel-b-dynamic-v2',
        merchant_id=MERCHANT,
        address_basis='shipping',
        shipping_item='SHIPPING-USPS',
        item_classes=item_classes,
        destinations={addr_ref: rule},
        approved_coupons=['ownergift'],
        coupon_funding={'ownergift': 'seller'},
        co_gis=dict(
            authorities={'state:CO': 'Colorado'},
            item_classifications=item_classifications,
            item_reviews=item_reviews,
        ),
    )
    return policy, address


class FourParticipantHarness:
    """Connects reconcile.cycle() to 4 real Participant adapters and a real loopback checkout verifier."""

    def __init__(self, tmpdir):
        self.root = Path(tmpdir)
        self.base_policy, self.address = _base_policy_24()
        self.rows = []
        self.links = {}
        self.woo = {}
        self.open_orders = {}
        self.disable_pending_ids = set()
        self.commits = []
        self.revocations = []
        self.records = []
        self.probe_fail_party = None

        for ec in range(62, 86):
            self._add_catalog_item(ec, lifecycle_state='active', woo_status='publish', tax_status='taxable')

        # Create 4 private runtime files and 4 private state directories.
        self.runtimes = {}
        self.states = {}
        self.adapters = {}
        self.initial_active = {
            str(1000 + ec): {'sku': f'SKU-{ec}', 'erp_item_code': f'ERP-{ec}', 'ecommerce_id': ec}
            for ec in range(62, 86)
        }
        seed_digest = policy_digest(self.base_policy)
        for party in participant.PARTIES:
            state_dir = self.root / f'state-{party}'
            state_dir.mkdir(mode=0o700)
            rt_path = self.root / f'runtime-{party}.json'
            key = 'commerce_channel_tax_policy' if party == 'erp' else 'channel_tax_policy'
            data = {
                key: deepcopy(self.base_policy),
                'site_key': SITE,
                'policy_sha256': seed_digest,
                'catalog_mode': 'dynamic_reviewed',
                'min_active_mappings': 1,
                'catalog_active': deepcopy(self.initial_active),
            }
            if party == 'checkout':
                data['mappings'] = deepcopy(self.initial_active)
            participant.publish(rt_path, data)
            rt_path.chmod(0o600)
            self.runtimes[party] = rt_path
            self.states[party] = state_dir
            self.adapters[party] = participant.Participant(dict(
                party=party,
                runtime=rt_path,
                state=state_dir,
                probe=['/probe/' + party],
                source=dict(site_key=SITE),
            ))

        # Start a REAL loopback HTTP checkout_tax server reading checkout's atomic runtime file per request.
        self.checkout_base = self.root / 'checkout-base.json'
        participant.publish(self.checkout_base, dict(
            channel_tax_policy=deepcopy(self.base_policy),
            mappings=deepcopy(self.initial_active),
        ))
        self.checkout_base.chmod(0o600)

        def checkout_wsgi(environ, respond):
            env_map = {'COMMERCE_CHECKOUT_CATALOG_RUNTIME': str(self.runtimes['checkout'])}
            current = ct.checkout_runtime(self.checkout_base, env_map)
            svc = ct.application(current, CHECKOUT_TOKEN, CHECKOUT_SECRET, clock=lambda: NOW)
            return svc(environ, respond)

        self.server = make_server('127.0.0.1', 0, checkout_wsgi, handler_class=QuietHandler)
        self.checkout_port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _add_catalog_item(self, ec, *, lifecycle_state, woo_status, tax_status, revision=1):
        woo_id = 1000 + ec
        code = f'ERP-{ec}'
        sku = f'SKU-{ec}'
        row = dict(
            ecommerce_id=ec,
            revision=revision,
            lifecycle_state=lifecycle_state,
            source_key=f'src:{ec}',
            provider='woocommerce',
            site_key=SITE,
            erp_item_code=code,
            product_id=woo_id,
            variation_id=None,
            sku=sku,
        )
        self.rows = [r for r in self.rows if r['ecommerce_id'] != ec] + [row]
        self.links[str(ec)] = dict(
            row,
            item=code,
            review=dict(
                name=_review_id(code),
                item=code,
                commercial_class='grocery_food',
                gis_classification=623,
                effective_from=DAY,
            ),
            geographic={'status': 'review_required'},
        )
        self.woo[str(woo_id)] = dict(
            id=woo_id,
            sku=sku,
            type='simple',
            parent_id=0,
            tax_status=tax_status,
            tax_class='',
            status=woo_status,
        )

    def snapshot(self):
        return deepcopy((self.rows, self.links, self.woo))

    def fake_mp_cohort(self):
        active = []
        disable_pending = []
        order_mappings = []
        disabled_ids = []
        for row in self.rows:
            ec = row['ecommerce_id']
            entry = {
                'ecommerce_id': ec,
                'woo_id': int(row['product_id']),
                'product_id': int(row['product_id']),
                'sku': row['sku'],
                'erp_item_code': row['erp_item_code'],
                'source_key': row['source_key'],
                'revision': row['revision'],
            }
            open_cnt = self.open_orders.get(ec, 0)
            if row['lifecycle_state'] == 'active':
                active.append(entry)
                order_mappings.append(dict(entry, enabled=True, lifecycle_state='active', open_order_count=open_cnt))
            elif row['lifecycle_state'] == 'disabled':
                disabled_ids.append(ec)
                if ec in self.disable_pending_ids:
                    disable_pending.append(entry)
                if ec in self.disable_pending_ids or open_cnt > 0:
                    order_mappings.append(dict(entry, enabled=False, lifecycle_state='disabled', open_order_count=open_cnt))
        return {
            'provider': 'woocommerce',
            'site_key': SITE,
            'cohort_revision': 'rev-' + str(sum(r['revision'] for r in self.rows)),
            'active_mappings': active,
            'paused_mappings': [],
            'disable_pending_mappings': disable_pending,
            'order_mappings': order_mappings,
            'disabled_ecommerce_ids': disabled_ids,
        }

    def fake_mp_connection(self, retained_by_order=None):
        retained_by_order = retained_by_order or {}
        harness = self

        class _DB:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, sql, params=None):
                if 'mp_catalog_worker' in sql:
                    req = json.loads(params[0])
                    if req['action'] == 'active_cohort':
                        return SimpleNamespace(fetchone=lambda: (json.dumps(harness.fake_mp_cohort()),))
                    if req['action'] == 'record_sync_readback':
                        for item in req['results']:
                            if item['woo_stock'] == 0:
                                harness.disable_pending_ids.discard(item['ecommerce_id'])
                        return SimpleNamespace(fetchone=lambda: (json.dumps({'ok': True}),))
                return SimpleNamespace(fetchone=lambda: (1,))

            def commit(self):
                return None

        class _MP:
            production = True

            def connect(self):
                return _DB()

            def admitted_snapshot(self, db, key):
                return retained_by_order.get(key[2])

        return _MP()

    def run_probe_for(self, cmd, **kwargs):
        party = cmd[0].split('/')[-1]
        if self.probe_fail_party == party:
            raise subprocess.CalledProcessError(1, cmd)
        if party == 'checkout':
            # Real HTTP loopback probe against live checkout_tax WSGI server!
            obs = probe.probe_checkout(
                host='127.0.0.1',
                port=self.checkout_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            return SimpleNamespace(returncode=0, stdout=json.dumps(obs))
        # Read actual runtime state written by the participant for erp / worker / woo.
        live = participant.private_json(self.runtimes[party])
        if party == 'erp':
            policy = live['commerce_channel_tax_policy']
            obs = dict(
                catalog_job=live['catalog_job'],
                catalog_active=live['catalog_active'],
                policy_sha256=policy_digest(policy),
            )
        elif party == 'woo':
            obs = dict(
                catalog_job=live['catalog_job'],
                catalog_active=live['catalog_active'],
                policy_sha256=live['policy_sha256'],
            )
        else:
            # worker: validate via real pilot_config against MP cohort + runtime policy!
            po.pilot_config(live, mp=self.fake_mp_connection())
            obs = dict(
                catalog_job=live['catalog_job'],
                catalog_active=live['catalog_active'],
                policy_sha256=policy_digest(live['channel_tax_policy']),
            )
        return SimpleNamespace(returncode=0, stdout=json.dumps(obs))

    def mp(self, payload):
        action = payload['action']
        if action == 'commit':
            self.commits.append(deepcopy(payload))
            return dict(committed=payload['digest'])
        if action == 'revoke':
            self.revocations.append(deepcopy(payload))
            return dict(revoked=payload['digest'])
        if action == 'record':
            self.records.append(deepcopy(payload))
            return dict(recorded=payload['ecommerce_id'])
        raise AssertionError(f'Unexpected MP action: {action}')

    def project(self, job, change):
        res = self.peer('woo', 'project', dict(job=job, change=change))
        reconcile.require(res == dict(verified=job))

    def peer(self, party, action, payload):
        adapter = self.adapters[party]

        def fake_read_woo(source, parent, item, *, body=None):
            if body is not None:
                self.woo[str(item)].update(body)
            return deepcopy(self.woo[str(item)])

        with patch.object(participant, 'collect', side_effect=lambda *_: self.snapshot()), \
                patch.object(participant, 'read_woo', side_effect=fake_read_woo), \
                patch.object(participant.subprocess, 'run', side_effect=self.run_probe_for), \
                patch.object(participant, 'datetime') as clock:
            clock.now.return_value.date.return_value.isoformat.return_value = DAY
            return adapter.execute(action, payload)


class FourParticipantIntegrationTests(unittest.TestCase):
    def _make_order(self, *, order_id, woo_id, sku, status='pending', total='10.00',
                    discount='0.00', coupon_code=None, date_paid_gmt=None, meta_data=None):
        is_zero = total == '0.00'
        return {
            'id': order_id,
            'checkout_nonce': 'b' * 32,
            'status': status,
            'customer_id': 42,
            'currency': 'USD',
            'date_created_gmt': DAY + 'T11:59:58',
            'date_modified_gmt': DAY + 'T11:59:59',
            'date_paid_gmt': date_paid_gmt,
            'shipping': dict(
                country='US', state='TX', postcode='78701', city='Austin',
                address_1='123 Test Way', address_2='',
            ),
            'billing': {'email': 'buyer@example.com', 'first_name': 'Ada', 'last_name': 'Lovelace'},
            'prices_include_tax': False,
            'meta_data': list(meta_data or []),
            'refunds': [],
            'fee_lines': [],
            'total': total,
            'cart_tax': '0.00',
            'shipping_tax': '0.00',
            'total_tax': '0.00',
            'shipping_total': '0.00',
            'discount_total': discount,
            'discount_tax': '0.00',
            'payment_method': '' if is_zero else 'clover_payments',
            'transaction_id': '' if is_zero else f'chg-{order_id}',
            'coupon_lines': (
                [{'code': coupon_code, 'discount': discount, 'discount_tax': '0.00'}]
                if coupon_code else []
            ),
            'line_items': [{
                'id': 1,
                'product_id': woo_id,
                'variation_id': 0,
                'sku': sku,
                'quantity': 1,
                'subtotal': '10.00',
                'total': total,
                'total_tax': '0.00',
                'taxes': [],
            }],
            'shipping_lines': [{
                'id': 2,
                'method_id': 'free_shipping',
                'instance_id': 1,
                'total': '0.00',
                'total_tax': '0.00',
                'taxes': [],
            }],
            'tax_lines': [],
        }

    def test_full_24_to_25_four_participant_lifecycle_rollback_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            harness = FourParticipantHarness(tmpdir)
            self.addCleanup(harness.close)
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            reconcile.initialize(db, harness.base_policy)

            # 1. Baseline 24-product reconciliation across all 4 parties with real HTTP checkout probe.
            self.assertEqual(reconcile.cycle(harness, db, NOW), 'ready')
            job_24 = db.execute("SELECT job FROM jobs WHERE state='ready'").fetchone()[0]
            obs_24 = probe.probe_checkout(
                host='127.0.0.1',
                port=harness.checkout_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            self.assertEqual(obs_24['catalog_job'], job_24)
            self.assertEqual(len(obs_24['catalog_active']), 24)
            self.assertNotIn('1086', obs_24['catalog_active'])

            # 2. Introduce 25th product (#86) as draft with tax_status='none'.
            #    Reconcile stages policy, projects draft Woo tax ('none' -> 'taxable'),
            #    activates & verifies across all 4 parties while keeping #86 OUT of active allowlist.
            harness._add_catalog_item(86, lifecycle_state='draft', woo_status='draft', tax_status='none', revision=1)
            self.assertEqual(reconcile.cycle(harness, db, NOW + 10), 'ready')
            self.assertEqual(harness.woo['1086']['tax_status'], 'taxable')
            obs_draft = probe.probe_checkout(
                host='127.0.0.1',
                port=harness.checkout_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            self.assertEqual(len(obs_draft['catalog_active']), 24)
            self.assertNotIn('1086', obs_draft['catalog_active'])

            # 3. Activate 25th product (#86) -> all 4 parties publish 25-product active allowlist!
            harness._add_catalog_item(86, lifecycle_state='active', woo_status='publish', tax_status='taxable', revision=2)
            self.assertEqual(reconcile.cycle(harness, db, NOW + 20), 'ready')
            obs_25 = probe.probe_checkout(
                host='127.0.0.1',
                port=harness.checkout_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            self.assertEqual(len(obs_25['catalog_active']), 25)
            self.assertIn('1086', obs_25['catalog_active'])
            digest_25 = obs_25['policy_sha256']
            job_25 = obs_25['catalog_job']

            # Live checkout verifier accepts #25 without restarting the server!
            order_25 = self._make_order(order_id=9025, woo_id=1086, sku='SKU-86')
            conn = http.client.HTTPConnection('127.0.0.1', harness.checkout_port, timeout=5)
            try:
                body_bytes = json.dumps(order_25).encode()
                conn.request(
                    'POST', '/verify', body=body_bytes,
                    headers={
                        'Authorization': 'Bearer ' + CHECKOUT_TOKEN,
                        'Content-Type': 'application/json',
                        'Content-Length': str(len(body_bytes)),
                    },
                )
                resp = conn.getresponse()
                proof_envelope = json.loads(resp.read())
                self.assertEqual(resp.status, 200)
                self.assertEqual(proof_envelope['proof']['policy_sha256'], digest_25)
            finally:
                conn.close()

            # Worker admission accepts #25 against live MP cohort and published runtime policy!
            worker_live = participant.private_json(harness.runtimes['worker'])
            pconf_25 = po.pilot_config(worker_live, mp=harness.fake_mp_connection())
            paid_25 = self._make_order(
                order_id=9025, woo_id=1086, sku='SKU-86', status='processing',
                date_paid_gmt=DAY + 'T12:00:01',
                meta_data=[{'key': ct.META, 'value': json.dumps(proof_envelope)}],
            )
            _, ident_25 = woo_source(json.dumps(paid_25).encode(), SITE, 'webhook-9025')
            ev_25 = normalize_order(paid_25, ident_25, **pconf_25)
            self.assertEqual(ev_25['lines'][0]['erp_item_code'], 'ERP-86')

            # 4. Disable #25 while open order 9025 holds a reservation ->
            #    stock publication sends disable_pending=True (qty 0),
            #    existing open order retains its hold/mappings via admitted_snapshot,
            #    new order on #25 fails closed with item_disabled!
            harness.open_orders[86] = 1
            harness.disable_pending_ids.add(86)
            harness._add_catalog_item(86, lifecycle_state='disabled', woo_status='draft', tax_status='taxable', revision=3)
            sent_stock = {}

            def fake_woo_stock(origin, auth, method, path, payload=None):
                sent_stock['payload'] = payload
                return {
                    'status': 'published',
                    'count': len(payload['products']),
                    'revision': payload['revision'],
                    'products': [
                        {
                            'woo_id': p['woo_id'],
                            'sku': p['sku'],
                            'quantity': 0 if p.get('disable_pending') else p['available'],
                            'woo_status': 'draft' if p.get('disable_pending') else 'publish',
                        }
                        for p in payload['products']
                    ],
                }

            mp_conn = harness.fake_mp_connection()
            active_snap = {
                'revision': 501,
                'products': [
                    {'woo_id': 1000 + ec, 'parent_woo_id': 0, 'sku': f'SKU-{ec}',
                     'source_key': f'src:{ec}', 'available': 5, 'represented': {}}
                    for ec in range(62, 86)
                ],
            }
            with patch.dict(os.environ, {'WOO_MP_AUTHORIZATION': 'Bearer test'}), \
                    patch.object(pub, 'deliver_dispatches', return_value=[]), \
                    patch.object(pub, 'inventory_snapshot', return_value=active_snap):
                pub_res = pub.publish(
                    mp_conn, object(),
                    {'catalog_mode': 'dynamic_reviewed', 'site_key': SITE, 'woo_origin': 'https://dankmushrooms.net'},
                    request=fake_woo_stock,
                )
            self.assertEqual(pub_res['inventory']['status'], 'published')
            dis_sent = next(p for p in sent_stock['payload']['products'] if p['woo_id'] == 1086)
            self.assertEqual(dis_sent['available'], 0)
            self.assertIs(dis_sent['disable_pending'], True)
            self.assertNotIn(86, harness.disable_pending_ids)

            # Reconcile disabled #25 -> active allowlist shrinks cleanly back to 24.
            self.assertEqual(reconcile.cycle(harness, db, NOW + 30), 'ready')
            worker_disabled = participant.private_json(harness.runtimes['worker'])
            self.assertEqual(len(worker_disabled['catalog_active']), 24)
            # New order on disabled #25 (with open order still present) -> fails closed as item_disabled!
            pconf_dis = po.pilot_config(worker_disabled, mp=harness.fake_mp_connection())
            new_order_25 = self._make_order(order_id=9026, woo_id=1086, sku='SKU-86', status='processing')
            _, ident_26 = woo_source(json.dumps(new_order_25).encode(), SITE, 'webhook-9026')
            with self.assertRaises(OrderReview) as ctx_dis:
                normalize_order(new_order_25, ident_26, **pconf_dis)
            self.assertEqual(ctx_dis.exception.code, 'item_disabled')

            # Existing open order 9025 preserves its hold via retained snapshot!
            retained_9025 = {
                'lines': [{'line_id': '1', 'ecommerce_id': 86, 'erp_item_code': 'ERP-86', 'quantity': 1}],
                'line_sources': {'1': {'product_id': 1086, 'variation_id': 0, 'sku': 'SKU-86'}},
            }
            pconf_retained = po.pilot_config(
                worker_disabled,
                mp=harness.fake_mp_connection(retained_by_order={'9025': retained_9025}),
                order_id='9025',
            )
            ev_9025_retained = normalize_order(paid_25, ident_25, **pconf_retained)
            self.assertEqual(ev_9025_retained['lines'][0]['erp_item_code'], 'ERP-86')

            # 5. Re-enable #25 -> active allowlist returns to 25 across all 4 parties!
            harness.open_orders[86] = 0
            harness._add_catalog_item(86, lifecycle_state='active', woo_status='publish', tax_status='taxable', revision=4)
            self.assertEqual(reconcile.cycle(harness, db, NOW + 40), 'ready')
            obs_reenabled = probe.probe_checkout(
                host='127.0.0.1',
                port=harness.checkout_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            self.assertEqual(len(obs_reenabled['catalog_active']), 25)
            self.assertIn('1086', obs_reenabled['catalog_active'])
            job_reenabled = obs_reenabled['catalog_job']
            digest_reenabled = obs_reenabled['policy_sha256']

            # 6. Probe failure on a previously ready job revokes prior MP readiness (083) -> policy_pending!
            harness.probe_fail_party = 'checkout'
            self.assertEqual(reconcile.cycle(harness, db, NOW + 50), 'policy_pending')
            self.assertEqual(len(harness.revocations), 1)
            self.assertEqual(harness.revocations[-1]['reason'], 'observation_failed')
            self.assertEqual(harness.revocations[-1]['digest'], digest_reenabled)
            harness.probe_fail_party = None
            # Next cycle after backoff window once probe recovers re-commits cleanly!
            self.assertEqual(reconcile.cycle(harness, db, NOW + 120), 'ready')

            # 7. Conflict rejection: staging a competing job while another job is pending is rejected.
            competing_job = 'f' * 64
            (harness.states['worker'] / 'pending.json').write_text(json.dumps({'job': competing_job}))
            (harness.states['worker'] / 'pending.json').chmod(0o600)
            with self.assertRaises(reconcile.Blocked):
                harness.peer('worker', 'stage', {'job': 'e' * 64, 'previous': digest_reenabled})
            (harness.states['worker'] / 'pending.json').unlink()

            # 8. Roll out 26th product (#87), then run recover(rollback=True) ->
            #    verifies ALL 4 parties restore exact prior 25-product catalog_active & checkout mappings,
            #    SQLite channel.current reconciles back, AND a subsequent clean cycle succeeds without wedging!
            harness._add_catalog_item(87, lifecycle_state='active', woo_status='publish', tax_status='taxable', revision=1)
            self.assertEqual(reconcile.cycle(harness, db, NOW + 130), 'ready')
            obs_26 = probe.probe_checkout(
                host='127.0.0.1',
                port=harness.checkout_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            self.assertEqual(len(obs_26['catalog_active']), 26)
            job_26 = obs_26['catalog_job']
            self.assertNotEqual(obs_26['policy_sha256'], digest_reenabled)

            rb = reconcile.recover(harness, db, job_26, NOW + 140, rollback=True)
            self.assertEqual(rb['current_digest'], digest_reenabled)
            self.assertEqual(db.execute('SELECT current FROM channel WHERE id=1').fetchone()[0], digest_reenabled)
            self.assertEqual(harness.revocations[-1]['reason'], 'interrupted_rollout')

            # Verify every single party restored prior 25-product catalog_active, catalog_job, policy, and checkout mappings!
            for party in participant.PARTIES:
                live = participant.private_json(harness.runtimes[party])
                key = 'commerce_channel_tax_policy' if party == 'erp' else 'channel_tax_policy'
                self.assertEqual(policy_digest(live[key]), digest_reenabled, party)
                self.assertEqual(live['catalog_job'], job_reenabled, party)
                self.assertEqual(len(live['catalog_active']), 25, party)
                self.assertNotIn('1087', live['catalog_active'], party)
                if party == 'checkout':
                    self.assertEqual(len(live['mappings']), 25)
                    self.assertNotIn('1087', live['mappings'])
                if party == 'woo':
                    self.assertEqual(live['policy_sha256'], digest_reenabled)

            # Live checkout HTTP /health probe IMMEDIATELY reflects rolled-back 25-product cohort without restart!
            obs_after_rb = probe.probe_checkout(
                host='127.0.0.1',
                port=harness.checkout_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            self.assertEqual(obs_after_rb['catalog_job'], job_reenabled)
            self.assertEqual(obs_after_rb['policy_sha256'], digest_reenabled)
            self.assertEqual(len(obs_after_rb['catalog_active']), 25)

            # Subsequent clean cycle after rollback succeeds cleanly without wedging on previous != current_digest!
            harness._add_catalog_item(87, lifecycle_state='active', woo_status='publish', tax_status='taxable', revision=2)
            self.assertEqual(reconcile.cycle(harness, db, NOW + 150), 'ready')
            obs_recovered_next = probe.probe_checkout(
                host='127.0.0.1',
                port=harness.checkout_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            self.assertEqual(len(obs_recovered_next['catalog_active']), 26)
            self.assertIn('1087', obs_recovered_next['catalog_active'])

    def test_commerce_catalog_probe_real_http_worker_and_erp(self):
        policy, _ = _base_policy_24()
        active_map = {'1062': {'sku': 'SKU-62', 'erp_item_code': 'ERP-62', 'ecommerce_id': 62}}
        job = 'c' * 64
        digest = policy_digest(policy)
        cfg = dict(channel_tax_policy=policy, mappings=active_map, catalog_job=job)
        app = ct.application(cfg, CHECKOUT_TOKEN, CHECKOUT_SECRET, clock=lambda: NOW)
        server = make_server('127.0.0.1', 0, app, handler_class=QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            # 1. Checkout probe via env var succeeds.
            obs = probe.probe_checkout(
                host='127.0.0.1', port=server.server_port,
                env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
            )
            self.assertEqual(obs, {'catalog_job': job, 'catalog_active': active_map, 'policy_sha256': digest})

            # 2. Checkout probe via 0600 --token-file (raw and env formats) succeeds via CLI.
            tok_raw = root / 'token.txt'
            tok_raw.write_text(CHECKOUT_TOKEN + '\n')
            tok_raw.chmod(0o600)
            stdout = io.StringIO()
            with patch('sys.stdout', stdout):
                rc = probe.main(['checkout', '--host', '127.0.0.1', '--port', str(server.server_port),
                                 '--token-file', str(tok_raw)])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(stdout.getvalue()), obs)

            tok_env = root / 'checkout.env'
            tok_env.write_text(f'COMMERCE_CHECKOUT_TAX_TOKEN={CHECKOUT_TOKEN}\n')
            tok_env.chmod(0o600)
            self.assertEqual(
                probe.probe_checkout(host='127.0.0.1', port=server.server_port, token_file=tok_env),
                obs,
            )

            # 3. Rejects non-0600 token file, missing token, invalid token, and non-local host.
            tok_bad_mode = root / 'world.txt'
            tok_bad_mode.write_text(CHECKOUT_TOKEN + '\n')
            tok_bad_mode.chmod(0o644)
            with self.assertRaisesRegex(ValueError, '0600'):
                probe.probe_checkout(host='127.0.0.1', port=server.server_port, token_file=tok_bad_mode)

            with self.assertRaisesRegex(ValueError, 'Bearer token'):
                probe.probe_checkout(host='127.0.0.1', port=server.server_port, env={})

            with self.assertRaisesRegex(RuntimeError, 'HTTP 404'):
                probe.probe_checkout(
                    host='127.0.0.1', port=server.server_port,
                    env={'COMMERCE_CHECKOUT_TAX_TOKEN': 'wrong_' + 'Z' * 44},
                )

            with self.assertRaisesRegex(ValueError, 'loopback or RFC 1918'):
                probe.probe_checkout(
                    host='8.8.8.8', port=server.server_port,
                    env={'COMMERCE_CHECKOUT_TAX_TOKEN': CHECKOUT_TOKEN},
                )

            # 4. Worker probe requires live DSNs + pilot opt-in and validates JSON strictly.
            worker_cfg = root / 'worker.json'
            worker_cfg.write_text(json.dumps(cfg))
            worker_cfg.chmod(0o600)
            with self.assertRaisesRegex(ValueError, 'COMMERCE_PRODUCTION_ORDER_PILOT'):
                probe.probe_worker(config_path=worker_cfg, env={})

            fake_run = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(obs)))
            worker_env = {
                'COMMERCE_PRODUCTION_ORDER_PILOT': '1',
                'COMMERCE_LIVE_INBOX_DSN': 'dbname=commerce_inbox',
                'COMMERCE_LIVE_MP_DSN': 'dbname=mushroomprocess_bridge',
            }
            w_obs = probe.probe_worker(config_path=worker_cfg, env=worker_env, run=fake_run)
            self.assertEqual(w_obs, obs)
            called_argv = fake_run.call_args.args[0]
            self.assertEqual(called_argv[-3:], ['catalog-observed', '--config', str(worker_cfg)])

            # Worker probe rejects fabricated/incomplete output.
            bad_run = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps({'catalog_job': 'bad'})))
            with self.assertRaisesRegex(ValueError, 'catalog_job'):
                probe.probe_worker(config_path=worker_cfg, env=worker_env, run=bad_run)

            # 5. ERP probe invokes docker exec bench --site <site> execute ... and parses strictly.
            erp_run = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(obs)))
            e_obs = probe.probe_erp(site='erp.danks.store', container='frappe-backend', run=erp_run)
            self.assertEqual(e_obs, obs)
            self.assertEqual(
                erp_run.call_args.args[0],
                ['docker', 'exec', 'frappe-backend', 'bench', '--site', 'erp.danks.store',
                 'execute', 'rootedops_commerce.item_tax_review.catalog_observed'],
            )
            with self.assertRaisesRegex(ValueError, 'ERP site'):
                probe.probe_erp(site='bad site; rm -rf /', run=erp_run)
            bad_erp = Mock(return_value=SimpleNamespace(returncode=0, stdout='not-json'))
            with self.assertRaises(json.JSONDecodeError):
                probe.probe_erp(site='erp.danks.store', run=bad_erp)

    def test_operator_service_live_policy_reload_without_restart(self):
        policy_24, _ = _base_policy_24()
        base_config = {
            'enabled': True,
            'mode': 'review',
            'site_key': SITE,
            'catalog_mode': 'dynamic_reviewed',
            'channel_tax_policy': policy_24,
            'guided_decisions': {
                'authorities': {
                    'roles': {'owner': ['owner@danks.store']},
                },
                'owner_distribution': {
                    'enabled': True,
                    'version': 1,
                    'policy_id': 'owner-gift-2026',
                    'review_reference': 'REV-OWNER-2026',
                    'valid_from': '2026-12-01',
                    'valid_through': '2026-12-31',
                    'max_discount': '250.00',
                    'coupon_codes': ['ownergift'],
                    'shipping_methods': ['free_shipping:1'],
                    'required_roles': ['owner'],
                },
            },
        }
        order_25_gift = {
            'id': 9125,
            'status': 'processing',
            'currency': 'USD',
            'date_created_gmt': DAY + 'T11:59:58',
            'prices_include_tax': False,
            'payment_method': '',
            'transaction_id': '',
            'total': '0.00',
            'shipping_total': '0.00',
            'shipping_tax': '0.00',
            'cart_tax': '0.00',
            'total_tax': '0.00',
            'discount_total': '10.00',
            'discount_tax': '0.00',
            'refunds': [],
            'fee_lines': [],
            'shipping': dict(
                country='US', state='TX', postcode='78701', city='Austin',
                address_1='123 Test Way', address_2='',
            ),
            'coupon_lines': [{'code': 'ownergift', 'discount': '10.00', 'discount_tax': '0.00'}],
            'line_items': [{
                'id': 1, 'product_id': 1086, 'variation_id': 0, 'sku': 'SKU-86',
                'quantity': 1, 'subtotal': '10.00', 'total': '0.00', 'total_tax': '0.00',
            }],
            'shipping_lines': [{
                'id': 2, 'method_id': 'free_shipping', 'instance_id': 1,
                'total': '0.00', 'total_tax': '0.00',
            }],
            'tax_lines': [],
            'meta_data': [],
        }
        receipt_row = {
            'event_id': 'd' * 64,
            'revision': 1,
            'state': 'dead',
            'last_error': 'owner_distribution_decision_required',
            'mushroomprocess': None,
            'erp': None,
        }
        payload_ctx = {
            'lines': [{'line_id': '1', 'erp_item_code': 'ERP-86', 'quantity': 1}],
        }
        fake_inbox = MagicMock()
        fake_inbox.order_status.return_value = [receipt_row]
        fake_inbox.latest_order_context.return_value = (order_25_gift, {'revision': 1, 'event_id': 'd' * 64}, payload_ctx)
        fake_inbox.order_decisions.return_value = []

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_path = root / 'commerce-order.json'
            rt_path = root / 'worker-runtime.json'
            participant.publish(cfg_path, base_config)
            cfg_path.chmod(0o600)
            participant.publish(rt_path, {
                'channel_tax_policy': policy_24,
                'catalog_active': {'1062': {'sku': 'SKU-62', 'erp_item_code': 'ERP-62', 'ecommerce_id': 62}},
            })
            rt_path.chmod(0o600)

            loader = po.operator_config_loader(
                base_config, cfg_path,
                {'COMMERCE_OPERATOR_CATALOG_RUNTIME': str(rt_path)},
            )
            app = mount_operator_admission(
                lambda e, sr: (sr('404 Not Found', []), [b''])[1],
                fake_inbox,
                object(),
                SITE,
                OPERATOR_TOKEN,
                po.admission_status,
                lambda _mp, _key: {'mp_status': 'missing'},
                config=loader,
            )

            def get_admission():
                status_box = {}

                def start_response(status, _headers):
                    status_box['status'] = status

                env = {
                    'REQUEST_METHOD': 'GET',
                    'PATH_INFO': '/operator/admission/9125',
                    'QUERY_STRING': '',
                    'HTTP_AUTHORIZATION': 'Bearer ' + OPERATOR_TOKEN,
                    'HTTP_X_OPERATOR_ACTOR': 'owner@danks.store',
                }
                body = b''.join(app(env, start_response))
                return status_box['status'][:3], json.loads(body)

            # Before 25th item is added to policy: ERP-86 is missing from channel_tax_policy.item_classes,
            # so guided_decisions refuses owner-gift eligibility -> administrator_review_required.
            code1, rep1 = get_admission()
            self.assertEqual(code1, '200')
            self.assertEqual(rep1['operational_state'], 'administrator_review_required')

            # Unchanged file reuses cached config without re-reading disk.
            with patch('private_config.read_private_json', side_effect=AssertionError('should not reload unchanged file')):
                code_cached, rep_cached = get_admission()
                self.assertEqual(code_cached, '200')
                self.assertEqual(rep_cached['operational_state'], 'administrator_review_required')

            # Atomically publish 25th item tax class into runtime JSON WITHOUT restarting operator!
            policy_25 = deepcopy(policy_24)
            policy_25['item_classes']['ERP-86'] = 'grocery_food'
            policy_25['co_gis']['item_classifications']['ERP-86'] = 623
            policy_25['co_gis']['item_reviews']['ERP-86'] = _review_id('ERP-86')
            participant.publish(rt_path, {
                'channel_tax_policy': policy_25,
                'catalog_active': {
                    '1062': {'sku': 'SKU-62', 'erp_item_code': 'ERP-62', 'ecommerce_id': 62},
                    '1086': {'sku': 'SKU-86', 'erp_item_code': 'ERP-86', 'ecommerce_id': 86},
                },
            })
            rt_path.chmod(0o600)

            # Next request immediately observes ERP-86 tax class and enables guided owner-gift decision!
            code2, rep2 = get_admission()
            self.assertEqual(code2, '200')
            self.assertEqual(rep2['operational_state'], 'decision_required')
            self.assertEqual(rep2['blocker']['code'], 'owner_gift_confirmation_required')

            # Also verify reloading when --config itself changes (no COMMERCE_OPERATOR_CATALOG_RUNTIME).
            direct_loader = po.operator_config_loader(base_config, cfg_path, {})
            self.assertNotIn('ERP-86', direct_loader()['channel_tax_policy']['item_classes'])
            updated_direct = dict(base_config, channel_tax_policy=policy_25)
            participant.publish(cfg_path, updated_direct)
            cfg_path.chmod(0o600)
            self.assertEqual(direct_loader()['channel_tax_policy']['item_classes']['ERP-86'], 'grocery_food')

    def test_non_publish_disable_pending_zeroing_contract(self):
        php_path = ROOT / 'wordpress' / 'dank-mu-plugins' / 'rootedops-fulfillment.php'
        php_src = php_path.read_text()
        self.assertIn("$allow_non_publish_zero", php_src)
        self.assertIn("$row['disable_pending']", php_src)
        self.assertIn("$row['allow_non_publish_zero']", php_src)
        self.assertIn("$row['available'] === 0", php_src)

        php_bin = shutil.which('php')
        if not php_bin:
            return
        # When PHP CLI is available (e.g. Linux CI), execute rootedops_mp_stock() directly!
        harness = r'''<?php
define('ABSPATH', '/tmp/');
define('ROOTEDOPS_MP_WOO_ENABLED', true);
define('ROOTEDOPS_MP_WOO_CUTOFF', 1700000000);
function add_action() {}
function add_filter() {}
function get_current_blog_id() { return 1; }
class StubWpdb {
    public function prepare($q, ...$a) { return $q; }
    public function get_var($q) { return 1; }
}
$wpdb = new StubWpdb();
$GLOBALS['options'] = array('rootedops_mp_inventory_revision' => 0);
function get_option($k, $d = 0) { return $GLOBALS['options'][$k] ?? $d; }
function update_option($k, $v, $a = false) { $GLOBALS['options'][$k] = $v; return true; }
function is_wp_error($x) { return false; }
class WP_REST_Request {
    private $data;
    public function __construct($data) { $this->data = $data; }
    public function get_json_params() { return $this->data; }
}
class StubProduct {
    public $id, $sku, $status, $stock, $source_key;
    public function __construct($id, $sku, $status, $stock, $source_key) {
        $this->id = $id; $this->sku = $sku; $this->status = $status;
        $this->stock = $stock; $this->source_key = $source_key;
    }
    public function get_id() { return $this->id; }
    public function get_parent_id() { return 0; }
    public function get_status() { return $this->status; }
    public function get_sku() { return $this->sku; }
    public function get_manage_stock() { return true; }
    public function get_stock_managed_by_id() { return $this->id; }
    public function get_backorders() { return 'no'; }
    public function get_meta($k, $s = true) { return $k === '_rootedops_source_key' ? $this->source_key : ''; }
    public function get_stock_quantity() { return $this->stock; }
}
$GLOBALS['products'] = array(
    1086 => new StubProduct(1086, 'SKU-86', 'draft', 5, 'src:86'),
);
function wc_get_product($id) { return $GLOBALS['products'][$id] ?? null; }
function wc_get_orders($args) { return (object) array('orders' => array(), 'max_num_pages' => 1); }
function wc_update_product_stock($p, $q, $op) { $p->stock = $q; return $q; }
require '__PHP_FILE__';

// 1. Draft product with qty > 0 MUST be rejected even with disable_pending=true.
$rejected_nonzero = false;
try {
    rootedops_mp_stock(new WP_REST_Request(array(
        'revision' => 1,
        'products' => array(array(
            'woo_id' => 1086, 'parent_woo_id' => 0, 'sku' => 'SKU-86',
            'source_key' => 'src:86', 'available' => 3, 'represented' => array(),
            'disable_pending' => true,
        )),
    )));
} catch (InvalidArgumentException $e) {
    $rejected_nonzero = true;
}

// 2. Draft product with qty == 0 WITHOUT flag MUST be rejected.
$rejected_unflagged = false;
try {
    rootedops_mp_stock(new WP_REST_Request(array(
        'revision' => 1,
        'products' => array(array(
            'woo_id' => 1086, 'parent_woo_id' => 0, 'sku' => 'SKU-86',
            'source_key' => 'src:86', 'available' => 0, 'represented' => array(),
        )),
    )));
} catch (InvalidArgumentException $e) {
    $rejected_unflagged = true;
}

// 3. Draft product with qty == 0 AND disable_pending=true MUST succeed and confirm stock=0.
$res = rootedops_mp_stock(new WP_REST_Request(array(
    'revision' => 2,
    'products' => array(array(
        'woo_id' => 1086, 'parent_woo_id' => 0, 'sku' => 'SKU-86',
        'source_key' => 'src:86', 'available' => 0, 'represented' => array(),
        'disable_pending' => true,
    )),
)));
echo json_encode(array(
    'rejected_nonzero' => $rejected_nonzero,
    'rejected_unflagged' => $rejected_unflagged,
    'result' => $res,
));
'''.replace('__PHP_FILE__', str(php_path))
        proc = subprocess.run([php_bin], input=harness, text=True, capture_output=True, check=True)
        out = json.loads(proc.stdout)
        self.assertTrue(out['rejected_nonzero'])
        self.assertTrue(out['rejected_unflagged'])
        self.assertEqual(out['result']['status'], 'published')
        self.assertEqual(out['result']['products'][0]['quantity'], 0)
        self.assertEqual(out['result']['products'][0]['woo_status'], 'draft')


if __name__ == '__main__':
    unittest.main()
