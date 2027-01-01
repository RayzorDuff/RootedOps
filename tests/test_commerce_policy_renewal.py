"""Comprehensive unit tests for Commerce Policy Audit & Coordinated Staged Renewal Tooling."""
import copy
import io
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import commerce_policy_renewal as renewal  # noqa: E402


def _sample_channel_tax_policy(*, valid_from='2026-12-01', valid_through='2026-12-31', policy_id='rel-b-tax-2026-v1'):
    dates = {'valid_from': valid_from, 'valid_through': valid_through}
    return {
        **dates,
        'version': 2,
        'enabled': True,
        'prepayment_required': True,
        'site_key': 'danks.store',
        'policy_id': policy_id,
        'review_reference': 'REV-TAX-2026',
        'merchant_id': 'MERCH-SYN',
        'address_basis': 'shipping',
        'shipping_item': 'SHIPPING-USPS',
        'co_gis': {
            'rule': {
                **dates,
                'evidence_id': 'co-gis-2026',
                'rounding': 'line',
                'review_reference': 'REV-CO-GIS-2026',
                'shipping_methods': ['flat_rate:1', 'free_shipping:2'],
                'source_references': ['CO-GIS-2026'],
                'retail_delivery_fee': {
                    'disposition': 'not_due',
                    'review_reference': 'REV-CO-RDF-2026',
                },
            },
        },
        'destinations': {
            'addr_hash_1': {
                **dates,
                'evidence_id': 'co-dest-2026',
                'rounding': 'line',
                'review_reference': 'REV-DEST-2026',
                'shipping_methods': ['flat_rate:1'],
                'source_references': ['CO-2026'],
                'retail_delivery_fee': {
                    'disposition': 'not_due',
                    'review_reference': 'REV-DEST-RDF-2026',
                },
            },
        },
        'pickup': {
            'local_pickup:1': {
                **dates,
                'evidence_id': 'co-pickup-2026',
                'rounding': 'line',
                'review_reference': 'REV-PICKUP-2026',
                'shipping_methods': ['local_pickup:1'],
                'source_references': ['CO-PICKUP-2026'],
                'retail_delivery_fee': {
                    'disposition': 'not_due',
                    'review_reference': 'REV-PICKUP-RDF-2026',
                },
            },
        },
        'no_collection': {
            'TX': {
                **dates,
                'evidence_id': 'tx-nocoll-2026',
                'determination': 'reviewed_no_obligation',
                'covers_local_obligations': True,
                'review_reference': 'REV-NOCOLL-TX-2026',
                'rounding': 'line',
                'shipping_methods': ['flat_rate:1'],
                'source_references': ['TX-NEXUS-2026'],
                'retail_delivery_fee': {
                    'disposition': 'not_due',
                    'review_reference': 'REV-TX-RDF-2026',
                },
            },
        },
        'zero_consideration': {
            'CO': {
                **dates,
                'evidence_id': 'co-zero-2026',
                'review_reference': 'REV-ZERO-CO-2026',
                'rounding': 'line',
                'shipping_methods': ['free_shipping:2'],
                'source_references': ['CO-ZERO-2026'],
                'retail_delivery_fee': {
                    'disposition': 'not_due',
                    'review_reference': 'REV-ZERO-RDF-2026',
                },
            },
        },
    }


def _sample_worker_config(*, valid_from='2026-12-01', valid_through='2026-12-31'):
    dates = {'valid_from': valid_from, 'valid_through': valid_through}
    return {
        'mode': 'review',
        'enabled': True,
        'automation_enabled': False,
        'automatic_capture': False,
        'publication_enabled': False,
        'site_key': 'danks.store',
        'channel_tax_policy': _sample_channel_tax_policy(valid_from=valid_from, valid_through=valid_through),
        'channel_tax_policy_history': {
            'deadbeef' * 8: {
                'valid_from': '2025-01-01',
                'valid_through': '2025-12-31',
                'policy_id': 'legacy-tax-2025',
                'enabled': True,
            },
        },
        'routine_order_policy': {
            **dates,
            'enabled': True,
            'version': 1,
            'policy_id': 'rel-b-routine-2026-v1',
            'tax_policy_id': 'rel-b-tax-2026-v1',
            'review_reference': 'REV-ROUTINE-2026',
            'merchant_id': 'MERCH-SYN',
            'posting_date_basis': 'same_utc_checkout_and_paid_day',
        },
        'routine_order_policy_history': {
            'routine-2025': {
                'valid_from': '2025-01-01',
                'valid_through': '2025-12-31',
                'policy_id': 'routine-2025',
                'tax_policy_id': 'legacy-tax-2025',
                'enabled': True,
            },
        },
        'guided_decisions': {
            'owner_distribution': {
                **dates,
                'enabled': True,
                'version': 1,
                'policy_id': 'owner-gift-2026',
                'review_reference': 'REV-OWNER-2026',
                'max_discount': '250.00',
            },
            'promotional_expense': {
                **dates,
                'enabled': False,
                'version': 1,
                'policy_id': 'promo-dist-2026',
                'review_reference': 'REV-PROMO-2026',
                'max_discount': '100.00',
            },
        },
    }


def _sample_checkout_config(*, valid_from='2026-12-01', valid_through='2026-12-31'):
    return {
        'channel_tax_policy': _sample_channel_tax_policy(valid_from=valid_from, valid_through=valid_through),
        'mappings': {
            '101': {'erp_item_code': 'ITEM-FOOD-1', 'sku': 'FOOD-1', 'ecommerce_id': 1},
        },
    }


