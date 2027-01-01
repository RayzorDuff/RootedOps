import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "commerce"))
from catalog_editorial_audit import compare


def item(number, variation=None):
    code = f"SKU-{number}"
    return {
        "item": {"item_code": code},
        "content": {"item": code, "public_title": code},
        "mappings": [{"item": code, "provider": "woocommerce", "site_key": "danks.store",
                      "external_product_id": number, "external_variation_id": variation,
                      "external_sku": code, "sync_enabled": 0}],
    }


class EditorialAuditTests(unittest.TestCase):
    def test_full_snapshot_coverage(self):
        for size in (23, 24, 25, 100, 500):
            with self.subTest(size=size):
                products = [{"id": n, "name": f"SKU-{n}", "sku": f"SKU-{n}", "status": "draft"}
                            for n in range(1, size + 1)]
                result = compare([item(n) for n in range(1, size + 1)], products, "danks.store")
                self.assertEqual(result["counts"], {"match": size})
                self.assertFalse(result["records"][0]["sync_enabled"])

    def test_variation_override_and_unmatched_records(self):
        first = item(1, variation=11)
        first["content"]["channel_overrides"] = [
            {"provider": "woocommerce", "site_key": "danks.store", "full_description": "Override"}
        ]
        unmapped = item(3)
        unmapped["mappings"].clear()
        report = compare([first, item(2), unmapped], [
            {"id": 11, "parent_id": 1, "sku": "SKU-1", "description": "Manual edit"},
            {"id": 1, "name": "Parent"},
        ], "danks.store")
        self.assertEqual(report["counts"], {
            "review": 1, "missing_woo": 1, "unmapped_erp": 1, "unmapped_woo": 1,
        })
        self.assertEqual(report["records"][0]["differences"], {
            "description": {"erp": "Override", "woo": "Manual edit", "basis": "override"},
        })

    def test_missing_content_and_duplicate_destination(self):
        first = item(1)
        first["content"] = None
        product = {"id": 1, "sku": "SKU-1", "name": "Keep current"}
        result = compare([first], [product], "danks.store")
        self.assertEqual(result["counts"], {"missing_erp_content": 1})
        with self.assertRaisesRegex(ValueError, "Duplicate Woo"):
            compare([first], [product, product], "danks.store")
        second = item(2)
        second["mappings"][0]["external_product_id"] = 1
        with self.assertRaisesRegex(ValueError, "Ambiguous ERP"):
            compare([first, second], [product], "danks.store")
