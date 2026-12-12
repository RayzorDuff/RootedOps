import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from catalog_mapping import confirm_stock
from inbox import PostgresInventory, OrderReview


class MappingFences(unittest.TestCase):
    def test_materialized_order_and_existing_hold(self):
        db = MagicMock()
        mp = PostgresInventory(MagicMock(), production=True)
        mp.catalog_config = dict(catalog_mode='dynamic_reviewed')
        event = dict(provider='woocommerce', site_key='danks.store', external_order_id='12',
                     catalog_revision='before', lines=[dict(ecommerce_id=86)], line_sources={})
        db.execute.return_value.fetchone.side_effect = [
            None, (dict(cohort_revision='after'),), (event,), (event,)]
        with self.assertRaises(OrderReview):
            mp.verify_admission(db, event)
        mp.verify_admission(db, event)
        with self.assertRaises(OrderReview):
            mp.verify_admission(db, dict(event, lines=[]))

    def test_incomplete_wrong_duplicate_or_positive_disable_cannot_ack(self):
        mp = MagicMock()
        mapping = dict(woo_id=20, ecommerce_id=86, sku='A', revision=3)
        snapshot = dict(revision=4, products=[])
        row = dict(woo_id=20, sku='A', quantity=0, woo_status='publish')
        for rows in ([], [row, row], [dict(row, quantity=1)], [dict(row, sku='B')]):
            with self.assertRaises(ValueError):
                confirm_stock(mp, 'danks.store', snapshot, [], [mapping],
                              dict(status='published', revision=4, products=rows), 'test')
        mp.connect.assert_not_called()
