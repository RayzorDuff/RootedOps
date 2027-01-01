"""Reviewed WooCommerce catalog visibility (MushroomProcess migration 094)."""
import importlib.util
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/commerce"))
sys.path.insert(0, str(ROOT / "scripts"))

import catalog_mapping as cm
import catalog_publication

spec = importlib.util.spec_from_file_location("visibility_runner", ROOT / "scripts/commerce_catalog_visibility.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def _any_worker(fake):
    """Let a FakeMP answer both catalog worker RPCs (creation also reports visibility)."""
    def connect():
        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params):
                payload = json.loads(params[0])
                fake.calls.append(payload)
                return SimpleNamespace(fetchone=lambda: ({"ok": True},))

            def commit(self):
                pass
        return Conn()
    return connect


class FakeMP:
    """Records mp_catalog_visibility_worker payloads and answers them in order."""

    def __init__(self, *responses):
        self.calls = []
        self.responses = list(responses)

    def connect(self):
        mp = self

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params):
                assert "mp_catalog_visibility_worker" in sql
                payload = json.loads(params[0])
                mp.calls.append(payload)
                response = mp.responses.pop(0) if mp.responses else {"ok": True, "status": payload.get("action")}
                return SimpleNamespace(fetchone=lambda: (response,))

            def commit(self):
                pass

        return Conn()


def claimed(**changes):
    req = {"request_id": "00000000-0000-0000-0000-000000000094", "claim_token": "00000000-0000-0000-0000-000000000001",
           "status": "claimed", "ecommerce_id": 101, "target_product_id": "3001", "variation_id": None,
           "sku": "VIS-1", "source_key": "src:vis:1", "visibility": "hidden", "visibility_revision": 2}
    req.update(changes)
    return req


def product(**changes):
    doc = {"id": 3001, "type": "simple", "status": "publish", "sku": "VIS-1", "catalog_visibility": "visible",
           "purchasable": True, "meta_data": [{"key": "_rootedops_source_key", "value": "src:vis:1"}]}
    doc.update(changes)
    return doc


class VisibilityReadbackTests(unittest.TestCase):
    def test_simple_and_variation_readbacks(self):
        simple = cm.visibility_readback(101, product(catalog_visibility="hidden"))
        self.assertEqual(simple, {"ecommerce_id": 101, "woo_product_id": "3001", "catalog_visibility": "hidden",
                                  "product_type": "simple", "status": "publish", "purchasable": True})
        parent = product(id=3100, type="variable", catalog_visibility="hidden",
                         attributes=[{"name": "Size", "variation": True}, {"name": "Brand", "variation": False}])
        complete = cm.visibility_readback(102, parent, {"id": 3101, "type": "variation", "status": "publish",
                                                        "purchasable": True, "attributes": [{"name": "Size", "option": "5 lb"}]})
        self.assertEqual((complete["woo_variation_id"], complete["parent_status"], complete["attributes_complete"]),
                         ("3101", "publish", True))
        any_attr = cm.visibility_readback(102, parent, {"id": 3101, "status": "publish", "purchasable": True, "attributes": []})
        self.assertFalse(any_attr["attributes_complete"])
        failed = cm.visibility_readback(101, product(), error="HTTP 503")
        self.assertEqual(failed, {"ecommerce_id": 101, "woo_product_id": "3001", "error": "HTTP 503"})