def _sample_erp_site_config(*, valid_from='2026-12-01', valid_through='2026-12-31'):
    dates = {'valid_from': valid_from, 'valid_through': valid_through}
    return {
        'db_password': 'SUPER_SECRET_DB_PASSWORD_NEVER_PRINT',
        'commerce_channel_tax_evidence_key': 'SUPER_SECRET_HMAC_KEY_NEVER_PRINT_123456',
        'commerce_order_integration_enabled': False,
        'commerce_channel_tax_policy': _sample_channel_tax_policy(valid_from=valid_from, valid_through=valid_through),
        'commerce_channel_tax_policy_history': {
            'deadbeef' * 8: {
                'valid_from': '2025-01-01',
                'valid_through': '2025-12-31',
                'policy_id': 'legacy-tax-2025',
                'enabled': True,
            },
        },
        'commerce_routine_order': {
            **dates,
            'enabled': True,
            'version': 1,
            'policy_id': 'rel-b-routine-2026-v1',
            'tax_policy_id': 'rel-b-tax-2026-v1',
            'review_reference': 'REV-ROUTINE-2026',
            'company': 'Synthetic Co',
            'max_order_total': '500.00',
            'guided_decisions': {
                'owner_distribution': {
                    **dates,
                    'enabled': True,
                    'version': 1,
                    'policy_id': 'owner-gift-2026',
                    'review_reference': 'REV-OWNER-2026',
                },
            },
        },
        'commerce_routine_order_history': {
            'routine-2025': {
                'valid_from': '2025-01-01',
                'valid_through': '2025-12-31',
                'policy_id': 'routine-2025',
                'tax_policy_id': 'legacy-tax-2025',
                'enabled': True,
                'guided_decisions': {
                    'owner_distribution': {
                        'policy_id': 'nested-guided-2025',
                    },
                },
            },
        },
    }


def _full_2027_stage_flags(*, include_routine=True, include_guided=True):
    flags = [
        '--new-tax-policy-id', 'rel-b-tax-2027-v1',
        '--tax-valid-from', '2027-01-01',
        '--tax-valid-through', '2027-12-31',
        '--tax-review-reference', 'REV-TAX-2027-01',
        '--co-gis-review-reference', 'REV-CO-GIS-2027-01',
        '--destination-review-reference', 'REV-DEST-2027-01',
        '--pickup-review-reference', 'REV-PICKUP-2027-01',
        '--no-collection-review-reference', 'REV-NOCOLL-2027-01',
        '--zero-consideration-review-reference', 'REV-ZERO-2027-01',
        '--rdf-review-reference', 'REV-CO-RDF-2027-CLOSE',
    ]
    if include_routine:
        flags.extend([
            '--new-routine-policy-id', 'rel-b-routine-2027-v1',
            '--routine-valid-from', '2027-01-01',
            '--routine-valid-through', '2027-12-31',
            '--routine-review-reference', 'REV-ROUTINE-2027-01',
        ])
    if include_guided:
        flags.extend([
            '--new-guided-policy-id', 'rel-b-guided-2027-v1',
            '--guided-review-reference', 'REV-GUIDED-2027-01',
        ])
    return flags


