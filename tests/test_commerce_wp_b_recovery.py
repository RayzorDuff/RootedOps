"""Work Package B regression tests: operator requeue RPC, policy diagnostics, and invoice date alignment."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
sys.path.insert(0, str(ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'))


class WorkPackageBRecoveryTests(unittest.TestCase):
    def test_inbox_requeue_uses_least_privileged_security_definer_rpc(self):
        sql = (ROOT / 'integrations' / 'commerce' / 'inbox.sql').read_text()
        self.assertIn('CREATE OR REPLACE FUNCTION public.commerce_operator_requeue_delivery(', sql)
        self.assertIn('SECURITY DEFINER SET search_path = pg_catalog, pg_temp', sql)
        self.assertIn('REVOKE ALL ON FUNCTION public.commerce_operator_requeue_delivery(text, text, text, text, text) FROM PUBLIC;', sql)

        schema_py = (ROOT / 'scripts' / 'commerce_inbox_schema.py').read_text()
        self.assertIn('GRANT EXECUTE ON FUNCTION public.commerce_operator_requeue_delivery(text, text, text, text, text) TO {role};', schema_py)

        import inbox as inbox_mod
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True,)
        box = inbox_mod.Inbox('postgresql://reader@127.0.0.1/commerce_test')
        with patch.object(box, 'connect') as conn:
            conn.return_value.__enter__.return_value = db
            self.assertTrue(box.requeue_held_order(('woocommerce', 'danks.store', '247'), 'e' * 64))
            self.assertTrue(box.requeue_routine_finance(('woocommerce', 'danks.store', '247'), 'e' * 64))
        self.assertIn('commerce_operator_requeue_delivery', db.execute.call_args_list[0].args[0])
        self.assertIn('held_order', db.execute.call_args_list[0].args[0])
        self.assertIn('routine_finance', db.execute.call_args_list[1].args[0])

    def test_misnamed_routine_policy_key_and_missing_validity_dates_fail_with_clear_error(self):
        with patch.dict(sys.modules, {'frappe': SimpleNamespace(whitelist=lambda **_: lambda f: f)}):
            from rootedops_commerce import routine_order

        fake_frappe = MagicMock()
        fake_frappe.local.site = 'erp.danks.store'
        fake_frappe.conf = {'commerce_routine_order_policy': {'enabled': True}}
        with patch.object(routine_order, 'frappe', fake_frappe):
            with self.assertRaisesRegex(ValueError, "Misnamed ERPNext site_config key 'commerce_routine_order_policy'"):
                routine_order.policy_for('danks.store')

        # Missing valid_from / valid_through fails explicitly instead of KeyError
        fake_frappe.conf = {
            'commerce_routine_order': {
                'version': 1, 'enabled': True, 'policy_id': 'ordinary-1',
                'site_key': 'danks.store', 'erp_site': 'erp.danks.store',
            },
        }
        with patch.object(routine_order, 'frappe', fake_frappe):
            with self.assertRaisesRegex(ValueError, 'valid ISO valid_from and valid_through dates'):
                routine_order.policy_for('danks.store')

        # Malformed non-dict config fails cleanly with ValueError, not AttributeError
        fake_frappe.conf = {'commerce_routine_order': 'invalid'}
        with patch.object(routine_order, 'frappe', fake_frappe):
            with self.assertRaises(ValueError):
                routine_order.policy_for('danks.store')

    def test_align_invoice_dates_covers_posting_due_and_payment_schedule(self):
        with patch.dict(sys.modules, {'frappe': SimpleNamespace(whitelist=lambda **_: lambda f: f)}):
            from rootedops_commerce import routine_order

        t1 = SimpleNamespace(due_date='2026-12-15')
        t2 = SimpleNamespace(due_date='2026-12-15')
        inv = SimpleNamespace(
            posting_date='2026-12-15',
            due_date='2026-12-15',
            set_posting_time=0,
            get=lambda k, d=None: [t1, t2] if k == 'payment_schedule' else d,
        )
        routine_order.align_invoice_dates(inv, '2026-12-16')
        self.assertEqual(inv.posting_date, '2026-12-16')
        self.assertEqual(inv.due_date, '2026-12-16')
        self.assertEqual(inv.set_posting_time, 1)
        self.assertEqual([t1.due_date, t2.due_date], ['2026-12-16', '2026-12-16'])

    def test_all_erp_invoice_creators_call_align_invoice_dates(self):
        for rel in (
            'erpnext/apps/rootedops_commerce/rootedops_commerce/clover_payment.py',
            'erpnext/apps/rootedops_commerce/rootedops_commerce/zero_balance.py',
            'erpnext/apps/rootedops_commerce/rootedops_commerce/cash_payment.py',
            'erpnext/apps/rootedops_commerce/rootedops_commerce/history_drafts.py',
        ):
            src = (ROOT / rel).read_text()
            self.assertIn('align_invoice_dates(', src, rel)

    def test_sanitized_erp_diagnostics_classifies_retryable_vs_validation_with_correlation(self):
        with patch.dict(sys.modules, {'frappe': SimpleNamespace(whitelist=lambda **_: lambda f: f)}):
            from rootedops_commerce import diagnostics

        class FakeResponse:
            def __init__(self, body, status=200, mimetype=None, headers=None):
                self.body = body
                self.status = status
                self.headers = headers or {}

        fake_frappe = MagicMock()
        fake_frappe.local.request = object()
        fake_frappe.get_request_header.return_value = 'a' * 32

        @diagnostics.commerce_rpc
        def failing_validation():
            raise ValueError('sensitive secret must not leak')

        @diagnostics.commerce_rpc
        def failing_transient():
            raise RuntimeError('db timeout')

        with patch.dict(sys.modules, {'werkzeug': SimpleNamespace(), 'werkzeug.wrappers': SimpleNamespace(Response=FakeResponse)}):
            with patch.object(diagnostics, 'frappe', fake_frappe):
                r_val = failing_validation()
                r_tmp = failing_transient()

        p_val = json.loads(r_val.body)
        self.assertEqual(p_val['status'], 422)
        self.assertFalse(p_val['retryable'])
        self.assertEqual(p_val['error_category'], 'validation')
        self.assertEqual(p_val['correlation'], 'a' * 32)
        self.assertNotIn('sensitive secret', r_val.body)

        p_tmp = json.loads(r_tmp.body)
        self.assertEqual(p_tmp['status'], 500)
        self.assertTrue(p_tmp['retryable'])
        self.assertEqual(p_tmp['error_category'], 'transient')


if __name__ == '__main__':
    unittest.main()
