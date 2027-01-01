"""Regression tests for ERPNext persistent image promotion and evidence-driven Ecwid retirement audit."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))


class EcwidRetirementAndPersistentImageTests(unittest.TestCase):
    def test_persistent_image_scripts_syntax_overlay_and_tag_validation(self):
        for rel in ('scripts/erpnext_image_candidate.sh', 'scripts/erpnext_promote_persistent_image.sh'):
            script = ROOT / rel
            res = subprocess.run(['bash', '-n', str(script)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

        overlay = (ROOT / 'docker' / 'erpnext-apps-overlay.Dockerfile').read_text()
        self.assertIn('ARG BASE_IMAGE=rootedops-erpnext:version-16', overlay)
        self.assertIn('apps/rootedops_commerce', overlay)
        self.assertIn('apps/rootedops_payroll', overlay)
        self.assertNotIn('fetch-frappe-app.sh', overlay)

        promote = ROOT / 'scripts' / 'erpnext_promote_persistent_image.sh'
        bad = subprocess.run(
            ['bash', str(promote), '--candidate', 'rootedops-erpnext:version-16', '--dry-run'],
            capture_output=True, text=True,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('review-*', bad.stderr)

    def test_preparation_phase_does_not_require_premature_ecwid_writer_shutdown(self):
        import commerce_ecwid_retirement_audit as audit

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / '.env'
            env_file.write_text('MP_SYNC_ECWID_ENABLED=true\n')

            mp_repo = root / 'mp'
            wf_dir = mp_repo / 'n8n' / 'workflows'
            wf_dir.mkdir(parents=True)
            (wf_dir / 'Ecwid Order Updated.json').write_text(
                json.dumps({'active': True, 'nodes': [{'url': 'https://app.ecwid.com/api/v3'}]})
            )

            clover = root / 'clover.json'
            clover.write_text(json.dumps({
                'merchant_id': 'M-123',
                'confirmed_at': '2026-12-16T00:00:00Z',
                'written_confirmation_reference': 'CLOVER-TICKET-999',
                'ecwid_only_cancellation_confirmed': True,
                'woo_gateway_retained': True,
                'pos_retained': True,
                'refunds_and_voids_retained': True,
                'settlements_unaffected': True,
            }))
            feeds = root / 'feeds.json'
            feeds.write_text(json.dumps({
                'google_offer_count': 24,
                'meta_item_count': 24,
                'validation_errors': [],
                'legacy_parity_verified': True,
                'external_console_cutover_verified': True,
            }))
            history = root / 'history.json'
            history.write_text(json.dumps({
                'reconciled_order_count': 120,
                'unresolved_items': [],
                'duplicate_postings': 0,
                'accounting_signoff_reference': 'ACCT-2026-SIGNOFF',
            }))
            customers = root / 'customers.json'
            customers.write_text(json.dumps({
                'my_account_accessible': True,
                'https_password_reset_verified': True,
                'login_verified': True,
                'historical_orders_visible': True,
                'no_cross_customer_disclosure': True,
                'tested_at': '2026-12-16T00:00:00Z',
            }))
            fulfill = root / 'fulfill.json'
            fulfill.write_text(json.dumps({
                'accepted_orders': [
                    {
                        'order_id': '247',
                        'physical_assigned': True,
                        'postage_or_delivery_completed': True,
                        'tracking_or_handover_verified': True,
                        'customer_email_verified': True,
                    },
                ],
            }))
            recovery = root / 'recovery.json'
            recovery.write_text(json.dumps({
                'source_revision': 'bb1e7437aaab05c5c4b46763bf72f86c54c776f4',
                'persistent_erp_image_promoted': True,
                'zero_mount_imports_verified': True,
                'isolated_recreate_migrate_verified': True,
                'native_commerce_tests_passed': True,
            }))

            # Preparation phase is READY even while Ecwid writers remain active!
            prep = audit.evaluate_gates(
                phase='preparation',
                env_path=env_file,
                mp_repo=mp_repo,
                feed_parity_report=feeds,
                history_reconcile_report=history,
                customer_acceptance_report=customers,
                clover_confirmation=clover,
                fulfillment_acceptance_report=fulfill,
                deployment_recovery_report=recovery,
            )
            self.assertTrue(prep['ready'], prep)
            self.assertEqual(prep['decision'], 'READY')
            self.assertIn('ecwid_writer_flag_disabled', prep['cutover_pending'])
            self.assertIn('n8n_ecwid_writers_inactive', prep['cutover_pending'])

            # Cutover phase blocks until writers are disabled, archive checksums match, and 0 open orders exist
            cutover_blocked = audit.evaluate_gates(
                phase='cutover',
                env_path=env_file,
                mp_repo=mp_repo,
                feed_parity_report=feeds,
                history_reconcile_report=history,
                customer_acceptance_report=customers,
                clover_confirmation=clover,
                fulfillment_acceptance_report=fulfill,
                deployment_recovery_report=recovery,
            )
            self.assertFalse(cutover_blocked['ready'])
            self.assertIn('ecwid_writer_flag_disabled', cutover_blocked['blockers'])
            self.assertIn('n8n_ecwid_writers_inactive', cutover_blocked['blockers'])
            self.assertIn('final_ecwid_archive_verified', cutover_blocked['blockers'])
            self.assertIn('open_ecwid_orders_closed', cutover_blocked['blockers'])

            # Provide valid archive with 1 open Ecwid order -> open_ecwid_orders_closed STILL blocks!
            arch = root / 'archive'
            arch.mkdir()
            def write_archive(orders_payload):
                sums = []
                meta = dict(complete=True, destination='private', provenance='fixture',
                            captured_at='2025-01-01T00:00:00Z')
                count = len(orders_payload)
                files = {
                    'runtime-workflows.json': json.dumps(dict(meta, source='n8n-runtime', total=2,
                        items=[dict(instance='test', id=i, active=False, role='ecwid_writer')
                               for i in ('a', 'b')])).encode(),
                    'ecwid-orders.json': json.dumps(dict(meta, total=count, next=None, items=orders_payload,
                        pages=[dict(offset=0, count=count, total=count)])).encode(),
                    'ecwid-products.json': b'[]',
                    'ecwid-customers.json': b'[]',
                }
                for name, raw in files.items():
                    (arch / name).write_bytes(raw)
                    sums.append(f'{hashlib.sha256(raw).hexdigest()}  {name}')
                (arch / 'SHA256SUMS').write_text('\n'.join(sums) + '\n')

            env_file.write_text('MP_SYNC_ECWID_ENABLED=false\n')
            (wf_dir / 'Ecwid Order Updated.json').write_text(
                json.dumps({'active': False, 'nodes': [{'url': 'https://app.ecwid.com/api/v3'}]})
            )
            write_archive([{'orderNumber': 'EC-101', 'paymentStatus': 'PAID', 'fulfillmentStatus': 'PROCESSING'}])
            with_open = audit.evaluate_gates(
                phase='cutover',
                env_path=env_file, mp_repo=mp_repo, archive_dir=arch,
                feed_parity_report=feeds, history_reconcile_report=history,
                customer_acceptance_report=customers, clover_confirmation=clover,
                fulfillment_acceptance_report=fulfill, deployment_recovery_report=recovery,
            )
            self.assertFalse(with_open['ready'])
            self.assertEqual(with_open['blockers'], ['open_ecwid_orders_closed'])

            # Close the open order -> cutover READY!
            write_archive([{'orderNumber': 'EC-101', 'paymentStatus': 'PAID', 'fulfillmentStatus': 'DELIVERED'}])
            cutover_ok = audit.evaluate_gates(
                phase='cutover',
                env_path=env_file, mp_repo=mp_repo, archive_dir=arch,
                feed_parity_report=feeds, history_reconcile_report=history,
                customer_acceptance_report=customers, clover_confirmation=clover,
                fulfillment_acceptance_report=fulfill, deployment_recovery_report=recovery,
            )
            self.assertTrue(cutover_ok['ready'], cutover_ok)
            self.assertEqual(cutover_ok['decision'], 'READY')
            runtime = arch / 'runtime-workflows.json'
            capture = json.loads(runtime.read_text())
            capture['items'][1]['active'] = True
            runtime.write_text(json.dumps(capture))
            self.assertFalse(audit.inspect_n8n_ecwid_workflows(arch)['ok'])
            for records in [[None], [{}], [dict(id=1, paymentStatus='PAID', fulfillmentStatus='UNKNOWN')]]:
                write_archive(records)
                self.assertFalse(audit.inspect_open_ecwid_orders(arch)['ok'])
            for raw in ['{}', '[]', '{"items": []}']:
                (arch / 'ecwid-orders.json').write_text(raw)
                self.assertFalse(audit.inspect_open_ecwid_orders(arch)['ok'])

    def test_owner_may_accept_clover_risk_without_claiming_provider_verification(self):
        import commerce_ecwid_retirement_audit as audit
        record = dict(disposition='owner_risk_accepted', unverified_continuity_risk_accepted=True,
                      cancel_ecwid_subscription_only=True, clover_merchant_processing_retained=True,
                      archive_before_cancellation=True, verify_woo_payments_after_cancellation=True,
                      authorized_by='owner', authorized_at='2026-01-02T00:00:00Z', reference='R-1')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'acceptance.json'

            def evaluate(value, **kwargs):
                path.write_text(json.dumps(value))
                result = audit.evaluate_gates(clover_risk_acceptance=path, **kwargs)
                gate = next(g for g in result['gates'] if g['gate'] == 'clover_continuity_dispositioned')
                return result, gate

            result, gate = evaluate(record)
            self.assertTrue(gate['ok'])
            self.assertEqual((gate['detail']['status'], gate['detail']['provider_verified']),
                             ('owner_risk_accepted', False))
            self.assertEqual(result['accepted_risks'], ['clover_continuity_not_provider_verified'])
            self.assertEqual(gate['detail']['required_after_cancellation'], ['woo_payment_processing_verified'])
            # Acceptance satisfies this gate alone; the archive and the other safeguards still block.
            cutover, _ = evaluate(record, phase='cutover')
            self.assertFalse(cutover['ready'])
            self.assertIn('final_ecwid_archive_verified', cutover['blockers'])
            self.assertIn('historical_accounting_reconciled', cutover['blockers'])

            rejected = [dict(record, **{key: False}) for key in audit.CLOVER_ACCEPTANCE_COMMITMENTS]
            rejected += [dict(record, reference=''), dict(record, authorized_by=None),
                         dict(record, authorized_at='2026-01-02'), dict(record, authorized_at='2999-01-01T00:00:00Z'),
                         dict(record, disposition='confirmed'), dict(record, woo_gateway_retained=True),
                         dict(record, written_confirmation_reference='CLAIMED')]
            for value in rejected:
                result, gate = evaluate(value)
                self.assertFalse(gate['ok'], value)
                self.assertFalse(gate['detail']['provider_verified'])
                self.assertEqual(result['accepted_risks'], [])

            confirmation = Path(tmp) / 'confirmation.json'
            confirmation.write_text(json.dumps(dict(
                {key: True for key in audit.CLOVER_REQUIRED_CONFIRMATIONS}, merchant_id='M-1',
                confirmed_at='2026-01-02T00:00:00Z', written_confirmation_reference='T-1')))
            result, gate = evaluate(record, clover_confirmation=confirmation)
            self.assertEqual((gate['detail']['status'], gate['detail']['provider_verified']),
                             ('provider_confirmed', True))
            self.assertEqual(result['accepted_risks'], [])


if __name__ == '__main__':
    unittest.main()
