import sys
from pathlib import Path
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'erpnext/apps/rootedops_commerce'))
from rootedops_commerce.native_pricing import item_rows


class NativePricingTests(TestCase):
    def test_allocates_gross_and_net_cents_without_changing_units(self):
        event = dict(payment_processor='clover',
                     lines=[dict(line_id='1', erp_item_code='ITEM', quantity=3)],
                     commercial=dict(line_subtotals={'1': '29.87'},
                                     line_totals={'1': '10.00'}, shipping='2.00'))
        draft = dict(items=[dict(item_code='SHIP', qty=1, rate='2.00')])
        self.assertEqual(item_rows(draft, event), [
            dict(item_code='ITEM', qty=1, price_list_rate='9.96', rate='3.34',
                 discount_amount='6.62', discount_percentage=0),
            dict(item_code='ITEM', qty=1, price_list_rate='9.96', rate='3.33',
                 discount_amount='6.63', discount_percentage=0),
            dict(item_code='ITEM', qty=1, price_list_rate='9.95', rate='3.33',
                 discount_amount='6.62', discount_percentage=0),
            dict(item_code='SHIP', qty=1, price_list_rate='2.00', rate='2.00', discount_amount='0.00'),
        ])
