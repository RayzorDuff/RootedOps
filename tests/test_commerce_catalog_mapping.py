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

    def test_erp_create_or_link_requires_positive_price_and_allows_pending_tax_review(self):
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
            # An Item can exist as a draft before an independent ERP tax review.
            with patch.object(erp_cm, "lock_receipt", return_value=SimpleNamespace(result='{"draft": true}')) as lock:
                self.assertEqual(erp_cm.create_or_link_product(json.dumps({
                    "idempotency_key": "k0", "item_code": "I1", "public_title": "T1",
                    "item_group": "G1", "stock_uom": "Nos", "currency": "USD",
                    "source_key": "s1", "price": "12.00",
                })), {"draft": True})
                lock.assert_called_once()

    def test_dynamic_local_stock_publisher_handles_25_active_plus_disable_pending_readback(self):
        active_25 = [
            {"revision": 1, "ecommerce_id": 62 + i, "woo_id": 1000 + i, "sku": f"S-{i}", "source_key": f"src:{i}"}
            for i in range(25)
        ]
        disable_1 = [
            {"revision": 1, "ecommerce_id": 99, "woo_id": 1999, "sku": "S-DIS", "source_key": "src:dis"}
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

    def _fake_mp(self, cohort):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (json.dumps(cohort),)
        cm_ctx = MagicMock()
        cm_ctx.__enter__.return_value = db
        return SimpleNamespace(connect=lambda: cm_ctx, _db=db)

    def _legacy_config(self, *, catalog_mode="legacy_24"):
        published = [
            {"ecommerce_id": n, "woo_id": 1000 + n, "sku": f"SKU-{n}", "source_key": f"src:{n}"}
            for n in range(62, 86)
        ]
        mappings = {
            str(1000 + n): {
                "ecommerce_id": n, "erp_item_code": f"ERP-{n}", "sku": f"SKU-{n}", "enabled": True
            }
            for n in range(62, 86)
        }
        return {
            "mode": "review",
            "enabled": True,
            "automation_enabled": False,
            "catalog_mode": catalog_mode,
            "site_key": "danks.store",
            "woo_origin": "https://dankmushrooms.net",
            "inbox_database": "commerce_inbox",
            "mp_database": "mushroomprocess_bridge",
            "not_before_gmt": "2026-11-23T03:02:10",
            "published_inventory": published,
            "mappings": mappings,
            "approved_item_codes": [f"ERP-{n}" for n in range(62, 86)],
            "draft_policy": {},
        }

    def _identity(self, event_id, order_id="5001"):
        return {
            "provider": "woocommerce", "site_key": "danks.store",
            "external_order_id": str(order_id), "event_id": event_id, "revision": 1,
        }

    def _raw_order(self, *, order_id=5001, woo_id=1065, sku="SKU-65", total="15.00",
                   created="2026-11-25T12:00:00", discount_total="0.00"):
        is_zero = float(total) == 0.0
        return {
            "id": order_id,
            "customer_id": 42,
            "prices_include_tax": False,
            "status": "processing",
            "currency": "USD",
            "total": total,
            "shipping_total": "0.00",
            "shipping_tax": "0.00",
            "cart_tax": "0.00",
            "total_tax": "0.00",
            "discount_total": discount_total,
            "discount_tax": "0.00",
            "date_created_gmt": created,
            "payment_method": "" if is_zero else "clover_payments",
            "transaction_id": "" if is_zero else "chg-test-1",
            "billing": {"email": "buyer@example.com", "first_name": "Ada", "last_name": "Lovelace"},
            "shipping": {"city": "Denver", "state": "CO", "postcode": "80202", "country": "US"},
            "line_items": [{
                "id": 10, "product_id": woo_id, "variation_id": 0, "sku": sku,
                "name": "Test Item", "quantity": 1, "subtotal": "15.00", "total": total, "total_tax": "0.00",
            }],
            "shipping_lines": [],
            "fee_lines": [],
            "tax_lines": [],
            "coupon_lines": [{"code": "TEST100", "discount": discount_total, "discount_tax": "0.00"}] if is_zero else [],
            "refunds": [],
            "meta_data": [],
        }

    def test_dynamic_mode_fails_closed_without_mp_and_never_uses_stale_static_mappings(self):
        import production_order as po
        from orders import OrderReview, normalize_order

        config = self._legacy_config(catalog_mode="dynamic_reviewed")
        # 1. Missing MP connection fails closed in dynamic_reviewed mode
        with self.assertRaisesRegex(ValueError, "MushroomProcess connection required"):
            po.pilot_config(config, mp=None)

        # 2. Unsupported catalog_mode fails closed everywhere
        bad_config = self._legacy_config(catalog_mode="legacy_25")
        with self.assertRaisesRegex(ValueError, "Unsupported catalog_mode"):
            po.pilot_config(bad_config, mp=None)
        with self.assertRaisesRegex(ValueError, "Unsupported catalog_mode"):
            cm.load_reviewed_cohort(None, bad_config)

        # 3. Drained disabled mapping (65) absent from MP cohort must NOT survive via stale static config!
        #    Disable-pending mapping (64) emitted with enabled=False -> item_disabled.
        #    Paused mapping (63) skipped by stock sync, admitted for orders -> enabled=True.
        #    Active mapping (62) + new dynamic mapping (86) -> enabled=True.
        mp_cohort = {
            "cohort_revision": "rev-dynamic-clean",
            "active_mappings": [
                {"ecommerce_id": 62, "woo_id": 1062, "sku": "SKU-62", "erp_item_code": "ERP-62", "source_key": "src:62"},
                {"ecommerce_id": 86, "woo_id": 1086, "sku": "SKU-86", "erp_item_code": "ERP-86", "source_key": "src:86"},
            ],
            "paused_mappings": [
                {"ecommerce_id": 63, "woo_id": 1063, "sku": "SKU-63", "erp_item_code": "ERP-63", "source_key": "src:63"},
            ],
            "disable_pending_mappings": [
                {"ecommerce_id": 64, "woo_id": 1064, "sku": "SKU-64", "erp_item_code": "ERP-64", "source_key": "src:64"},
            ],
            "order_mappings": [
                {"ecommerce_id": 62, "woo_id": 1062, "sku": "SKU-62", "erp_item_code": "ERP-62", "enabled": True, "open_order_count": 0},
                {"ecommerce_id": 63, "woo_id": 1063, "sku": "SKU-63", "erp_item_code": "ERP-63", "enabled": True, "open_order_count": 0},
                {"ecommerce_id": 64, "woo_id": 1064, "sku": "SKU-64", "erp_item_code": "ERP-64", "enabled": False, "open_order_count": 1},
                {"ecommerce_id": 86, "woo_id": 1086, "sku": "SKU-86", "erp_item_code": "ERP-86", "enabled": True, "open_order_count": 0},
            ],
            "disabled_ecommerce_ids": [64, 65],
        }
        mp = self._fake_mp(mp_cohort)
        pconf = po.pilot_config(config, mp=mp)
        # Static-only drained mapping 65 (woo_id 1065) must NOT survive in mappings or approved_item_codes!
        self.assertNotIn("1065", pconf["mappings"])
        self.assertNotIn("ERP-65", pconf["pilot_items"])
        self.assertIn("1086", pconf["mappings"])
        self.assertIn("ERP-86", pconf["pilot_items"])
        self.assertTrue(pconf["mappings"]["1063"]["enabled"])
        self.assertFalse(pconf["mappings"]["1064"]["enabled"])

        # Normalize drained disabled product (1065) -> fails closed as item_unmapped
        with self.assertRaises(OrderReview) as ctx_unmapped:
            normalize_order(self._raw_order(woo_id=1065, sku="SKU-65"), self._identity("ev-drained"), **pconf)
        self.assertEqual(ctx_unmapped.exception.code, "item_unmapped")

        # Normalize disable_pending / open-order disabled product (1064) -> fails closed as item_disabled
        with self.assertRaises(OrderReview) as ctx_disabled:
            normalize_order(self._raw_order(woo_id=1064, sku="SKU-64"), self._identity("ev-dis"), **pconf)
        self.assertEqual(ctx_disabled.exception.code, "item_disabled")

        # Active dynamic 25th mapping (1086) and paused mapping (1063) normalize cleanly
        ev86 = normalize_order(self._raw_order(woo_id=1086, sku="SKU-86"), self._identity("ev-86"), **pconf)
        self.assertEqual(ev86["lines"][0]["erp_item_code"], "ERP-86")
        ev63 = normalize_order(self._raw_order(woo_id=1063, sku="SKU-63"), self._identity("ev-63"), **pconf)
        self.assertEqual(ev63["lines"][0]["erp_item_code"], "ERP-63")

        # Discounted zero-balance order safeguard remains intact
        ev_zb = normalize_order(
            self._raw_order(woo_id=1086, sku="SKU-86", total="0.00", discount_total="15.00"),
            self._identity("ev-zb"), **pconf
        )
        self.assertEqual(ev_zb["payment_processor"], "no_payment_required")
        self.assertEqual(ev_zb["commercial"]["zero_balance_discount"]["coupons"][0]["code"], "TEST100")

    def test_production_order_main_review_enforces_dynamic_mp_and_cutoff(self):
        import io
        import os
        import production_order as po
        from orders import OrderReview

        with TemporaryDirectory() as directory:
            cfg_path = Path(directory) / "orders.json"
            cfg_path.write_text(json.dumps(self._legacy_config(catalog_mode="dynamic_reviewed")))
            cfg_path.chmod(0o600)

            # 1. `production_order.py review` in dynamic_reviewed mode without COMMERCE_LIVE_MP_DSN fails closed
            env_no_mp = {
                "COMMERCE_PRODUCTION_ORDER_PILOT": "1",
                "COMMERCE_LIVE_INBOX_DSN": "dbname=commerce_inbox",
            }
            with patch.dict(os.environ, env_no_mp, clear=True), \
                    patch.object(sys, "argv", ["production_order.py", "review", "--config", str(cfg_path), "--order-id", "5001"]), \
                    patch.object(po, "connector", return_value=lambda: MagicMock()), \
                    patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as ex:
                    po.main()
                self.assertEqual(ex.exception.code, 2)

            # 2. `production_order.py review` with COMMERCE_LIVE_MP_DSN uses live MP cohort (same as work-once)
            mp_cohort = {
                "cohort_revision": "rev-cli-review",
                "active_mappings": [
                    {"ecommerce_id": 86, "woo_id": 1086, "sku": "SKU-86", "erp_item_code": "ERP-86", "source_key": "src:86"},
                ],
                "paused_mappings": [],
                "disable_pending_mappings": [],
                "order_mappings": [
                    {"ecommerce_id": 86, "woo_id": 1086, "sku": "SKU-86", "erp_item_code": "ERP-86", "enabled": True, "open_order_count": 0},
                ],
                "disabled_ecommerce_ids": [65],
            }
            fake_inbox = MagicMock()
            fake_inbox.latest_order_source.return_value = (self._raw_order(woo_id=1086, sku="SKU-86"), self._identity("ev-cli-86"))
            env_with_mp = {
                "COMMERCE_PRODUCTION_ORDER_PILOT": "1",
                "COMMERCE_LIVE_INBOX_DSN": "dbname=commerce_inbox",
                "COMMERCE_LIVE_MP_DSN": "dbname=mushroomprocess_bridge",
            }
            stdout = io.StringIO()
            with patch.dict(os.environ, env_with_mp, clear=True), \
                    patch.object(sys, "argv", ["production_order.py", "review", "--config", str(cfg_path), "--order-id", "5001"]), \
                    patch.object(po, "connector", return_value=lambda: MagicMock()), \
                    patch.object(po, "Inbox", return_value=fake_inbox), \
                    patch.object(po, "PostgresInventory", return_value=self._fake_mp(mp_cohort)), \
                    patch("sys.stdout", stdout):
                po.main()
            reviewed = json.loads(stdout.getvalue())
            self.assertEqual(reviewed["lines"][0]["item_code"], "ERP-86")

            # 3. Drained legacy mapping (65) fails closed during `review` even though static orders.json still lists it
            fake_inbox.latest_order_source.return_value = (self._raw_order(woo_id=1065, sku="SKU-65"), self._identity("ev-cli-65"))
            with patch.dict(os.environ, env_with_mp, clear=True), \
                    patch.object(sys, "argv", ["production_order.py", "review", "--config", str(cfg_path), "--order-id", "5001"]), \
                    patch.object(po, "connector", return_value=lambda: MagicMock()), \
                    patch.object(po, "Inbox", return_value=fake_inbox), \
                    patch.object(po, "PostgresInventory", return_value=self._fake_mp(mp_cohort)):
                with self.assertRaises(OrderReview) as ctx_rev:
                    po.main()
                self.assertEqual(ctx_rev.exception.code, "item_unmapped")

            # 4. Historical order predating cutoff fails closed
            fake_inbox.latest_order_source.return_value = (
                self._raw_order(woo_id=1086, sku="SKU-86", created="2026-10-01T00:00:00"), self._identity("ev-old")
            )
            with patch.dict(os.environ, env_with_mp, clear=True), \
                    patch.object(sys, "argv", ["production_order.py", "review", "--config", str(cfg_path), "--order-id", "5001"]), \
                    patch.object(po, "connector", return_value=lambda: MagicMock()), \
                    patch.object(po, "Inbox", return_value=fake_inbox), \
                    patch.object(po, "PostgresInventory", return_value=self._fake_mp(mp_cohort)):
                with self.assertRaisesRegex(ValueError, "cutoff"):
                    po.main()

            # 5. legacy_24 mode continues working without COMMERCE_LIVE_MP_DSN
            cfg_path.write_text(json.dumps(self._legacy_config(catalog_mode="legacy_24")))
            fake_inbox.latest_order_source.return_value = (self._raw_order(woo_id=1065, sku="SKU-65"), self._identity("ev-leg-65"))
            stdout_leg = io.StringIO()
            with patch.dict(os.environ, env_no_mp, clear=True), \
                    patch.object(sys, "argv", ["production_order.py", "review", "--config", str(cfg_path), "--order-id", "5001"]), \
                    patch.object(po, "connector", return_value=lambda: MagicMock()), \
                    patch.object(po, "Inbox", return_value=fake_inbox), \
                    patch("sys.stdout", stdout_leg):
                po.main()
            self.assertEqual(json.loads(stdout_leg.getvalue())["lines"][0]["item_code"], "ERP-65")

    def test_mp_publication_publish_handles_dynamic_lifecycle_and_readback(self):
        import os
        import mp_publication as pub

        cohort = {
            "cohort_revision": "rev-pub-1",
            "active_mappings": [
                {"revision": 1, "ecommerce_id": 62, "woo_id": 1062, "sku": "SKU-62", "source_key": "src:62"},
            ],
            "paused_mappings": [
                {"revision": 1, "ecommerce_id": 63, "woo_id": 1063, "sku": "SKU-63", "source_key": "src:63"},
            ],
            "disable_pending_mappings": [
                {"revision": 1, "ecommerce_id": 64, "woo_id": 1064, "sku": "SKU-64", "source_key": "src:64"},
            ],
            "order_mappings": [],
            "disabled_ecommerce_ids": [64],
        }
        mp = self._fake_mp(cohort)
        config = self._legacy_config(catalog_mode="dynamic_reviewed")
        sent = {}

        def fake_woo(origin, auth, method, path, payload=None):
            sent["payload"] = payload
            return {
                "publication": {"status": "published", "count": 2, "revision": 77},
                "products": [
                    {"woo_id": 1062, "sku": "SKU-62", "quantity": 5, "woo_status": "publish"},
                    {"woo_id": 1064, "sku": "SKU-64", "quantity": 0, "woo_status": "publish"},
                ],
            }

        snapshot = {"revision": 77, "products": [{"woo_id": 1062, "available": 5, "represented": {}}]}
        with patch.dict(os.environ, {"WOO_MP_AUTHORIZATION": "Bearer test"}), \
                patch.object(pub, "deliver_dispatches", return_value=[]), \
                patch.object(pub, "inventory_snapshot", return_value=snapshot):
            res = pub.publish(mp, object(), config, request=fake_woo)
        self.assertEqual(res["inventory"]["publication"]["status"], "published")
        # Paused (1063) skipped; active (1062) + disable_pending (1064 available=0) sent!
        sent_ids = [p["woo_id"] for p in sent["payload"]["products"]]
        self.assertEqual(sent_ids, [1062, 1064])
        self.assertEqual(sent["payload"]["products"][1]["available"], 0)
        self.assertIs(sent["payload"]["products"][1].get("disable_pending"), True)
        self.assertNotIn("disable_pending", sent["payload"]["products"][0])
        # Verify record_sync_readback sent with actual Woo quantities and actor/provider/site_key
        rb_calls = [
            json.loads(call.args[1][0])
            for call in mp._db.execute.call_args_list
            if len(call.args) > 1 and "record_sync_readback" in str(call.args[1])
        ]
        self.assertEqual(len(rb_calls), 1)
        self.assertEqual(rb_calls[0]["actor"], "mp-publication")
        self.assertEqual(rb_calls[0]["provider"], "woocommerce")
        self.assertEqual(rb_calls[0]["results"][1]["woo_stock"], 0)

        # Unsupported catalog_mode fails closed in mp_publication.publish
        with self.assertRaisesRegex(ValueError, "Unsupported catalog_mode"):
            pub.publish(mp, object(), self._legacy_config(catalog_mode="broken"), request=fake_woo)

    def test_legacy_24_rollback_enforces_preconditions_across_entrypoints(self):
        import production_order as po

        legacy_cfg = self._legacy_config(catalog_mode="legacy_24")
        all_24_active = [
            {"erp_item_code": f"ERP-{n}", "ecommerce_id": n, "woo_id": 1000 + n, "sku": f"SKU-{n}", "source_key": f"src:{n}"}
            for n in range(62, 86)
        ]

        # 1. Pre-074 DB (mp_catalog_worker does not exist) passes cleanly
        pre_db = MagicMock()
        pre_db.execute.side_effect = RuntimeError("function public.mp_catalog_worker(jsonb) does not exist")
        pre_cm = MagicMock()
        pre_cm.__enter__.return_value = pre_db
        self.assertEqual(cm.validate_legacy_24_rollback(SimpleNamespace(connect=lambda: pre_cm), legacy_cfg)["reason"], "pre_074_schema")

        # 2. Unbootstrapped MP 074 DB passes cleanly
        unboot_mp = self._fake_mp({
            "active_mappings": [], "paused_mappings": [], "disable_pending_mappings": [],
            "order_mappings": [], "disabled_ecommerce_ids": [],
        })
        self.assertEqual(cm.validate_legacy_24_rollback(unboot_mp, legacy_cfg)["state"], "unbootstrapped")

        # 3. Legacy mapping disabled (65) -> BLOCKED (would silently reactivate!)
        dis_one_mp = self._fake_mp({
            "active_mappings": [r for r in all_24_active if r["ecommerce_id"] != 65],
            "paused_mappings": [], "disable_pending_mappings": [],
            "order_mappings": [], "disabled_ecommerce_ids": [65],
        })
        with self.assertRaisesRegex(ValueError, r"Unsafe rollback to legacy_24.*\[65\]"):
            po.pilot_config(legacy_cfg, mp=dis_one_mp)

        # 4. ALL 24 legacy mappings disabled & drained -> BLOCKED via disabled_ecommerce_ids!
        dis_all_mp = self._fake_mp({
            "active_mappings": [], "paused_mappings": [], "disable_pending_mappings": [],
            "order_mappings": [], "disabled_ecommerce_ids": list(range(62, 86)),
        })
        with self.assertRaisesRegex(ValueError, r"Unsafe rollback to legacy_24.*disabled or inactive"):
            cm.load_reviewed_cohort(dis_all_mp, legacy_cfg)

        # 5. Legacy mapping paused (64) -> BLOCKED
        paused_mp = self._fake_mp({
            "active_mappings": [r for r in all_24_active if r["ecommerce_id"] != 64],
            "paused_mappings": [{"ecommerce_id": 64, "woo_id": 1064, "sku": "SKU-64", "source_key": "src:64"}],
            "disable_pending_mappings": [], "order_mappings": [], "disabled_ecommerce_ids": [],
        })
        with self.assertRaisesRegex(ValueError, r"paused mapping\(s\) \[64\]"):
            cm.validate_legacy_24_rollback(paused_mp, legacy_cfg)

        # 6. Non-legacy 25th mapping (86) active -> BLOCKED
        non_leg_active = self._fake_mp({
            "active_mappings": all_24_active + [{"ecommerce_id": 86, "woo_id": 1086, "sku": "SKU-86", "source_key": "src:86"}],
            "paused_mappings": [], "disable_pending_mappings": [], "order_mappings": [], "disabled_ecommerce_ids": [],
        })
        with self.assertRaisesRegex(ValueError, r"non-legacy active mapping\(s\) \[86\]"):
            cm.validate_legacy_24_rollback(non_leg_active, legacy_cfg)

        # 7. Non-legacy 25th mapping (86) disable_pending -> BLOCKED
        non_leg_dp = self._fake_mp({
            "active_mappings": all_24_active,
            "paused_mappings": [],
            "disable_pending_mappings": [{"ecommerce_id": 86, "woo_id": 1086, "sku": "SKU-86", "source_key": "src:86"}],
            "order_mappings": [], "disabled_ecommerce_ids": [86],
        })
        with self.assertRaisesRegex(ValueError, r"disable_pending mapping\(s\) \[86\]"):
            cm.validate_legacy_24_rollback(non_leg_dp, legacy_cfg)

        # 8. Non-legacy 25th mapping (86) disabled + zeroed, STILL has open order -> BLOCKED
        non_leg_open = self._fake_mp({
            "active_mappings": all_24_active,
            "paused_mappings": [], "disable_pending_mappings": [],
            "order_mappings": [{"ecommerce_id": 86, "woo_id": 1086, "sku": "SKU-86", "enabled": False, "open_order_count": 1}],
            "disabled_ecommerce_ids": [86],
        })
        with self.assertRaisesRegex(ValueError, r"\[86\] still have open orders"):
            cm.validate_legacy_24_rollback(non_leg_open, legacy_cfg)

        # 9. Legacy identity drifted -> BLOCKED
        drifted = [dict(r, sku="SKU-DRIFT") if r["ecommerce_id"] == 62 else r for r in all_24_active]
        drift_mp = self._fake_mp({
            "active_mappings": drifted, "paused_mappings": [], "disable_pending_mappings": [],
            "order_mappings": [], "disabled_ecommerce_ids": [],
        })
        with self.assertRaisesRegex(ValueError, r"\[62\] identity drifted"):
            cm.validate_legacy_24_rollback(drift_mp, legacy_cfg)

        # 10. Safe rollback via commerce_stock_publish_local.publish blocked when unsafe, allowed once 86 is drained & 62..85 active!
        with TemporaryDirectory() as directory:
            unsafe_conn = MagicMock()
            unsafe_conn.__enter__.return_value = non_leg_active._db
            with patch.dict(sys.modules, {
                "psycopg": SimpleNamespace(connect=Mock(return_value=unsafe_conn)),
                "psycopg.conninfo": SimpleNamespace(conninfo_to_dict=lambda _: {"dbname": "mushroomprocess_bridge"}),
            }):
                with self.assertRaisesRegex(ValueError, "Unsafe rollback to legacy_24"):
                    local_stock.publish(legacy_cfg, {"COMMERCE_LIVE_MP_DSN": "private-dsn"}, Path(directory), run=Mock())

        drained_safe_mp = self._fake_mp({
            "active_mappings": all_24_active,
            "paused_mappings": [], "disable_pending_mappings": [],
            "order_mappings": [{"ecommerce_id": r["ecommerce_id"], "woo_id": r["woo_id"], "sku": r["sku"], "enabled": True, "open_order_count": 0} for r in all_24_active],
            "disabled_ecommerce_ids": [86],
        })
        self.assertEqual(cm.validate_legacy_24_rollback(drained_safe_mp, legacy_cfg)["state"], "legacy_24_equivalent")

    def test_mp_publication_disable_pending_non_publish_draft_readback_and_bootstrap_cli(self):
        import io
        import os
        import mp_publication as pub

        sys.path.insert(0, str(ROOT / "scripts"))
        import commerce_catalog_bootstrap as boot

        cohort = {
            "cohort_revision": "rev-pub-draft",
            "active_mappings": [
                {"revision": 1, "ecommerce_id": 62, "woo_id": 1062, "sku": "SKU-62", "source_key": "src:62"},
            ],
            "paused_mappings": [],
            "disable_pending_mappings": [
                {"revision": 2, "ecommerce_id": 86, "woo_id": 1086, "sku": "SKU-86", "source_key": "src:86"},
            ],
            "order_mappings": [],
            "disabled_ecommerce_ids": [86],
        }
        mp = self._fake_mp(cohort)
        config = self._legacy_config(catalog_mode="dynamic_reviewed")
        sent = {}

        def fake_woo(origin, auth, method, path, payload=None):
            sent["payload"] = payload
            return {
                "status": "published",
                "count": 2,
                "revision": 91,
                "products": [
                    {"woo_id": 1062, "sku": "SKU-62", "quantity": 4, "woo_status": "publish"},
                    {"woo_id": 1086, "sku": "SKU-86", "quantity": 0, "woo_status": "draft"},
                ],
            }

        snapshot = {"revision": 91, "products": [{"woo_id": 1062, "available": 4, "represented": {}}]}
        with patch.dict(os.environ, {"WOO_MP_AUTHORIZATION": "Bearer test"}), \
                patch.object(pub, "deliver_dispatches", return_value=[]), \
                patch.object(pub, "inventory_snapshot", return_value=snapshot):
            res = pub.publish(mp, object(), config, request=fake_woo)
        self.assertEqual(res["inventory"]["status"], "published")
        dis_row = next(p for p in sent["payload"]["products"] if p["woo_id"] == 1086)
        self.assertEqual(dis_row["available"], 0)
        self.assertIs(dis_row["disable_pending"], True)
        rb_calls = [
            json.loads(call.args[1][0])
            for call in mp._db.execute.call_args_list
            if len(call.args) > 1 and "record_sync_readback" in str(call.args[1])
        ]
        self.assertEqual(len(rb_calls), 1)
        self.assertEqual(rb_calls[0]["results"][1]["woo_status"], "draft")
        self.assertEqual(rb_calls[0]["results"][1]["woo_stock"], 0)

        # CLI bootstrap-cohort defaults to --dry-run (no MP writes) and requires --apply to mutate.
        with TemporaryDirectory() as directory:
            cfg_path = Path(directory) / "orders.json"
            cfg_path.write_text(json.dumps(self._legacy_config(catalog_mode="legacy_24")))
            cfg_path.chmod(0o600)

            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = boot.main(["bootstrap-cohort", "--config", str(cfg_path), "--actor", "op@danks.store"])
            self.assertEqual(rc, 0)
            dry = json.loads(out.getvalue())
            self.assertEqual(dry["mode"], "dry_run")
            self.assertEqual(dry["count"], 24)
            self.assertEqual(dry["ecommerce_ids"][0], 62)
            self.assertEqual(dry["ecommerce_ids"][-1], 85)

            # --apply calls bootstrap_existing_cohort
            boot_db = MagicMock()
            boot_db.execute.return_value.fetchone.return_value = ({"ok": True, "bootstrapped": 24},)
            boot_cm = MagicMock()
            boot_cm.__enter__.return_value = boot_db
            boot_mp = SimpleNamespace(connect=lambda: boot_cm)
            applied = boot.run_bootstrap_cohort(
                self._legacy_config(catalog_mode="legacy_24"),
                actor="op@danks.store",
                apply=True,
                mp=boot_mp,
            )
            self.assertEqual(applied["mode"], "applied")
            self.assertEqual(applied["result"]["bootstrapped"], 24)

            # CLI new-product defaults to --dry-run without mutating ERP/Woo/MP.
            req_path = Path(directory) / "req.json"
            req_payload = {
                "request_id": "00000000-0000-0000-0000-000000000086",
                "idempotency_key": "k-86",
                "ecommerce_id": 86,
                "provider": "woocommerce",
                "site_key": "danks.store",
                "payload": {
                    "public_title": "Blue Oyster Block",
                    "sku": "SKU-86",
                    "erp_item_code": "ERP-86",
                    "uom": "Nos",
                    "category": "Grow Kits",
                    "price": "24.50",
                    "currency": "USD",
                    "product_type": "simple",
                },
            }
            req_path.write_text(json.dumps(req_payload))
            req_path.chmod(0o600)
            out_np = io.StringIO()
            with patch("sys.stdout", out_np):
                rc_np = boot.main(["new-product", "--request", str(req_path)])
            self.assertEqual(rc_np, 0)
            dry_np = json.loads(out_np.getvalue())
            self.assertEqual(dry_np["mode"], "dry_run")
            self.assertEqual(dry_np["request"]["sku"], "SKU-86")
            self.assertEqual(dry_np["request"]["price"], "24.50")


if __name__ == "__main__":
    unittest.main()