class VisibilityRequestTests(unittest.TestCase):
    def woo(self, doc, variation=None):
        state = {"doc": doc}

        def write(pid, vis):
            state["doc"] = dict(state["doc"], catalog_visibility=vis)
            return state["doc"]

        return SimpleNamespace(get_product=Mock(side_effect=lambda pid: state["doc"]),
                               get_variation=Mock(return_value=variation),
                               set_catalog_visibility=Mock(side_effect=write))

    def test_nothing_pending(self):
        self.assertIsNone(cm.execute_visibility_request(FakeMP({}), self.woo(product())))

    def test_applies_only_visibility_and_completes_with_readback(self):
        mp = FakeMP(claimed(), {"ok": True, "status": "completed"})
        woo = self.woo(product())
        result = cm.execute_visibility_request(mp, woo)
        self.assertEqual(result["status"], "completed")
        woo.set_catalog_visibility.assert_called_once_with("3001", "hidden")
        complete = mp.calls[-1]
        self.assertEqual(complete["action"], "complete")
        self.assertEqual(complete["readback"]["catalog_visibility"], "hidden")
        self.assertEqual(complete["claim_token"], claimed()["claim_token"])

    def test_already_matching_is_read_back_without_a_write(self):
        mp = FakeMP(claimed(), {"ok": True, "status": "completed"})
        woo = self.woo(product(catalog_visibility="hidden"))
        cm.execute_visibility_request(mp, woo)
        woo.set_catalog_visibility.assert_not_called()

    def test_identity_drift_or_variable_parent_fails_without_writing(self):
        for doc, req in ((product(meta_data=[]), claimed()),
                         (product(sku="OTHER"), claimed()),
                         (product(type="variable"), claimed())):
            mp = FakeMP(req, {"ok": True, "status": "failed"})
            woo = self.woo(doc)
            cm.execute_visibility_request(mp, woo)
            woo.set_catalog_visibility.assert_not_called()
            self.assertEqual(mp.calls[-1]["action"], "fail")

    def test_uncertain_write_is_recorded_and_not_retried(self):
        mp = FakeMP(claimed())
        woo = self.woo(product())
        woo.set_catalog_visibility.side_effect = TimeoutError("lost response")
        with self.assertRaises(TimeoutError):
            cm.execute_visibility_request(mp, woo)
        self.assertEqual(mp.calls[-1]["action"], "uncertain")
        woo.set_catalog_visibility.assert_called_once()

    def test_variation_writes_parent_and_reports_variation_identity(self):
        parent = product(id=3100, type="variable", sku="PARENT", attributes=[{"name": "Size", "variation": True}])
        variation = {"id": 3101, "parent_id": 3100, "type": "variation", "status": "publish", "sku": "VIS-1",
                     "purchasable": True, "attributes": [{"name": "Size", "option": "5 lb"}]}
        mp = FakeMP(claimed(target_product_id="3100", variation_id="3101"), {"ok": True, "status": "completed"})
        woo = self.woo(parent, variation)
        cm.execute_visibility_request(mp, woo)
        woo.set_catalog_visibility.assert_called_once_with("3100", "hidden")
        readback = mp.calls[-1]["readback"]
        self.assertEqual((readback["woo_product_id"], readback["woo_variation_id"], readback["attributes_complete"]),
                         ("3100", "3101", True))


