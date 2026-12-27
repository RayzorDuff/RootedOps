"""Regression tests for cash-order shipping method validation and activation."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))

import cash_orders  # noqa: E402
import deploy_commerce_release_b as deploy  # noqa: E402


def base_config(methods, *, enabled=True, cash_orders_enabled=True):
    return dict(
        enabled=True,
        mode='review',
        site_key='danks.store',
        automation_enabled=True,
        automatic_capture=True,
        woo_origin='https://dankmushrooms.net',
        cash_orders_enabled=cash_orders_enabled,
        channel_tax_policy=dict(enabled=True, policy_id='tax-policy-1', prepayment_required=True),
        routine_order_policy=dict(
            enabled=True,
            version=1,
            policy_id='routine-policy-1',
            tax_policy_id='tax-policy-1',
            cash=dict(
                enabled=enabled,
                review_reference='SYNTHETIC-CASH-REVIEW',
                deferred_methods=list(methods),
            ),
        ),
    )


class CashOrderMethodValidationTest(unittest.TestCase):
    def test_accepts_approved_pickup_and_hyphenated_local_delivery_methods(self):
        policy = cash_orders.load_policy(base_config(['pickup_location:0', 'szbd-shipping-method:5']))
        self.assertEqual(
            policy,
            dict(
                methods=frozenset({'pickup_location:0', 'szbd-shipping-method:5'}),
                policy_id='routine-policy-1',
            ),
        )

    def test_accepts_valid_method_identifier_boundaries_and_empty_allowlist(self):
        valid_cases = [
            [],
            ['pickup_location:0'],
            ['szbd-shipping-method:5'],
            ['szbd_local-delivery:12'],
            ['a:0'],
            ['a' * 64 + ':0'],
            ['szbd-shipping-method:1234567890'],
        ]
        for methods in valid_cases:
            with self.subTest(methods=methods):
                policy = cash_orders.load_policy(base_config(methods))
                self.assertEqual(policy['methods'], frozenset(methods))

    def test_rejects_malformed_shipping_method_identifiers(self):
        malformed = [
            '',
            'szbd-shipping-method',
            'pickup_location',
            'szbd-shipping-method:',
            ':5',
            '-szbd-shipping-method:5',
            '_pickup_location:0',
            'szbd-shipping-method-:5',
            'pickup_location_:0',
            'szbd--shipping-method:5',
            'pickup__location:0',
            'szbd-_shipping:5',
            'SZBD-shipping-method:5',
            '5szbd-shipping-method:5',
            'szbd-shipping-method:-5',
            'szbd-shipping-method:abc',
            'szbd-shipping-method:5:6',
            'szbd-shipping-method:*',
            'szbd-shipping-method:12345678901',
            'a' * 65 + ':0',
            'szbd-shipping-method:5 ',
            ' szbd-shipping-method:5',
            'szbd shipping method:5',
            'szbd-shipping-method:5\n',
            'szbd/shipping:5',
            'szbd.shipping:5',
            'szbd-shipping-method:\uff15',
            123,
            None,
        ]
        for bad in malformed:
            for enabled in (True, False):
                with self.subTest(bad=bad, enabled=enabled):
                    with self.assertRaisesRegex(ValueError, 'deferred_methods'):
                        cash_orders.load_policy(base_config(['pickup_location:0', bad], enabled=enabled))

    def test_exact_allowlisting_and_unpaid_parcel_prohibition(self):
        policy = cash_orders.load_policy(base_config(['pickup_location:0', 'szbd-shipping-method:5']))
        mp = type('FakeMP', (), {'erp_site': 'erp.example.test'})()
        key = ('woocommerce', 'danks.store', '9001')
        ledger = dict(sales_order='SO-9001')

        for approved in ('pickup_location:0', 'szbd-shipping-method:5'):
            with self.subTest(approved=approved):
                event = dict(status='processing', channel_tax_evidence=dict(shipping_method=approved))
                with patch.object(cash_orders, 'call', return_value='deferred') as defer:
                    outcome = cash_orders.admit(mp, key, event, ledger, policy)
                self.assertEqual(outcome, 'cash_deferred')
                defer.assert_called_once_with(
                    mp,
                    'mp_commerce_defer_cash',
                    dict(
                        site_key='danks.store',
                        external_order_id='9001',
                        shipping_method=approved,
                        policy_id='routine-policy-1',
                        erp_site='erp.example.test',
                        sales_order='SO-9001',
                    ),
                )

        # Exact instance match only; parcel methods and other instances never defer unpaid preparation.
        unapproved = (
            'szbd-shipping-method:6',
            'szbd-shipping-method',
            'pickup_location:1',
            'pickup_location',
            'flat_rate:17',
            'free_shipping:3',
            'usps:1',
            'ups-ground:2',
        )
        for method in unapproved:
            with self.subTest(unapproved=method):
                event = dict(status='processing', channel_tax_evidence=dict(shipping_method=method))
                with patch.object(cash_orders, 'call') as defer:
                    outcome = cash_orders.admit(mp, key, event, ledger, policy)
                self.assertEqual(outcome, 'awaiting_cash_receipt')
                defer.assert_not_called()

        # Non-processing status stays held even for an approved method.
        for status in ('pending', 'on-hold', 'cancelled'):
            with self.subTest(status=status):
                event = dict(status=status, channel_tax_evidence=dict(shipping_method='szbd-shipping-method:5'))
                with patch.object(cash_orders, 'call') as defer:
                    outcome = cash_orders.admit(mp, key, event, ledger, policy)
                self.assertEqual(outcome, 'awaiting_cash_receipt')
                defer.assert_not_called()

        # Already accounted payment never re-defers.
        event = dict(status='processing', channel_tax_evidence=dict(shipping_method='szbd-shipping-method:5'))
        with patch.object(cash_orders, 'call') as defer:
            outcome = cash_orders.admit(mp, key, event, dict(ledger, payment_entry='PE-9001'), policy)
        self.assertEqual(outcome, 'cash_accounted')
        defer.assert_not_called()

    def test_admission_activation_accepts_both_approved_methods_and_rejects_malformed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run_dir = root / 'run'
            etc_dir = root / 'etc'
            run_dir.mkdir(mode=0o700)
            etc_dir.mkdir(mode=0o700)

            worker_env = run_dir / 'commerce-order-worker.env'
            worker_env.write_text(
                'COMMERCE_CASH_EVIDENCE_KEY=' + ('a' * 40) + '\n'
                'COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY=' + ('b' * 40) + '\n'
                'WOO_MP_AUTHORIZATION=Basic c3ludGhldGljOnN5bnRoZXRpYw==\n'
            )
            worker_env.chmod(0o600)

            credential = run_dir / 'commerce-order.json'
            marker = run_dir / 'commerce-order-worker-authorized'

            for bad_methods in (
                ['pickup_location:0', 'szbd-shipping-method:'],
                ['-szbd-shipping-method:5'],
                ['szbd-shipping-method:*'],
            ):
                with self.subTest(bad_methods=bad_methods):
                    credential.write_text(json.dumps(base_config(bad_methods)))
                    credential.chmod(0o600)
                    with self.assertRaisesRegex(ValueError, 'deferred_methods'):
                        deploy.activate_component(
                            'admission', run_dir, credential, deploy.sha256_file(credential), etc_dir=etc_dir
                        )
                    self.assertFalse(marker.exists())

            # Valid activation with both approved production methods succeeds.
            credential.write_text(json.dumps(base_config(['pickup_location:0', 'szbd-shipping-method:5'])))
            credential.chmod(0o600)
            sha = deploy.sha256_file(credential)
            result = deploy.activate_component('admission', run_dir, credential, sha, etc_dir=etc_dir)
            self.assertEqual(result['markers'], ['commerce-order-worker-authorized'])
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_text().strip(), f'admission:{sha}')


class CashPostingFailureTest(unittest.TestCase):
    """What the worker records about a refusal, and that it never records exception text."""

    def refusal(self, **changes):
        from customer_signals import ERPRequestError
        return ERPRequestError(**dict(dict(endpoint='rootedops_commerce.routine_cash.post_receipt', operation='post_receipt',
                                           status=403, classification='permission', correlation='c', retryable=False), **changes))

    def test_codes_name_the_missing_permission_and_fit_the_ledger(self):
        long = 'Commerce External Receipt:create'
        for error, step, code in (
                (self.refusal(missing=['Sales Invoice:submit']), 'erp', 'erp:permission:sales_invoice:submit'),
                (self.refusal(missing=[long]), 'erp', 'erp:permission:commerce_external_receipt:create'),
                (self.refusal(), 'erp', 'erp:permission'),
                (ValueError('synthetic customer text'), 'erp', 'erp_error'),
                (ValueError('synthetic'), 'woo', 'woo_error')):
            with self.subTest(code):
                self.assertEqual(cash_orders.error_code(error, step), code)
                self.assertRegex(code, r'^[a-z][a-z0-9_:]{2,79}$')

    def test_transport_reads_only_well_formed_permission_names(self):
        import subprocess
        import customer_signals
        body = json.dumps(dict(exc_type='PermissionError', missing_permissions=[
            'Sales Invoice:submit', 'x' * 200, '<script>:read', 7, 'Payment Entry:write']))
        with patch.object(customer_signals.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, body + '\n403', '')):
            with self.assertRaises(customer_signals.ERPRequestError) as caught:
                customer_signals.request_erp_customer(
                    'https://erp.example.test/api/method/rootedops_commerce.routine_cash.post_receipt', 'token synthetic', 'POST', {})
        self.assertEqual(caught.exception.missing, ('Sales Invoice:submit', 'Payment Entry:write'))
        self.assertFalse(caught.exception.retryable)
        self.assertIn('missing=Sales Invoice:submit,Payment Entry:write', str(caught.exception))

    def test_resume_names_the_order_and_never_an_amount(self):
        with patch.object(cash_orders, 'call', return_value=dict(ok=True)) as call:
            cash_orders.resume('mp', 'danks.store', '9001', 'operator@example.test', 'Permission repaired')
        call.assert_called_once_with('mp', 'mp_commerce_cash_resume', dict(
            site_key='danks.store', external_order_id='9001', operator='operator@example.test', reason='Permission repaired'))


if __name__ == '__main__':
    unittest.main()