def _run_cli(argv):
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        try:
            code = renewal.main(argv)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class CommercePolicyRenewalTests(unittest.TestCase):
    def test_standing_preserves_explicit_nested_rdf_expiries(self):
        source = _sample_worker_config()
        tax = source['channel_tax_policy']
        co = tax['co_gis']['rule']['retail_delivery_fee']
        dest = tax['destinations']['addr_hash_1']['retail_delivery_fee']
        pickup = tax['pickup']['local_pickup:1']['retail_delivery_fee']
        interstate = tax['no_collection']['TX']['retail_delivery_fee']
        co['valid_through'] = '2026-12-31'
        dest['valid_through'] = '2026-12-31'
        pickup['valid_through'] = '2027-06-30'
        interstate['valid_through'] = '2026-12-31'
        preserved = 'channel_tax_policy.co_gis.rule.retail_delivery_fee'
        original = copy.deepcopy(source)
        staged, meta = renewal.build_standing(
            source, authorization_reference='synthetic-owner',
            new_tax_policy_id='standing-tax-test',
            new_routine_policy_id='standing-routine-test',
            new_guided_policy_id='standing-guided-test',
            keep_expiry=(preserved, 'channel_tax_policy.no_collection.TX'))
        self.assertEqual(source, original)
        new_tax = staged['channel_tax_policy']
        self.assertIsNone(new_tax['co_gis']['rule']['valid_through'])
        self.assertEqual(new_tax['co_gis']['rule']['retail_delivery_fee']['valid_through'], '2026-12-31')
        self.assertNotIn('valid_through', new_tax['destinations']['addr_hash_1']['retail_delivery_fee'])
        self.assertEqual(new_tax['pickup']['local_pickup:1']['retail_delivery_fee']['valid_through'], '2027-06-30')
        self.assertEqual(new_tax['no_collection']['TX']['retail_delivery_fee']['valid_through'], '2026-12-31')
        self.assertIn(f'{preserved} (ends 2026-12-31)', meta['kept_expiry'])
        self.assertIn('channel_tax_policy.pickup.local_pickup:1.retail_delivery_fee (ends 2027-06-30)', meta['kept_expiry'])
        self.assertIn('channel_tax_policy.no_collection.TX.retail_delivery_fee (ends 2026-12-31)', meta['kept_expiry'])
        self.assertIn('channel_tax_policy.destinations.addr_hash_1.retail_delivery_fee', meta['standing_paths'])
        report = renewal.audit_configs(staged, as_of=renewal.date(2027, 1, 1))
        self.assertIn('rdf_expired', {item['code'] for item in report['failures']})

    def test_distinct_policy_identities_required_and_shared_id_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'commerce-order.json'
            out = root / 'commerce-order-2027.json'
            src.write_text(json.dumps(_sample_worker_config()), encoding='utf-8')

            # 1. Legacy --new-policy-id flag is removed
            code, _, err = _run_cli([
                'stage-renewal', '--source', str(src), '--output', str(out),
                '--new-policy-id', 'shared-2027',
            ])
            self.assertNotEqual(code, 0)
            self.assertIn('unrecognized arguments', err)
            self.assertFalse(out.exists())

            # 2. Identical --new-tax-policy-id and --new-routine-policy-id fails closed
            flags = _full_2027_stage_flags()
            idx = flags.index('rel-b-routine-2027-v1')
            flags[idx] = 'rel-b-tax-2027-v1'
            code, _, err = _run_cli(['stage-renewal', '--source', str(src), '--output', str(out), *flags])
            self.assertNotEqual(code, 0)
            self.assertIn('distinct policy IDs', err)
            self.assertFalse(out.exists())

            # 3. --new-guided-policy-id matching tax or routine ID fails closed
            flags_g = _full_2027_stage_flags()
            flags_g[flags_g.index('rel-b-guided-2027-v1')] = 'rel-b-routine-2027-v1'
            code, _, err = _run_cli(['stage-renewal', '--source', str(src), '--output', str(out), *flags_g])
            self.assertNotEqual(code, 0)
            self.assertIn('--new-guided-policy-id', err)
            self.assertFalse(out.exists())

            # 4. Missing --new-routine-policy-id on worker config fails closed
            code, _, err = _run_cli([
                'stage-renewal', '--source', str(src), '--output', str(out),
                *_full_2027_stage_flags(include_routine=False),
            ])
            self.assertNotEqual(code, 0)
            self.assertIn('--new-routine-policy-id', err)
            self.assertFalse(out.exists())

    def test_automatic_active_to_history_retention_with_digest_provenance_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            worker_src = root / 'commerce-order.json'
            worker_out = root / 'commerce-order-2027.json'
            erp_src = root / 'site_config.json'
            erp_out = root / 'site_config-2027.json'

            orig_worker = _sample_worker_config()
            orig_erp = _sample_erp_site_config()
            worker_src.write_text(json.dumps(orig_worker, indent=2), encoding='utf-8')
            erp_src.write_text(json.dumps(orig_erp, indent=2), encoding='utf-8')

            prior_tax_sha = renewal._canonical_sha256(orig_worker['channel_tax_policy'])
            prior_routine_sha = renewal._canonical_sha256(orig_worker['routine_order_policy'])
            prior_erp_tax_sha = renewal._canonical_sha256(orig_erp['commerce_channel_tax_policy'])
            prior_erp_routine_sha = renewal._canonical_sha256(orig_erp['commerce_routine_order'])

            # Stage worker
            code_w, out_w, err_w = _run_cli([
                'stage-renewal', '--source', str(worker_src), '--output', str(worker_out),
                *_full_2027_stage_flags(),
            ])
            self.assertEqual(code_w, 0, err_w)
            summary_w = json.loads(out_w)
            staged_w = json.loads(worker_out.read_text(encoding='utf-8'))

            # Verify prior active channel_tax_policy archived unmodified under canonical SHA-256
            self.assertIn(prior_tax_sha, staged_w['channel_tax_policy_history'])
            archived_tax = staged_w['channel_tax_policy_history'][prior_tax_sha]
            self.assertEqual(archived_tax, orig_worker['channel_tax_policy'])
            self.assertEqual(renewal._canonical_sha256(archived_tax), prior_tax_sha)
            # Pre-existing history entry untouched
            self.assertEqual(
                staged_w['channel_tax_policy_history']['deadbeef' * 8],
                orig_worker['channel_tax_policy_history']['deadbeef' * 8],
            )

            # Verify prior active routine_order_policy archived under policy_id with policy_sha256
            self.assertIn('rel-b-routine-2026-v1', staged_w['routine_order_policy_history'])
            archived_routine = staged_w['routine_order_policy_history']['rel-b-routine-2026-v1']
            self.assertEqual(archived_routine['policy_id'], 'rel-b-routine-2026-v1')
            self.assertEqual(archived_routine['valid_from'], '2026-12-01')
            self.assertEqual(archived_routine['valid_through'], '2026-12-31')
            self.assertEqual(archived_routine['review_reference'], 'REV-ROUTINE-2026')
            self.assertEqual(archived_routine['policy_sha256'], prior_routine_sha)
            # Pre-existing routine history untouched
            self.assertEqual(
                staged_w['routine_order_policy_history']['routine-2025'],
                orig_worker['routine_order_policy_history']['routine-2025'],
            )
            self.assertEqual(len(summary_w['archived_policies']), 2)

            # Stage ERP
            code_e, out_e, err_e = _run_cli([
                'stage-renewal', '--source', str(erp_src), '--output', str(erp_out),
                *_full_2027_stage_flags(),
            ])
            self.assertEqual(code_e, 0, err_e)
            self.assertNotIn('SUPER_SECRET', out_e)
            staged_e = json.loads(erp_out.read_text(encoding='utf-8'))

            self.assertIn(prior_erp_tax_sha, staged_e['commerce_channel_tax_policy_history'])
            self.assertEqual(
                staged_e['commerce_channel_tax_policy_history'][prior_erp_tax_sha],
                orig_erp['commerce_channel_tax_policy'],
            )
            self.assertIn('rel-b-routine-2026-v1', staged_e['commerce_routine_order_history'])
            self.assertEqual(
                staged_e['commerce_routine_order_history']['rel-b-routine-2026-v1']['policy_sha256'],
                prior_erp_routine_sha,
            )
            self.assertEqual(
                staged_e['commerce_routine_order_history']['routine-2025'],
                orig_erp['commerce_routine_order_history']['routine-2025'],
            )

            # Refuses to overwrite a conflicting pre-existing history entry
            tampered = copy.deepcopy(orig_worker)
            tampered['routine_order_policy_history']['rel-b-routine-2026-v1'] = {
                'policy_id': 'rel-b-routine-2026-v1', 'valid_from': '2026-01-01', 'valid_through': '2026-06-30',
            }
            tampered_src = root / 'tampered.json'
            tampered_out = root / 'tampered-out.json'
            tampered_src.write_text(json.dumps(tampered), encoding='utf-8')
            code_t, _, err_t = _run_cli([
                'stage-renewal', '--source', str(tampered_src), '--output', str(tampered_out),
                *_full_2027_stage_flags(),
            ])
            self.assertNotEqual(code_t, 0)
            self.assertIn('overwrite pre-existing history entry', err_t)
            self.assertFalse(tampered_out.exists())

    def test_refuses_reusing_any_active_or_historical_policy_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            erp_src = root / 'site_config.json'
            erp_out = root / 'site_config-2027.json'
            erp_src.write_text(json.dumps(_sample_erp_site_config()), encoding='utf-8')

            reused_cases = [
                ('--new-tax-policy-id', 'rel-b-tax-2026-v1'),        # active tax ID
                ('--new-tax-policy-id', 'legacy-tax-2025'),          # historical tax entry policy_id
                ('--new-tax-policy-id', 'deadbeef' * 8),             # historical tax dict key
                ('--new-routine-policy-id', 'rel-b-routine-2026-v1'),  # active routine ID
                ('--new-routine-policy-id', 'routine-2025'),         # historical routine dict key & policy_id
                ('--new-routine-policy-id', 'owner-gift-2026'),      # active nested guided policy_id
                ('--new-guided-policy-id', 'nested-guided-2025'),    # historical nested guided policy_id
            ]
            for flag, bad_id in reused_cases:
                with self.subTest(flag=flag, bad_id=bad_id):
                    flags = _full_2027_stage_flags()
                    pos = flags.index(flag) + 1
                    flags[pos] = bad_id
                    code, _, err = _run_cli([
                        'stage-renewal', '--source', str(erp_src), '--output', str(erp_out), *flags,
                    ])
                    self.assertNotEqual(code, 0)
                    self.assertIn('active or historical policy_id', err)
                    self.assertFalse(erp_out.exists())

    def test_refuses_auto_extending_rdf_no_collection_destinations_pickup_co_gis_zero_or_guided(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'commerce-order.json'
            out = root / 'commerce-order-2027.json'
            src.write_text(json.dumps(_sample_worker_config()), encoding='utf-8')

            # Dropping ANY single scope-specific review reference fails closed naming the exact unreviewed scope!
            required_scope_checks = [
                ('--rdf-review-reference', 'retail_delivery_fee'),
                ('--no-collection-review-reference', 'channel_tax_policy.no_collection.TX'),
                ('--destination-review-reference', 'channel_tax_policy.destinations.addr_hash_1'),
                ('--pickup-review-reference', 'channel_tax_policy.pickup.local_pickup:1'),
                ('--co-gis-review-reference', 'channel_tax_policy.co_gis.rule'),
                ('--zero-consideration-review-reference', 'channel_tax_policy.zero_consideration.CO'),
                ('--guided-review-reference', 'guided_decisions.owner_distribution'),
            ]
            for omitted_flag, expected_scope in required_scope_checks:
                with self.subTest(omitted=omitted_flag):
                    flags = _full_2027_stage_flags()
                    idx = flags.index(omitted_flag)
                    del flags[idx:idx + 2]
                    code, _, err = _run_cli([
                        'stage-renewal', '--source', str(src), '--output', str(out), *flags,
                    ])
                    self.assertNotEqual(code, 0)
                    self.assertIn(expected_scope, err)
                    self.assertFalse(out.exists())

            # Refuses auto-extending non-'not_due' RDF AND same-year RDF without --rdf-review-reference
            same_year = _sample_worker_config(valid_from='2026-01-01', valid_through='2026-06-30')
            same_year['channel_tax_policy']['destinations']['addr_hash_1']['retail_delivery_fee']['disposition'] = 'collected'
            src_h1 = root / 'h1.json'
            out_h2 = root / 'h2.json'
            src_h1.write_text(json.dumps(same_year), encoding='utf-8')
            flags_h2 = [
                '--new-tax-policy-id', 'rel-b-tax-2026-h2',
                '--tax-valid-from', '2026-07-01',
                '--tax-valid-through', '2026-12-31',
                '--tax-review-reference', 'REV-TAX-H2',
                '--new-routine-policy-id', 'rel-b-routine-2026-h2',
                '--routine-valid-from', '2026-07-01',
                '--routine-valid-through', '2026-12-31',
                '--routine-review-reference', 'REV-ROUTINE-H2',
                '--new-guided-policy-id', 'rel-b-guided-2026-h2',
                '--guided-review-reference', 'REV-GUIDED-H2',
                '--co-gis-review-reference', 'REV-CO-GIS-H2',
                '--destination-review-reference', 'REV-DEST-H2',
                '--pickup-review-reference', 'REV-PICKUP-H2',
                '--no-collection-review-reference', 'REV-NOCOLL-H2',
                '--zero-consideration-review-reference', 'REV-ZERO-H2',
            ]
            code_h2, _, err_h2 = _run_cli([
                'stage-renewal', '--source', str(src_h1), '--output', str(out_h2), *flags_h2,
            ])
            self.assertNotEqual(code_h2, 0)
            self.assertIn('--rdf-review-reference', err_h2)
            self.assertFalse(out_h2.exists())

            # Refuses reusing prior RDF review_reference
            flags_reuse_rdf = _full_2027_stage_flags()
            flags_reuse_rdf[flags_reuse_rdf.index('REV-CO-RDF-2027-CLOSE')] = 'REV-CO-RDF-2026'
            code_rr, _, err_rr = _run_cli([
                'stage-renewal', '--source', str(src), '--output', str(out), *flags_reuse_rdf,
            ])
            self.assertNotEqual(code_rr, 0)
            self.assertIn('prior retail_delivery_fee', err_rr)
            self.assertFalse(out.exists())

            # Refuses reusing prior no_collection review_reference
            flags_reuse_nc = _full_2027_stage_flags()
            flags_reuse_nc[flags_reuse_nc.index('REV-NOCOLL-2027-01')] = 'REV-NOCOLL-TX-2026'
            code_nc, _, err_nc = _run_cli([
                'stage-renewal', '--source', str(src), '--output', str(out), *flags_reuse_nc,
            ])
            self.assertNotEqual(code_nc, 0)
            self.assertIn('prior no_collection', err_nc)
            self.assertFalse(out.exists())

            # Scoped --*-valid-through overrides are honored independently
            scoped_flags = _full_2027_stage_flags() + [
                '--rdf-valid-through', '2027-06-30',
                '--no-collection-valid-through', '2027-06-30',
                '--destination-valid-through', '2027-09-30',
                '--pickup-valid-through', '2027-08-31',
            ]
            code_sc, _, err_sc = _run_cli([
                'stage-renewal', '--source', str(src), '--output', str(out), *scoped_flags,
            ])
            self.assertEqual(code_sc, 0, err_sc)
            staged = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual(staged['channel_tax_policy']['no_collection']['TX']['valid_through'], '2027-06-30')
            self.assertEqual(staged['channel_tax_policy']['destinations']['addr_hash_1']['valid_through'], '2027-09-30')
            self.assertEqual(staged['channel_tax_policy']['pickup']['local_pickup:1']['valid_through'], '2027-08-31')
            self.assertEqual(
                staged['channel_tax_policy']['co_gis']['rule']['retail_delivery_fee']['valid_through'],
                '2027-06-30',
            )
            # Disabled guided decision remains untouched and disabled
            self.assertIs(staged['guided_decisions']['promotional_expense']['enabled'], False)
            self.assertEqual(staged['guided_decisions']['promotional_expense']['valid_through'], '2026-12-31')
            self.assertEqual(staged['guided_decisions']['promotional_expense']['policy_id'], 'promo-dist-2026')

    def test_refuses_in_place_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'commerce-order.json'
            original_text = json.dumps(_sample_worker_config(), indent=2)
            src.write_text(original_text, encoding='utf-8')
            code, _, err = _run_cli([
                'stage-renewal', '--source', str(src), '--output', str(src), *_full_2027_stage_flags(),
            ])
            self.assertNotEqual(code, 0)
            self.assertIn('in-place', err)
            self.assertEqual(src.read_text(encoding='utf-8'), original_text)

    def test_audit_strict_failure_semantics_across_all_participants_and_item_reviews(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            worker_path = root / 'commerce-order.json'
            checkout_path = root / 'commerce-checkout-tax.json'
            erp_path = root / 'site_config.json'
            items_path = root / 'erp-item-reviews.json'

            worker_cfg = _sample_worker_config()
            checkout_cfg = _sample_checkout_config()
            erp_cfg = _sample_erp_site_config()
            wp_digest = renewal._canonical_sha256(worker_cfg['channel_tax_policy'])
            good_items = [
                {
                    'item': 'ITEM-FOOD-1',
                    'review_type': 'geographic',
                    'effective_from': '2026-01-01',
                    'review_expires': '2027-06-30',
                    'review_reference': 'REV-GEO-1',
                },
                {
                    'item': 'ITEM-FOOD-1',
                    'review_type': 'tax',
                    'effective_from': '2026-01-01',
                    'review_expires': None,
                    'review_reference': 'REV-TAX-1',
                },
            ]
            worker_path.write_text(json.dumps(worker_cfg), encoding='utf-8')
            checkout_path.write_text(json.dumps(checkout_cfg), encoding='utf-8')
            erp_path.write_text(json.dumps(erp_cfg), encoding='utf-8')
            items_path.write_text(json.dumps(good_items), encoding='utf-8')

            # 1. Clean 2026 Dec 15 audit: expiring_soon (16 days), exit 0 (no --fail-on-warn), exit 1 with --fail-on-warn
            code, out, err = _run_cli([
                'audit',
                '--config', str(worker_path),
                '--checkout-config', str(checkout_path),
                '--erp-site-config', str(erp_path),
                '--wp-policy-digest', wp_digest,
                '--erp-item-reviews', str(items_path),
                '--as-of', '2026-12-15',
                '--warn-days', '30',
            ])
            self.assertEqual(code, 0, err)
            rep = json.loads(out)
            self.assertEqual(rep['status'], 'expiring_soon')
            self.assertEqual(rep['days_remaining'], 16)
            self.assertEqual(rep['failure_count'], 0)
            self.assertNotIn('SUPER_SECRET_DB_PASSWORD', out)
            self.assertNotIn('SUPER_SECRET_HMAC_KEY', out)
            self.assertTrue(any(w['code'] == 'year_boundary_rdf_reassessment' for w in rep['warnings']))

            warn_code, _, _ = _run_cli([
                'audit', '--config', str(worker_path), '--checkout-config', str(checkout_path),
                '--erp-site-config', str(erp_path), '--wp-policy-digest', wp_digest,
                '--as-of', '2026-12-15', '--warn-days', '30', '--fail-on-warn',
            ])
            self.assertEqual(warn_code, 1)

            # 2. Expired active policy -> exit 2, status="failed"
            code_exp, out_exp, _ = _run_cli([
                'audit', '--config', str(worker_path), '--as-of', '2027-01-01',
            ])
            self.assertEqual(code_exp, 2)
            rep_exp = json.loads(out_exp)
            self.assertEqual(rep_exp['status'], 'failed')
            self.assertGreater(rep_exp['expired_count'], 0)

            # 3. Future-effective-only active policy (valid_from > as_of) -> exit 2, status="failed"
            code_fut, out_fut, _ = _run_cli([
                'audit', '--config', str(worker_path), '--as-of', '2026-11-15',
            ])
            self.assertEqual(code_fut, 2)
            rep_fut = json.loads(out_fut)
            self.assertEqual(rep_fut['status'], 'failed')
            self.assertGreater(rep_fut['not_yet_effective_count'], 0)
            self.assertTrue(any(f['code'] == 'policy_not_yet_effective' for f in rep_fut['failures']))

            # 4. Missing expected policy section in worker config -> exit 2
            missing_w = copy.deepcopy(worker_cfg)
            del missing_w['routine_order_policy']
            mw_path = root / 'missing-worker.json'
            mw_path.write_text(json.dumps(missing_w), encoding='utf-8')
            code_mw, out_mw, _ = _run_cli(['audit', '--config', str(mw_path), '--as-of', '2026-12-15'])
            self.assertEqual(code_mw, 2)
            self.assertTrue(any(f['code'] == 'missing_policy_section' for f in json.loads(out_mw)['failures']))

            # 5. Missing expected policy section in ERP site config -> exit 2
            missing_e = copy.deepcopy(erp_cfg)
            del missing_e['commerce_channel_tax_policy']
            me_path = root / 'missing-erp.json'
            me_path.write_text(json.dumps(missing_e), encoding='utf-8')
            code_me, out_me, _ = _run_cli([
                'audit', '--config', str(worker_path), '--erp-site-config', str(me_path), '--as-of', '2026-12-15',
            ])
            self.assertEqual(code_me, 2)
            self.assertTrue(any(f['code'] == 'missing_policy_section' for f in json.loads(out_me)['failures']))

            # 6. Worker vs checkout drift (digest & valid_through) -> exit 2
            drifted_checkout = copy.deepcopy(checkout_cfg)
            drifted_checkout['channel_tax_policy']['valid_through'] = '2026-12-30'
            dc_path = root / 'drifted-checkout.json'
            dc_path.write_text(json.dumps(drifted_checkout), encoding='utf-8')
            code_dc, out_dc, _ = _run_cli([
                'audit', '--config', str(worker_path), '--checkout-config', str(dc_path), '--as-of', '2026-12-15',
            ])
            self.assertEqual(code_dc, 2)
            dc_codes = {f['code'] for f in json.loads(out_dc)['failures']}
            self.assertIn('checkout_policy_digest_drift', dc_codes)
            self.assertIn('checkout_policy_window_drift', dc_codes)

            # 7. Worker vs ERP routine policy_id drift -> exit 2
            drifted_erp = copy.deepcopy(erp_cfg)
            drifted_erp['commerce_routine_order']['policy_id'] = 'different-routine-id'
            de_path = root / 'drifted-erp.json'
            de_path.write_text(json.dumps(drifted_erp), encoding='utf-8')
            code_de, out_de, _ = _run_cli([
                'audit', '--config', str(worker_path), '--erp-site-config', str(de_path), '--as-of', '2026-12-15',
            ])
            self.assertEqual(code_de, 2)
            self.assertTrue(any(f['code'] == 'erp_routine_policy_id_drift' for f in json.loads(out_de)['failures']))

            # 8. routine_order.tax_policy_id != channel_tax_policy.policy_id -> exit 2
            bad_link = copy.deepcopy(worker_cfg)
            bad_link['routine_order_policy']['tax_policy_id'] = 'stale-tax-id'
            bl_path = root / 'bad-link.json'
            bl_path.write_text(json.dumps(bad_link), encoding='utf-8')
            code_bl, out_bl, _ = _run_cli(['audit', '--config', str(bl_path), '--as-of', '2026-12-15'])
            self.assertEqual(code_bl, 2)
            self.assertTrue(any(f['code'] == 'tax_policy_id_drift' for f in json.loads(out_bl)['failures']))

            # 9. WordPress checkout policy digest mismatch -> exit 2
            code_wp, out_wp, _ = _run_cli([
                'audit', '--config', str(worker_path), '--checkout-config', str(checkout_path),
                '--erp-site-config', str(erp_path),
                '--wp-policy-digest', '0' * 64,
                '--as-of', '2026-12-15',
            ])
            self.assertEqual(code_wp, 2)
            self.assertTrue(any(f['code'] == 'wp_policy_digest_drift' for f in json.loads(out_wp)['failures']))

            # 10. Expired ERP item geographic review -> exit 2
            expired_items = copy.deepcopy(good_items)
            expired_items[0]['review_expires'] = '2026-12-10'
            exp_items_path = root / 'expired-items.json'
            exp_items_path.write_text(json.dumps(expired_items), encoding='utf-8')
            code_ei, out_ei, _ = _run_cli([
                'audit', '--config', str(worker_path), '--erp-item-reviews', str(exp_items_path),
                '--as-of', '2026-12-15',
            ])
            self.assertEqual(code_ei, 2)
            self.assertTrue(any(f['code'] == 'erp_item_review_expired' for f in json.loads(out_ei)['failures']))

            # 11. Disabled expired sub-policy does NOT cause active failure
            ok_cfg = _sample_worker_config(valid_from='2027-01-01', valid_through='2027-12-31')
            ok_cfg['guided_decisions']['promotional_expense']['valid_from'] = '2026-01-01'
            ok_cfg['guided_decisions']['promotional_expense']['valid_through'] = '2026-12-31'
            ok_path = root / 'ok-worker.json'
            ok_path.write_text(json.dumps(ok_cfg), encoding='utf-8')
            code_ok, out_ok, _ = _run_cli(['audit', '--config', str(ok_path), '--as-of', '2027-01-15'])
            self.assertEqual(code_ok, 0)
            self.assertEqual(json.loads(out_ok)['status'], 'ok')

    def test_coordinated_staging_across_worker_checkout_and_erp_configs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            w_src, w_out = root / 'commerce-order.json', root / 'commerce-order-2027.json'
            c_src, c_out = root / 'commerce-checkout-tax.json', root / 'commerce-checkout-tax-2027.json'
            e_src, e_out = root / 'site_config.json', root / 'site_config-2027.json'
            items_path = root / 'erp-item-reviews.json'

            w_src.write_text(json.dumps(_sample_worker_config(), indent=2), encoding='utf-8')
            c_src.write_text(json.dumps(_sample_checkout_config(), indent=2), encoding='utf-8')
            e_src.write_text(json.dumps(_sample_erp_site_config(), indent=2), encoding='utf-8')
            items_path.write_text(json.dumps([
                {
                    'item': 'ITEM-FOOD-1',
                    'review_type': 'geographic',
                    'effective_from': '2026-01-01',
                    'review_expires': '2027-12-31',
                    'review_reference': 'REV-GEO-2027',
                },
            ]), encoding='utf-8')

            # Stage worker, checkout (no routine flags needed), and ERP
            cw, out_w, err_w = _run_cli(['stage-renewal', '--source', str(w_src), '--output', str(w_out), *_full_2027_stage_flags()])
            cc, out_c, err_c = _run_cli([
                'stage-renewal', '--source', str(c_src), '--output', str(c_out),
                *_full_2027_stage_flags(include_routine=False, include_guided=False),
            ])
            ce, out_e, err_e = _run_cli(['stage-renewal', '--source', str(e_src), '--output', str(e_out), *_full_2027_stage_flags()])

            self.assertEqual(cw, 0, err_w)
            self.assertEqual(cc, 0, err_c)
            self.assertEqual(ce, 0, err_e)

            for staged_path in (w_out, c_out, e_out):
                self.assertEqual(stat.S_IMODE(staged_path.stat().st_mode), 0o600)

            sum_w, sum_c, sum_e = json.loads(out_w), json.loads(out_c), json.loads(out_e)
            tax_digest = sum_w['policy_digests']['channel_tax_policy_sha256']
            self.assertEqual(sum_c['policy_digests']['channel_tax_policy_sha256'], tax_digest)
            self.assertEqual(sum_e['policy_digests']['commerce_channel_tax_policy_sha256'], tax_digest)

            # Verify disabled writers remain disabled
            staged_w = json.loads(w_out.read_text(encoding='utf-8'))
            staged_e = json.loads(e_out.read_text(encoding='utf-8'))
            self.assertIs(staged_w['automation_enabled'], False)
            self.assertIs(staged_w['automatic_capture'], False)
            self.assertIs(staged_w['publication_enabled'], False)
            self.assertIs(staged_e['commerce_order_integration_enabled'], False)

            # Distinct policy IDs + synced tax_policy_id
            self.assertEqual(staged_w['channel_tax_policy']['policy_id'], 'rel-b-tax-2027-v1')
            self.assertEqual(staged_w['routine_order_policy']['policy_id'], 'rel-b-routine-2027-v1')
            self.assertEqual(staged_w['routine_order_policy']['tax_policy_id'], 'rel-b-tax-2027-v1')
            self.assertEqual(staged_w['guided_decisions']['owner_distribution']['policy_id'], 'rel-b-guided-2027-v1-owner_distribution')
            self.assertEqual(staged_e['commerce_channel_tax_policy']['policy_id'], 'rel-b-tax-2027-v1')
            self.assertEqual(staged_e['commerce_routine_order']['policy_id'], 'rel-b-routine-2027-v1')
            self.assertEqual(staged_e['commerce_routine_order']['tax_policy_id'], 'rel-b-tax-2027-v1')

            # Pre-activation audit on 2026-12-15 FAILS (not_yet_effective)
            code_pre, out_pre, _ = _run_cli([
                'audit', '--config', str(w_out), '--checkout-config', str(c_out),
                '--erp-site-config', str(e_out), '--wp-policy-digest', tax_digest,
                '--erp-item-reviews', str(items_path), '--as-of', '2026-12-15',
            ])
            self.assertEqual(code_pre, 2)
            self.assertEqual(json.loads(out_pre)['status'], 'failed')

            # Prospective activation audit on 2027-01-01 PASSES cleanly (exit 0, status="ok", 364 days)
            code_live, out_live, err_live = _run_cli([
                'audit', '--config', str(w_out), '--checkout-config', str(c_out),
                '--erp-site-config', str(e_out), '--wp-policy-digest', tax_digest,
                '--erp-item-reviews', str(items_path), '--as-of', '2027-01-01',
            ])
            self.assertEqual(code_live, 0, err_live)
            rep_live = json.loads(out_live)
            self.assertEqual(rep_live['status'], 'ok')
            self.assertEqual(rep_live['days_remaining'], 364)
            self.assertEqual(rep_live['failure_count'], 0)

            # Subsequent renewal refuses reusing the archived 2026 policy IDs!
            w_2028 = root / 'commerce-order-2028.json'
            flags_2028 = [
                '--new-tax-policy-id', 'rel-b-tax-2026-v1',  # archived in channel_tax_policy_history!
                '--tax-valid-from', '2028-01-01',
                '--tax-valid-through', '2028-12-31',
                '--tax-review-reference', 'REV-TAX-2028',
                '--new-routine-policy-id', 'rel-b-routine-2028-v1',
                '--routine-valid-from', '2028-01-01',
                '--routine-valid-through', '2028-12-31',
                '--routine-review-reference', 'REV-ROUTINE-2028',
                '--new-guided-policy-id', 'rel-b-guided-2028-v1',
                '--guided-review-reference', 'REV-GUIDED-2028',
                '--co-gis-review-reference', 'REV-CO-GIS-2028',
                '--destination-review-reference', 'REV-DEST-2028',
                '--pickup-review-reference', 'REV-PICKUP-2028',
                '--no-collection-review-reference', 'REV-NOCOLL-2028',
                '--zero-consideration-review-reference', 'REV-ZERO-2028',
                '--rdf-review-reference', 'REV-CO-RDF-2028-CLOSE',
            ]
            code_28, _, err_28 = _run_cli(['stage-renewal', '--source', str(w_out), '--output', str(w_2028), *flags_2028])
            self.assertNotEqual(code_28, 0)
            self.assertIn('active or historical policy_id', err_28)


if __name__ == '__main__':
    unittest.main()

class CandidateIsolation(unittest.TestCase):
    def test_renewal_keeps_native_coupons_and_cash_as_reviewed(self):
        cash = dict(enabled=True, review_reference='REV-CASH', deferred_methods=['pickup_location:0', 'szbd-shipping-method:5'])
        for native in (True, None):
            with self.subTest(native=native), tempfile.TemporaryDirectory() as tmp:
                digests = set()
                for name, config, tax, routine in (('worker', _sample_worker_config(), 'channel_tax_policy', 'routine_order_policy'),
                                                   ('checkout', _sample_checkout_config(), 'channel_tax_policy', None),
                                                   ('erp', _sample_erp_site_config(), 'commerce_channel_tax_policy', 'commerce_routine_order')):
                    if native:
                        config[tax].update(native_woo_coupons=True)
                    if routine:
                        config[routine]['cash'] = cash
                    source, target = Path(tmp) / f'{name}.json', Path(tmp) / f'{name}-next.json'
                    source.write_text(json.dumps(config), encoding='utf-8')
                    flags = _full_2027_stage_flags(**({} if routine else dict(include_routine=False, include_guided=False)))
                    code, out, err = _run_cli(['stage-renewal', '--source', str(source), '--output', str(target), *flags])
                    self.assertEqual(code, 0, err)
                    staged = json.loads(target.read_text(encoding='utf-8'))
                    self.assertIs(staged[tax].get('native_woo_coupons'), native)
                    if routine:
                        self.assertEqual(staged[routine]['cash'], cash)
                    digests.add(json.loads(out)['policy_digests'][tax + '_sha256'])
                self.assertEqual(len(digests), 1)

    def test_existing_destination_and_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            live = Path(directory) / 'live'
            alias = live.with_name('candidate')
            renewal._atomic_write_private(live, 'original')
            alias.symlink_to(live)
            for dest in (live, alias):
                with self.assertRaises(FileExistsError):
                    renewal._atomic_write_private(dest, 'replacement')
            self.assertEqual(live.read_text(), 'original')

    def test_inclusive_expiry_and_rollback(self):
        from datetime import date
        old = ('2026-01-01', '2026-12-31')
        new = ('2027-01-01', '2027-12-31')
        for day, expected in [(date(2026, 12, 31), [True, False]),
                              (date(2027, 1, 1), [False, True])]:
            self.assertEqual([renewal._evaluate_window(*window, day, 30)[4]
                              for window in (old, new)], expected)