class CreationAndPublicationTests(unittest.TestCase):
    def creation(self, visibility, product_type="simple"):
        mp = FakeMP()
        mp.connect = _any_worker(mp)

        def fake_erp(url, auth, method, data):
            if url.endswith("create_or_link_product"):
                return {"message": {"erp_item_code": "ERP-V", "erp_content_name": "ERP-V", "erp_public_title": "Vis",
                                    "erp_publication_status": "Draft", "erp_editorial_hash": "h"}}
            return {"message": {"name": "CCM-V"}}

        erp = SimpleNamespace(base="https://erp.example.test", authorization="tok", request=fake_erp)
        created = {}

        def create(body):
            created["body"] = body
            created["doc"] = {"id": 3005, "sku": body["sku"], "status": "draft", "name": body["name"],
                              "catalog_visibility": body.get("catalog_visibility"), "meta_data": body["meta_data"]}
            return created["doc"]

        woo = SimpleNamespace(find_by_source_or_sku=Mock(return_value=None), create_simple_draft=Mock(side_effect=create),
                              get_product=Mock(side_effect=lambda pid: created["doc"]))
        payload = {"public_title": "Vis", "sku": "VIS-NEW", "erp_item_code": "ERP-V", "source_key": "mushroomprocess:t:ecommerce:5",
                   "uom": "Nos", "category": "Grain", "price": "12.00",
                   "currency": "USD", "tax_class": "pending_erp_review", "product_type": product_type}
        if product_type == "variation":
            payload["parent_woo_id"] = "3100"
        if visibility is not None:
            payload["catalog_visibility"] = visibility
        req = {"request_id": "r", "claim_token": "t", "idempotency_key": "k", "ecommerce_id": 5, "payload": payload}
        result = cm.execute_new_product_request(mp, erp, woo, req)
        return created.get("body"), result, mp

    def test_declared_visibility_is_carried_into_the_draft(self):
        body, result, mp = self.creation("search")
        self.assertEqual((body["status"], body["catalog_visibility"]), ("draft", "search"))
        self.assertEqual(result["result"]["woo_catalog_visibility"], "search")
        readback = [c for c in mp.calls if c.get("source") == "product_creation"]
        self.assertEqual(readback[0]["results"][0]["catalog_visibility"], "search")
        body, _, _ = self.creation(None)
        self.assertEqual(body["catalog_visibility"], "hidden")
        body, result, _ = self.creation("hidden", "variation")
        self.assertIsNone(body)
        self.assertEqual(result["status"], "failed")
        self.assertIn("link verification", result["error"])
        body, result, _ = self.creation("private")
        self.assertIsNone(body)
        self.assertEqual(result["status"], "failed")

    def test_stock_readback_reports_visibility_and_never_fails_stock(self):
        active = [{"ecommerce_id": 101, "woo_id": 3001}, {"ecommerce_id": 102, "woo_id": 3101, "parent_woo_id": 3100}]
        receipt = {"products": [
            {"woo_id": 3001, "woo_status": "publish", "type": "simple", "purchasable": True, "catalog_visibility": "hidden"},
            {"woo_id": 3101, "woo_status": "publish", "type": "variation", "purchasable": True,
             "catalog_visibility": "visible", "parent_status": "publish", "attributes_complete": True}]}
        mp = FakeMP({"ok": True, "updated": 2})
        self.assertEqual(cm.record_stock_visibility(mp, "danks.store", active, receipt, "pub")["updated"], 2)
        rows = mp.calls[0]["results"]
        self.assertEqual(mp.calls[0]["source"], "stock_publication")
        self.assertEqual(rows[1], {"ecommerce_id": 102, "woo_product_id": "3100", "woo_variation_id": "3101",
                                   "catalog_visibility": "visible", "product_type": "variation", "status": "publish",
                                   "purchasable": True, "parent_status": "publish", "attributes_complete": True})
        # An older plugin without visibility is skipped; database errors are reported, not raised.
        self.assertEqual(cm.record_stock_visibility(FakeMP(), "danks.store", active,
                                                    {"products": [{"woo_id": 3001}]}, "pub"), {"updated": 0})
        broken = SimpleNamespace(connect=Mock(side_effect=RuntimeError("function does not exist")))
        self.assertIn("RuntimeError", cm.record_stock_visibility(broken, "danks.store", active, receipt, "pub")["error"])

    def test_editorial_publication_protects_visibility(self):
        self.assertIn("catalog_visibility", catalog_publication.PROTECTED_WOO_FIELDS)

    def test_woo_plugin_reads_but_never_writes_visibility(self):
        php = (ROOT / "wordpress/dank-mu-plugins/rootedops-fulfillment.php").read_text()
        self.assertIn("'catalog_visibility' => $fresh_owner ? $fresh_owner->get_catalog_visibility()", php)
        self.assertIn("'attributes_complete'", php)
        self.assertNotIn("set_catalog_visibility", php)


class RunnerTests(unittest.TestCase):
    def test_runner_requires_explicit_live_write_confirmation(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as stream:
                json.dump({"mp_dsn": "service=unused", "woo_origin": "https://shop.example.test",
                           "woo_authorization": "Basic unused", "site_key": "danks.store"}, stream)
            self.assertEqual(runner.main(["--config", str(path)]), 2)

    def test_runner_client_refuses_non_numeric_identity(self):
        client = runner.WooVisibility({"woo_origin": "https://shop.example.test", "woo_authorization": "x"})
        for bad in ("3001/../1", "0", "-1", "abc"):
            with self.assertRaises(ValueError):
                client.get_product(bad)


if __name__ == "__main__":
    unittest.main()
