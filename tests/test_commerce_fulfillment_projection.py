from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
import sys

from test_commerce_order_pilot import SITE
from shipment_reconciliation import reconcile_shipment


class FulfillmentProjection(unittest.TestCase):
    def test_retry_after_timeout_uses_same_committed_movement(self):
        db = MagicMock()
        inventory = MagicMock()
        inventory.connect.return_value.__enter__.return_value = db
        db.execute.return_value.fetchall.return_value = [('SO', '3', 'ITEM', 1)]
        erp = SimpleNamespace(base='https://erp-test.danks.store', authorization='test', request=Mock())
        erp.request.side_effect = [TimeoutError(), {'message': {'status': 'partial'}}]
        args = inventory, erp, ('woocommerce', SITE, '10'), 'movement-fixture', 'x' * 32
        with self.assertRaises(TimeoutError):
            reconcile_shipment(*args)
        self.assertEqual(reconcile_shipment(*args), {'status': 'partial'})
        self.assertEqual(erp.request.call_args_list[0], erp.request.call_args_list[1])

    def test_erp_quantity_is_per_line_and_cannot_exceed_plan(self):
        fake = SimpleNamespace(whitelist=lambda **_: lambda f: f)
        with patch.dict(sys.modules, {'frappe': fake}):
            from rootedops_commerce.fulfillment import add_quantities
        plan = {'3': {'item_code': 'ITEM', 'quantity': 2}}
        rows = [{'line_id': '3', 'item_code': 'ITEM', 'quantity': 1}]
        partial = add_quantities(plan, {}, rows)
        self.assertEqual(partial, {'3': 1})
        self.assertEqual(add_quantities(plan, partial, rows), {'3': 2})
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            add_quantities(plan, {'3': 2}, rows)

    def test_production_assignment_without_handover_cannot_be_projected(self):
        inventory = MagicMock()
        db = inventory.connect.return_value.__enter__.return_value
        db.execute.return_value.fetchone.return_value = None
        erp = SimpleNamespace(base='https://erp.danks.store', authorization='fixture', request=Mock())
        args = inventory, erp, ('woocommerce', 'danks.store', '10'), 'fixture', 'x' * 32
        with self.assertRaisesRegex(ValueError, 'not queued'):
            reconcile_shipment(*args, production=True)
        erp.request.assert_not_called()
        self.assertIn("target='erp'", db.execute.call_args.args[0])
        db.execute.return_value.fetchone.return_value = (1,)
        db.execute.return_value.fetchall.return_value = [('SO', '1', 'ITEM', 1)]
        erp.request.return_value = {'message': {'status': 'fulfilled'}}
        self.assertEqual(reconcile_shipment(*args, production=True)['status'], 'fulfilled')

    def test_isolated_shipment_matches_the_recorded_erp_site_not_the_host_name(self):
        import isolated_target
        target = isolated_target.Destination(**dict(vars(isolated_target.PRODUCTION), name='isolated:c5',
                                                    erp_origin='https://erp.c5.test', erp_site='erp-test.example'))
        db = MagicMock()
        db.connect.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = [('SO', '1', 'ITEM', 1)]
        erp = MagicMock(base='https://erp.c5.test', destination=target)
        reconcile_shipment(db, erp, ('woocommerce', 'danks.store', '43'), 'ref', 's' * 32, production=True)
        query = db.connect.return_value.__enter__.return_value.execute.call_args
        self.assertEqual(query[0][1][-1], 'erp-test.example')
