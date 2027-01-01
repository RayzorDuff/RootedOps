import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations' / 'commerce'))
import production_order  # noqa: E402


def policies(**overrides):
    config = dict(
        mode='review', enabled=True, not_before_gmt='2026-12-12T00:00:00', automation_enabled=True,
        automatic_capture=True, draft_policy={},
        routine_order_policy=dict(enabled=True, version=1, policy_id='routine-1', tax_policy_id='tax-1',
                                  merchant_id='M', posting_date_basis='same_utc_checkout_and_paid_day'),
        channel_tax_policy=dict(enabled=True, policy_id='tax-1'))
    config.update(overrides)
    return config


class CycleGateTests(unittest.TestCase):
    def untouched(self, config, error):
        inbox, mp = MagicMock(), MagicMock()
        with self.assertRaisesRegex(ValueError, error):
            production_order.cycle(inbox, mp, config)
        self.assertEqual(inbox.mock_calls, [])
        self.assertEqual(mp.mock_calls, [])

    def test_disabled_or_wrong_mode_fails_before_any_work(self):
        self.untouched(policies(automation_enabled=False), 'Enable the reviewed')
        self.untouched(policies(automation_enabled=None), 'Enable the reviewed')
        self.untouched(policies(mode='pilot'), 'Enable the reviewed')

    def test_routine_policy_mismatches_fail_closed_before_any_work(self):
        base = policies()
        cases = [
            policies(automatic_capture=False),
            policies(channel_tax_policy=dict(enabled=False, policy_id='tax-1')),
            policies(channel_tax_policy=dict(enabled=True, policy_id='other')),
            policies(routine_order_policy=dict(base['routine_order_policy'], version=2)),
            policies(routine_order_policy=dict(base['routine_order_policy'], policy_id='')),
            policies(routine_order_policy=dict(base['routine_order_policy'], posting_date_basis='any')),
            policies(cash_accounting_config='/private/cash.json'),
        ]
        for config in cases:
            self.untouched(config, 'Explicit checkout tax and routine financial policy required')

    def test_zero_tax_fixture_is_refused_for_routine_admission(self):
        config = policies(draft_policy=dict(allow_zero_tax_fixture=True))
        self.untouched(config, 'requires channel tax evidence')



class ShipmentDeliveryTests(unittest.TestCase):
    def run_main(self, command, failure=None, **flags):
        config = policies(inbox_database='inbox', mp_database='mp', **flags)
        env = dict(COMMERCE_LIVE_INBOX_DSN='x', COMMERCE_LIVE_MP_DSN='x', ERP_AUTHORIZATION='token a:b',
                   COMMERCE_PRODUCTION_ORDER_PILOT='1')
        out = io.StringIO()
        with tempfile.NamedTemporaryFile('w', suffix='.json') as handle, patch.dict(os.environ, env), \
                patch.object(sys, 'argv', ['production_order.py', command, '--config', handle.name]), \
                patch.object(production_order, 'connector'), patch.object(production_order, 'cycle', return_value=[], side_effect=failure), \
                patch.object(production_order, 'publish', return_value='stock and shipments') as publish, \
                patch.object(production_order, 'deliver_dispatches', return_value=['sent']) as deliver, \
                patch('sys.stdout', out), patch('sys.stderr', io.StringIO()):
            json.dump(config, handle)
            handle.flush()
            try:
                production_order.main()
            finally:
                self.printed, self.delivered = out.getvalue(), deliver.call_count
        return json.loads(out.getvalue()), publish.call_count, deliver.call_count

    def test_shipment_delivery_does_not_publish_stock(self):
        self.assertEqual(self.run_main('cycle'), ({'orders': []}, 0, 0))
        self.assertEqual(self.run_main('cycle', shipment_delivery_enabled=True), ({'orders': [], 'shipments': ['sent']}, 0, 1))
        self.assertEqual(self.run_main('deliver-shipments', shipment_delivery_enabled=True), ({'shipments': ['sent']}, 0, 1))
        self.assertEqual(self.run_main('cycle', publication_enabled=True),
                         ({'orders': [], 'publication': 'stock and shipments'}, 1, 0))
        with self.assertRaises(SystemExit):
            self.run_main('deliver-shipments')

    def test_committed_shipments_do_not_wait_for_a_failed_admission(self):
        with self.assertRaisesRegex(RuntimeError, 'admission'):
            self.run_main('cycle', failure=RuntimeError('admission'), shipment_delivery_enabled=True)
        self.assertEqual((json.loads(self.printed), self.delivered), ({'orders': 'failed', 'shipments': ['sent']}, 1))
        with self.assertRaisesRegex(RuntimeError, 'admission'):
            self.run_main('cycle', failure=RuntimeError('admission'))
        self.assertEqual((self.printed, self.delivered), ('', 0))


if __name__ == '__main__':
    unittest.main()


class OperatorBindTests(unittest.TestCase):
    def test_bind_is_loopback_or_explicit_private_only(self):
        self.assertEqual(production_order.operator_bind(None), '127.0.0.1')
        self.assertEqual(production_order.operator_bind('172.17.0.1'), '172.17.0.1')
        self.assertEqual(production_order.operator_bind('10.0.0.5'), '10.0.0.5')
        for bad in ('0.0.0.0', '::', '8.8.8.8', 'example.com'):
            with self.assertRaises(ValueError):
                production_order.operator_bind(bad)
