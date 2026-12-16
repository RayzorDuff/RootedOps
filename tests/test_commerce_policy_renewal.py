"""Unit tests for Year-End Policy Validity Audit & Safe Operator Renewal Tooling."""
import copy
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import commerce_policy_renewal as renewal  # noqa: E402


def _sample_worker_config(*, valid_from='2026-12-01', valid_through='2026-12-31'):
    dates = {'valid_from': valid_from, 'valid_through': valid_through}
    return {
        'mode': 'review',
        'enabled': True,
        'automation_enabled': False,
        'automatic_capture': False,
        'publication_enabled': False,
        'site_key': 'danks.store',
        'channel_tax_policy': {
            **dates,
            'version': 2,
            'enabled': True,
            'prepayment_required': True,
            'site_key': 'danks.store',
            'policy_id': 'rel-b-2026-v1',
            'merchant_id': 'MERCH-SYN',
            'address_basis': 'shipping',
            'shipping_item': 'SHIPPING-USPS',
            'co_gis': {
                'rule': {
                    **dates,
                    'evidence_id': 'co-gis-2026',
                    'rounding': 'line',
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
                    'evidence_id': 'tx-dest-2026',
                    'rounding': 'line',
                    'shipping_methods': ['flat_rate:1'],
                    'source_references': ['TX-2026'],
                    'retail_delivery_fee': {
                        'disposition': 'not_due',
                        'review_reference': 'REV-TX-RDF-2026',
                    },
                },
            },
            'pickup': {
                'local_pickup:1': {
                    **dates,
                    'evidence_id': 'co-pickup-2026',
                    'rounding': 'line',
                    'shipping_methods': ['local_pickup:1'],
                    'source_references': ['CO-PICKUP-2026'],
                    'retail_delivery_fee': {
                        'disposition': 'not_due',
                        'review_reference': 'REV-PICKUP-RDF-2026',
                    },
                },
            },
        },
        'channel_tax_policy_history': {
            'deadbeef': {
                'valid_from': '2025-01-01',
                'valid_through': '2025-12-31',
                'policy_id': 'legacy-2025',
                'enabled': True,
            },
        },
        'routine_order_policy': {
            **dates,
            'enabled': True,
            'version': 1,
            'policy_id': 'routine-2026-v1',
            'tax_policy_id': 'rel-b-2026-v1',
            'merchant_id': 'MERCH-SYN',
            'posting_date_basis': 'same_utc_checkout_and_paid_day',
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


def _sample_erp_site_config(*, valid_from='2026-12-01', valid_through='2026-12-31'):
    dates = {'valid_from': valid_from, 'valid_through': valid_through}
    return {
        'db_password': 'SUPER_SECRET_DB_PASSWORD_NEVER_PRINT',
        'commerce_channel_tax_evidence_key': 'SUPER_SECRET_HMAC_KEY_NEVER_PRINT_123456',
        'commerce_order_integration_enabled': False,
        'commerce_channel_tax_policy': {
            **dates,
            'version': 2,
            'enabled': True,
            'policy_id': 'rel-b-2026-v1',
            'destinations': {
                'addr_hash_1': {
                    **dates,
                    'evidence_id': 'co-dest-2026',
                    'retail_delivery_fee': {
                        'disposition': 'not_due',
                        'review_reference': 'REV-CO-RDF-2026',
                    },
                },
            },
        },
        'commerce_routine_order': {
            **dates,
            'enabled': True,
            'version': 1,
            'policy_id': 'routine-2026-v1',
            'tax_policy_id': 'rel-b-2026-v1',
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
                'enabled': True,
            },
        },
    }


def _run_cli(argv):
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        code = renewal.main(argv)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class CommercePolicyRenewalTests(unittest.TestCase):
    def test_audit_dec_15_to_dec_31_2026_reports_16_days_remaining_and_rdf_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            worker_path = root / 'commerce-order.json'
            erp_path = root / 'site_config.json'
            worker_path.write_text(json.dumps(_sample_worker_config()), encoding='utf-8')
            erp_path.write_text(json.dumps(_sample_erp_site_config()), encoding='utf-8')

            code, out, err = _run_cli([
                'audit',
                '--config', str(worker_path),
                '--erp-site-config', str(erp_path),
                '--as-of', '2026-12-15',
                '--warn-days', '30',
            ])
            self.assertEqual(code, 0, err)
            report = json.loads(out)

            self.assertEqual(report['status'], 'expiring_soon')
            self.assertEqual(report['days_remaining'], 16)
            self.assertEqual(report['expired_count'], 0)
            self.assertGreaterEqual(report['expiring_soon_count'], 7)

            # Verify every required policy area is audited (and *_history is excluded)
            paths = {p['path'] for p in report['policies']}
            for expected_path in (
                'channel_tax_policy',
                'channel_tax_policy.co_gis.rule',
                'channel_tax_policy.destinations.addr_hash_1',
                'channel_tax_policy.pickup.local_pickup:1',
                'routine_order_policy',
                'guided_decisions.owner_distribution',
                'erp_site_config.commerce_channel_tax_policy',
                'erp_site_config.commerce_routine_order',
                'erp_site_config.commerce_routine_order.guided_decisions.owner_distribution',
            ):
                self.assertIn(expected_path, paths)
            self.assertFalse(any('_history' in p for p in paths))

            # Every active policy reports 16 days remaining and expiring_soon
            for entry in report['policies']:
                self.assertEqual(entry['days_remaining'], 16)
                self.assertEqual(entry['status'], 'expiring_soon')

            # Year-boundary Colorado RDF reassessment warning is emitted
            rdf_warnings = [w for w in report['warnings'] if w['code'] == 'year_boundary_rdf_reassessment']
            self.assertTrue(rdf_warnings)
            self.assertIn('2026 close reconciliation', rdf_warnings[0]['message'])
            self.assertIn('2027', rdf_warnings[0]['message'])

            # Never leaks ERP site_config secrets
            self.assertNotIn('SUPER_SECRET_DB_PASSWORD', out)
            self.assertNotIn('SUPER_SECRET_HMAC_KEY', out)

            # --fail-on-warn exits non-zero when expiring soon
            warn_code, _, _ = _run_cli([
                'audit',
                '--config', str(worker_path),
                '--as-of', '2026-12-15',
                '--warn-days', '30',
                '--fail-on-warn',
            ])
            self.assertEqual(warn_code, 1)

    def test_audit_expired_exits_nonzero_and_ok_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            worker_path = root / 'commerce-order.json'
            worker_path.write_text(json.dumps(_sample_worker_config()), encoding='utf-8')

            # Expired on 2027-01-01 (-1 days remaining)
            code_exp, out_exp, _ = _run_cli([
                'audit', '--config', str(worker_path), '--as-of', '2027-01-01',
            ])
            self.assertEqual(code_exp, 2)
            rep_exp = json.loads(out_exp)
            self.assertEqual(rep_exp['status'], 'expired')
            self.assertEqual(rep_exp['days_remaining'], -1)
            self.assertGreater(rep_exp['expired_count'], 0)

            # OK when > warn_days remaining (2026-11-01 -> 60 days remaining)
            code_ok, out_ok, _ = _run_cli([
                'audit', '--config', str(worker_path), '--as-of', '2026-11-01', '--warn-days', '30',
            ])
            self.assertEqual(code_ok, 0)
            rep_ok = json.loads(out_ok)
            self.assertEqual(rep_ok['status'], 'ok')
            self.assertEqual(rep_ok['days_remaining'], 60)

            # Disabled policy that is expired does NOT cause active failure
            cfg = _sample_worker_config(valid_from='2027-01-01', valid_through='2027-12-31')
            cfg['guided_decisions']['promotional_expense']['valid_from'] = '2026-01-01'
            cfg['guided_decisions']['promotional_expense']['valid_through'] = '2026-12-31'
            worker_path.write_text(json.dumps(cfg), encoding='utf-8')
            code_disabled, out_disabled, _ = _run_cli([
                'audit', '--config', str(worker_path), '--as-of', '2027-01-15',
            ])
            self.assertEqual(code_disabled, 0)
            rep_dis = json.loads(out_disabled)
            self.assertEqual(rep_dis['status'], 'ok')
            self.assertEqual(rep_dis['expired_count'], 0)

    def test_stage_renewal_refuses_in_place_and_missing_review_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'commerce-order.json'
            out = root / 'commerce-order-2027.json'
            original_text = json.dumps(_sample_worker_config(), indent=2)
            src.write_text(original_text, encoding='utf-8')

            # 1. Refuses in-place overwrite
            code, _, err = _run_cli([
                'stage-renewal',
                '--source', str(src),
                '--output', str(src),
                '--valid-from', '2027-01-01',
                '--valid-through', '2027-12-31',
                '--new-policy-id', 'rel-b-2027-v1',
                '--review-reference', 'REV-ANNUAL-2027',
                '--rdf-review-reference', 'REV-CO-RDF-2027',
            ])
            self.assertNotEqual(code, 0)
            self.assertIn('in-place', err)
            self.assertEqual(src.read_text(encoding='utf-8'), original_text)

            # 2. Refuses silent extension without review reference (blank/whitespace)
            code, _, err = _run_cli([
                'stage-renewal',
                '--source', str(src),
                '--output', str(out),
                '--valid-from', '2027-01-01',
                '--valid-through', '2027-12-31',
                '--new-policy-id', 'rel-b-2027-v1',
                '--review-reference', '   ',
                '--rdf-review-reference', 'REV-CO-RDF-2027',
            ])
            self.assertNotEqual(code, 0)
            self.assertIn('review-reference', err)
            self.assertFalse(out.exists())

            # 3. Refuses reusing existing policy_id
            code, _, err = _run_cli([
                'stage-renewal',
                '--source', str(src),
                '--output', str(out),
                '--valid-from', '2027-01-01',
                '--valid-through', '2027-12-31',
                '--new-policy-id', 'rel-b-2026-v1',
                '--review-reference', 'REV-ANNUAL-2027',
                '--rdf-review-reference', 'REV-CO-RDF-2027',
            ])
            self.assertNotEqual(code, 0)
            self.assertIn('policy_id', err)
            self.assertFalse(out.exists())

    def test_stage_renewal_refuses_cross_year_rdf_carryover_without_2027_review_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'commerce-order.json'
            out = root / 'commerce-order-2027.json'
            src.write_text(json.dumps(_sample_worker_config()), encoding='utf-8')

            # 1. Missing --rdf-review-reference across 2026 -> 2027 is refused
            code, _, err = _run_cli([
                'stage-renewal',
                '--source', str(src),
                '--output', str(out),
                '--valid-from', '2027-01-01',
                '--valid-through', '2027-12-31',
                '--new-policy-id', 'rel-b-2027-v1',
                '--review-reference', 'REV-ANNUAL-2027',
            ])
            self.assertNotEqual(code, 0)
            self.assertIn('rdf-review-reference', err)
            self.assertFalse(out.exists())

            # 2. Reusing the prior 2026 RDF review reference across 2026 -> 2027 is also refused
            code, _, err = _run_cli([
                'stage-renewal',
                '--source', str(src),
                '--output', str(out),
                '--valid-from', '2027-01-01',
                '--valid-through', '2027-12-31',
                '--new-policy-id', 'rel-b-2027-v1',
                '--review-reference', 'REV-ANNUAL-2027',
                '--rdf-review-reference', 'REV-CO-RDF-2026',
            ])
            self.assertNotEqual(code, 0)
            self.assertIn('prior retail_delivery_fee', err)
            self.assertFalse(out.exists())

            # 3. Same-year extension (2026 H1 -> 2026 H2) does NOT require --rdf-review-reference
            src_h1 = root / 'commerce-order-h1.json'
            out_h2 = root / 'commerce-order-h2.json'
            src_h1.write_text(json.dumps(_sample_worker_config(valid_from='2026-01-01', valid_through='2026-06-30')), encoding='utf-8')
            code_h2, out_json, err_h2 = _run_cli([
                'stage-renewal',
                '--source', str(src_h1),
                '--output', str(out_h2),
                '--valid-from', '2026-07-01',
                '--valid-through', '2026-12-31',
                '--new-policy-id', 'rel-b-2026-h2',
                '--review-reference', 'REV-2026-H2',
            ])
            self.assertEqual(code_h2, 0, err_h2)
            self.assertTrue(out_h2.is_file())
            self.assertEqual(stat.S_IMODE(out_h2.stat().st_mode), 0o600)

    def test_stage_renewal_produces_clean_0600_candidate_preserving_disabled_writers_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'commerce-order.json'
            out = root / 'commerce-order-2027.json'
            original = _sample_worker_config()
            src.write_text(json.dumps(original, indent=2), encoding='utf-8')

            code, stdout_text, stderr_text = _run_cli([
                'stage-renewal',
                '--source', str(src),
                '--output', str(out),
                '--valid-from', '2027-01-01',
                '--valid-through', '2027-12-31',
                '--new-policy-id', 'rel-b-2027-v1',
                '--review-reference', 'REV-ANNUAL-2027',
                '--rdf-review-reference', 'REV-CO-RDF-2027-CLOSE',
            ])
            self.assertEqual(code, 0, stderr_text)
            summary = json.loads(stdout_text)
            self.assertTrue(summary['staged'])
            self.assertEqual(summary['mode'], '0600')
            self.assertEqual(summary['new_policy_id'], 'rel-b-2027-v1')
            self.assertEqual(summary['review_reference'], 'REV-ANNUAL-2027')
            self.assertEqual(summary['rdf_review_reference'], 'REV-CO-RDF-2027-CLOSE')
            self.assertIn('channel_tax_policy_sha256', summary['policy_digests'])

            # Permissions are strictly 0600
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

            staged = json.loads(out.read_text(encoding='utf-8'))

            # Source file was never mutated
            self.assertEqual(json.loads(src.read_text(encoding='utf-8')), original)

            # Disabled writers remain disabled
            self.assertIs(staged['automation_enabled'], False)
            self.assertIs(staged['automatic_capture'], False)
            self.assertIs(staged['publication_enabled'], False)
            self.assertIs(staged['guided_decisions']['promotional_expense']['enabled'], False)

            # Policy IDs, tax_policy_id, validity dates, and review references updated cleanly
            tax = staged['channel_tax_policy']
            self.assertEqual(tax['policy_id'], 'rel-b-2027-v1')
            self.assertEqual(tax['valid_from'], '2027-01-01')
            self.assertEqual(tax['valid_through'], '2027-12-31')
            self.assertEqual(tax['review_reference'], 'REV-ANNUAL-2027')
            self.assertEqual(tax['co_gis']['rule']['valid_from'], '2027-01-01')
            self.assertEqual(tax['co_gis']['rule']['valid_through'], '2027-12-31')
            self.assertEqual(tax['co_gis']['rule']['retail_delivery_fee']['review_reference'], 'REV-CO-RDF-2027-CLOSE')
            self.assertEqual(tax['destinations']['addr_hash_1']['valid_through'], '2027-12-31')
            self.assertEqual(tax['destinations']['addr_hash_1']['retail_delivery_fee']['review_reference'], 'REV-CO-RDF-2027-CLOSE')
            self.assertEqual(tax['pickup']['local_pickup:1']['valid_through'], '2027-12-31')
            self.assertEqual(tax['pickup']['local_pickup:1']['retail_delivery_fee']['review_reference'], 'REV-CO-RDF-2027-CLOSE')

            routine = staged['routine_order_policy']
            self.assertEqual(routine['policy_id'], 'rel-b-2027-v1')
            self.assertEqual(routine['tax_policy_id'], 'rel-b-2027-v1')
            self.assertEqual(routine['valid_from'], '2027-01-01')
            self.assertEqual(routine['valid_through'], '2027-12-31')
            self.assertEqual(routine['review_reference'], 'REV-ANNUAL-2027')

            owner = staged['guided_decisions']['owner_distribution']
            self.assertEqual(owner['policy_id'], 'rel-b-2027-v1-owner_distribution')
            self.assertEqual(owner['valid_from'], '2027-01-01')
            self.assertEqual(owner['valid_through'], '2027-12-31')
            self.assertEqual(owner['review_reference'], 'REV-ANNUAL-2027')

            # Historical retained policy is completely untouched
            self.assertEqual(staged['channel_tax_policy_history'], original['channel_tax_policy_history'])

            # Auditing the staged 2027 config as of 2027-01-01 reports ok (364 days remaining)
            code_audit, out_audit, _ = _run_cli([
                'audit', '--config', str(out), '--as-of', '2027-01-01',
            ])
            self.assertEqual(code_audit, 0)
            rep = json.loads(out_audit)
            self.assertEqual(rep['status'], 'ok')
            self.assertEqual(rep['days_remaining'], 364)

    def test_stage_renewal_works_for_erp_site_config_without_enabling_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'site_config.json'
            out = root / 'site_config_2027.json'
            src.write_text(json.dumps(_sample_erp_site_config(), indent=2), encoding='utf-8')

            code, out_text, err_text = _run_cli([
                'stage-renewal',
                '--source', str(src),
                '--output', str(out),
                '--valid-from', '2027-01-01',
                '--valid-through', '2027-12-31',
                '--new-policy-id', 'rel-b-2027-v1',
                '--review-reference', 'REV-ERP-2027',
                '--rdf-review-reference', 'REV-CO-RDF-2027-CLOSE',
            ])
            self.assertEqual(code, 0, err_text)
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
            self.assertNotIn('SUPER_SECRET', out_text)

            staged = json.loads(out.read_text(encoding='utf-8'))
            self.assertIs(staged['commerce_order_integration_enabled'], False)
            self.assertEqual(staged['commerce_channel_tax_policy']['policy_id'], 'rel-b-2027-v1')
            self.assertEqual(staged['commerce_routine_order']['policy_id'], 'rel-b-2027-v1')
            self.assertEqual(staged['commerce_routine_order']['tax_policy_id'], 'rel-b-2027-v1')
            self.assertEqual(staged['commerce_routine_order']['valid_through'], '2027-12-31')
            self.assertEqual(
                staged['commerce_routine_order']['guided_decisions']['owner_distribution']['valid_through'],
                '2027-12-31',
            )
            self.assertEqual(
                staged['commerce_routine_order_history']['routine-2025']['valid_through'],
                '2025-12-31',
            )


if __name__ == '__main__':
    unittest.main()
