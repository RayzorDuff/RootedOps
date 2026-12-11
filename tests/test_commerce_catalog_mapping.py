"""Unit and contract tests for dynamic catalog mapping, ERPNext canonical creation,
editorial drift detection, and dynamic stock/order cohorts (#222).
"""
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/commerce"))
sys.path.insert(0, str(ROOT / "erpnext/apps/rootedops_commerce"))

import catalog_mapping as cm

spec = importlib.util.spec_from_file_location("local_stock", ROOT / "scripts/commerce_stock_publish_local.py")
local_stock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(local_stock)


class CatalogMappingUnitTests(unittest.TestCase):
    def test_editorial_drift_detection_is_read_only_and_protects_images(self):
        erp_content = {
            "public_title": "Lions Mane Grain Bag",
            "short_description": "Sterilized grain.",
            "full_description": "Full canonical description.",
            "seo_title": "Buy Lions Mane Grain",
            "seo_description": "Organic grain spawn.",
        }
        woo_match = {
            "name": "Lions Mane Grain Bag",
            "status": "publish",
            "short_description": "Sterilized grain.",
            "description": "Full canonical description.",
            "images": [{"id": 999, "src": "https://dankmushrooms.net/wp-content/uploads/custom.jpg"}],
            "meta_data": [
                {"key": "_rootedops_seo_title", "value": "Buy Lions Mane Grain"},
                {"key": "_rootedops_seo_description", "value": "Organic grain spawn."},
            ],
        }
        in_sync = cm.detect_editorial_drift(erp_content, woo_match)
        self.assertEqual(in_sync["editorial_drift_status"], "in_sync")
        self.assertEqual(in_sync["changed_fields"], [])

        woo_drifted = dict(woo_match, name="Old Storefront Title")
        drifted = cm.detect_editorial_drift(erp_content, woo_drifted)
        self.assertEqual(drifted["editorial_drift_status"], "drift_detected")
        self.assertEqual(drifted["changed_fields"], ["title"])

        woo_draft = {"name": "Lions Mane Grain Bag", "status": "draft", "short_description": "", "description": "", "meta_data": []}
        pending = cm.detect_editorial_drift(erp_content, woo_draft)
        self.assertEqual(pending["editorial_drift_status"], "pending_projection")

    def test_dynamic_cohort_replaces_fixed_24_and_merges_order_admission(self):
        active_25 = [
            {"ecommerce_id": 62 + i, "woo_id": 1000 + i, "product_id": 1000 + i,
             "sku": f"SKU-{i}", "erp_item_code": f"ERP-{i}", "source_key": f"src:{i}", "revision": 1}
            for i in range(25)
        ]
        disable_1 = [
            {"ecommerce_id": 99, "woo_id": 1999, "product_id": 1999,
             "sku": "SKU-DIS", "erp_item_code": "ERP-DIS", "source_key": "src:dis", "revision": 4}
        ]
        order_rows = [
            dict(r, enabled=True, lifecycle_state="active", open_order_count=0) for r in active_25
        ] + [
            dict(disable_1[0], enabled=False, lifecycle_state="disabled", open_order_count=1)
        ]
        payload = {
            "provider": "woocommerce", "site_key": "danks.store", "cohort_revision": "rev-hash-25",
            "active_mappings": active_25, "paused_mappings": [],
            "disable_pending_mappings": disable_1, "order_mappings": order_rows,
        }
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (payload,)
        mp = SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value = db

        config = {
            "mode": "review", "woo_origin": "https://dankmushrooms.net",
            "mp_database": "mushroomprocess_bridge", "not_before_gmt": "2026-11-23T03:02:10",
            "catalog_mode": "dynamic_reviewed", "min_active_mappings": 24,
            "mappings": {}, "approved_item_codes": [],
        }
        cohort = cm.load_reviewed_cohort(mp, config)
        self.assertEqual(len(cohort["active_mappings"]), 25)
        self.assertEqual(len(cohort["disable_pending_mappings"]), 1)

        mappings, approved = cm.merge_order_admission_config(config, cohort)
        self.assertEqual(len(approved), 25)
        self.assertTrue(mappings["1024"]["enabled"])
        self.assertFalse(mappings["1999"]["enabled"])
        self.assertNotIn("ERP-DIS", approved)

    def test_bootstrap_cohort_sends_exact_24_without_mutating_stock(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = ({"ok": True, "bootstrapped": 24},)
        mp = SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value = db
        config = {
            "published_inventory": [
                {"ecommerce_id": n, "woo_id": n + 100, "sku": f"S-{n}", "source_key": f"src:{n}"}
                for n in range(62, 86)
            ]
        }
        res = cm.bootstrap_existing_cohort(mp, config, actor="op@example.test")
        self.assertEqual(res["bootstrapped"], 24)
        sent = json.loads(db.execute.call_args.args[1][0])
        self.assertEqual(sent["action"], "bootstrap_cohort")
        self.assertEqual(len(sent["mappings"]), 24)

    def test_new_product_creation_erp_first_uncertain_recovery_and_no_duplicate_woo(self):
        db = MagicMock()
        mp = SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value = db

        erp_calls = []

        def fake_erp(url, auth, method, body):
            erp_calls.append(url)
            if url.endswith("create_or_link_product"):
                return {"message": {
                    "erp_item_code": "ERP-NEW-25", "erp_content_name": "ERP-NEW-25",
                    "erp_public_title": "New Substrate Bag", "erp_publication_status": "Draft",
                    "erp_editorial_hash": "hash-erp-25", "source_key": "rootedops:catalog:k1",
                }}
            return {"message": {"name": "CCM-NEW-25", "item": "ERP-NEW-25", "sync_enabled": False, "sync_status": "Pending"}}

        erp = SimpleNamespace(base="https://erp.danks.store", authorization="tok", request=fake_erp)
        req = {
            "request_id": "00000000-0000-0000-0000-000000000025",
            "claim_token": "00000000-0000-0000-0000-000000000099",
            "idempotency_key": "k1",
            "ecommerce_id": 86,
            "provider": "woocommerce",
            "site_key": "danks.store",
            "payload": {
                "public_title": "New Substrate Bag", "sku": "SKU-NEW-25", "erp_item_code": "ERP-NEW-25",
                "uom": "Nos", "category": "Substrates", "price": "19.99", "currency": "USD",
                "tax_class": "taxable_physical", "product_type": "simple", "weight_oz": 80,
            },
        }

        # 1. Timeout during Woo POST marks request uncertain without completing
        woo_timeout = SimpleNamespace(
            find_by_source_or_sku=Mock(return_value=None),
            create_simple_draft=Mock(side_effect=TimeoutError("network timeout")),
        )
        with self.assertRaises(TimeoutError):
            cm.execute_new_product_request(mp, erp, woo_timeout, req)
        mark_arg = json.loads(db.execute.call_args.args[1][0])
        self.assertEqual(mark_arg["action"], "mark_uncertain")

        # 2. Retry finds existing Woo draft by source_key/SKU -> zero duplicate Woo creation!
        woo_recover = SimpleNamespace(
            find_by_source_or_sku=Mock(return_value={"id": 3025, "name": "New Substrate Bag", "status": "draft", "meta_data": []}),
            create_simple_draft=Mock(side_effect=AssertionError("Must not create duplicate Woo product on retry")),
        )
        done = cm.execute_new_product_request(mp, erp, woo_recover, req)
        self.assertEqual(done["external_product_id"], "3025")
        self.assertEqual(done["woo_status"], "draft")
        self.assertEqual(done["erp_item_code"], "ERP-NEW-25")
        complete_arg = json.loads(db.execute.call_args.args[1][0])
        self.assertEqual(complete_arg["action"], "complete_request")

    def test_erp_create_or_link_requires_positive_price_and_tax_class(self):
        class FakePermissionError(Exception):
            pass

        def throw(msg, exc=None):
            raise (exc or ValueError)(msg)

        fake_frappe = MagicMock()
        fake_frappe.whitelist = lambda **_: (lambda fn: fn)
        fake_frappe.PermissionError = FakePermissionError
        fake_frappe.throw = throw
        fake_frappe.parse_json = json.loads
        fake_frappe.get_roles.return_value = ["Sales Manager"]

        with patch.dict(sys.modules, {"frappe": fake_frappe}):
            if "rootedops_commerce.catalog_mapping" in sys.modules:
                del sys.modules["rootedops_commerce.catalog_mapping"]
            from rootedops_commerce import catalog_mapping as erp_cm
            # Zero price refused
            with self.assertRaisesRegex(ValueError, "positive reviewed price"):
                erp_cm.create_or_link_product(json.dumps({
                    "idempotency_key": "k0", "item_code": "I1", "public_title": "T1",
                    "item_group": "G1", "stock_uom": "Nos", "currency": "USD",
                    "tax_class": "taxable", "source_key": "s1", "price": "0.00",
                }))
            # Missing tax class refused
            with self.assertRaisesRegex(ValueError, "tax_class"):
                erp_cm.create_or_link_product(json.dumps({
                    "idempotency_key": "k0", "item_code": "I1", "public_title": "T1",
                    "item_group": "G1", "stock_uom": "Nos", "currency": "USD",
                    "tax_class": "", "source_key": "s1", "price": "12.00",
                }))

    def test_dynamic_local_stock_publisher_handles_25_active_plus_disable_pending_readback(self):
        active_25 = [
            {"ecommerce_id": 62 + i, "woo_id": 1000 + i, "sku": f"S-{i}", "source_key": f"src:{i}"}
            for i in range(25)
        ]
        disable_1 = [
            {"ecommerce_id": 99, "woo_id": 1999, "sku": "S-DIS", "source_key": "src:dis"}
        ]
        cohort = {
            "catalog_mode": "dynamic_reviewed",
            "cohort_revision": "rev-25",
            "active_mappings": active_25,
            "paused_mappings": [],
            "disable_pending_mappings": disable_1,
            "order_mappings": [],
        }
        snapshot = {"revision": 10, "products": [{"woo_id": 1000 + i, "available": 3, "represented": {}} for i in range(25)]}
        receipt = {
            "publication": {"status": "published", "count": 26, "revision": 10},
            "products": [
                {"woo_id": 1000 + i, "sku": f"S-{i}", "quantity": 3, "mp_available": 3,
                 "woo_status": "publish", "woo_title": f"Prod {i}", "woo_editorial_hash": f"h-{i}"}
                for i in range(25)
            ] + [
                {"ecommerce_id": 99, "woo_id": 1999, "sku": "S-DIS", "quantity": 0, "mp_available": 0,
                 "woo_status": "publish", "woo_title": "Disabled Prod", "woo_editorial_hash": "h-dis"}
            ],
        }
        config = {
            "mode": "review", "woo_origin": "https://dankmushrooms.net",
            "mp_database": "mushroomprocess_bridge", "not_before_gmt": "2026-11-23T03:02:10",
            "catalog_mode": "dynamic_reviewed",
        }
        db = MagicMock()
        conn_cm = MagicMock()
        conn_cm.__enter__.return_value = db
        docker = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(receipt), stderr=""))
        with TemporaryDirectory() as directory, \
                patch.dict(sys.modules, {
                    "psycopg": SimpleNamespace(connect=Mock(return_value=conn_cm)),
                    "psycopg.conninfo": SimpleNamespace(conninfo_to_dict=lambda _: {"dbname": "mushroomprocess_bridge"}),
                }), \
                patch("catalog_mapping.load_reviewed_cohort", return_value=cohort), \
                patch("mp_publication.inventory_snapshot", return_value=snapshot):
            res = local_stock.publish(config, {"COMMERCE_LIVE_MP_DSN": "private-dsn"}, Path(directory), run=docker)
            self.assertEqual(len(res["products"]), 26)
            # Confirm readback was persisted back into MP mp_catalog_worker
            rb_call = json.loads(db.execute.call_args.args[1][0])
            self.assertEqual(rb_call["action"], "record_sync_readback")
            self.assertEqual(len(rb_call["results"]), 26)


if __name__ == "__main__":
    unittest.main()
