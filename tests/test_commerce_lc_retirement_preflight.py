import contextlib
import importlib.util
import io
import tempfile
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("lc_preflight", ROOT / "scripts/commerce_lc_retirement_preflight.py")
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)

PRODUCT = {"id": 5, "type": "simple", "name": "Old LC", "sku": "OLD-LC", "status": "publish",
           "manage_stock": True, "stock_quantity": 0, "backorders": "no", "permalink": "https://x/old"}
ROW = {"woo_id": "5", "ecommerce_id": 1, "physical_quantity": 0, "reservations": 0, "open_order_lines": 0}


class PreflightTests(unittest.TestCase):
    def run_one(self, product=PRODUCT, row=ROW, orders=()):
        return preflight.assess(5, product, [row] if row else [], list(orders))

    def test_empty_unordered_listing_gets_a_plan_that_keeps_history(self):
        result = self.run_one()
        self.assertTrue(result["ready"])
        self.assertTrue(any("Do not delete" in step for step in result["plan"]))

    def test_each_contradiction_blocks_and_removes_the_plan(self):
        cases = {
            "stock 3": dict(product={**PRODUCT, "stock_quantity": 3}),
            "does not manage": dict(product={**PRODUCT, "manage_stock": False}),
            "standalone": dict(product={**PRODUCT, "type": "variable"}),
            "no product": dict(product=None),
            "no MushroomProcess mapping": dict(row=None),
            "2 unit": dict(row={**ROW, "physical_quantity": 2}),
            "inventory is unknown": dict(row={**ROW, "physical_quantity": None}),
            "unfinished": dict(row={**ROW, "open_order_lines": 1, "reservations": 1}),
            "open order": dict(orders=[77]),
        }
        for expected, case in cases.items():
            result = self.run_one(**case)
            self.assertFalse(result["ready"], expected)
            self.assertEqual([], result["plan"], expected)
            self.assertIn(expected, " | ".join(result["blockers"]))

    def test_ambiguous_ownership_is_refused(self):
        result = preflight.assess(5, PRODUCT, [ROW, {**ROW, "ecommerce_id": 2}], [])
        self.assertFalse(result["ready"])
        self.assertEqual([], result["plan"])
        self.assertIn("more than one MushroomProcess record", " | ".join(result["blockers"]))

    def test_report_only_reads_and_is_not_ready_without_listings(self):
        seen = []

        def get(path):
            seen.append(path)
            return PRODUCT if path.startswith("products/") else []

        self.assertTrue(preflight.report([5], {"rows": [ROW]}, get)["ready"])
        self.assertEqual(["products/5", "orders?product=5&status=pending,processing,on-hold&per_page=100&page=1"], seen)
        self.assertFalse(preflight.report([], {"rows": []}, get)["ready"])


    def test_every_page_of_open_orders_is_read_or_the_run_fails(self):
        def get(path):
            page = int(path.rsplit("=", 1)[1])
            return [{"id": page * 1000 + n} for n in range(100 if page < 3 else 1)]

        self.assertEqual(201, len(preflight.open_order_ids(get, 5)))
        with self.assertRaisesRegex(ValueError, "completely"):
            preflight.open_order_ids(get, 5, pages=2)
        with self.assertRaisesRegex(ValueError, "order list"):
            preflight.open_order_ids(lambda path: {"code": "error"}, 5)

    def test_unknown_stock_is_not_zero(self):
        result = self.run_one(product={**PRODUCT, "stock_quantity": None})
        self.assertFalse(result["ready"])
        self.assertIn("unknown is not zero", " | ".join(result["blockers"]))

    def test_dotenv_credential_is_bound_to_production_and_never_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            args = ["--production-shop", "--product-id", "5", "--mp-snapshot", str(Path(tmp) / "mp.json"),
                    "--output", str(Path(tmp) / "out.json"), "--dotenv", str(env)]
            for shop, text, mode, expected in (
                    ("https://danks.store", "WOO_AUTHORIZATION=Basic SECRET\n", 0o600, "requires --production-shop"),
                    (preflight.PRODUCTION_ORIGIN, "COMMERCE_WOO_FULFILLMENT_AUTHORIZATION=Basic SECRET\n", 0o600,
                     "is not set"),
                    (preflight.PRODUCTION_ORIGIN, "WOO_AUTHORIZATION=Basic SECRET\n", 0o644, "0600")):
                env.write_text(text)
                env.chmod(mode)
                errors = io.StringIO()
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(errors):
                    preflight.main(["--shop", shop, *args])
                self.assertIn(expected, errors.getvalue())
                self.assertNotIn("SECRET", errors.getvalue())
            env.write_text("WOO_AUTHORIZATION='Basic SECRET'\n")
            env.chmod(0o600)
            self.assertEqual(preflight.stored_authorization(env), "Basic SECRET")

if __name__ == "__main__":
    unittest.main()
