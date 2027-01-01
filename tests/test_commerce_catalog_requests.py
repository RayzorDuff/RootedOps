"""Catalog creation and link-verification request worker (MushroomProcess migration 096).

Publication requests (migration 098) are tested in test_commerce_catalog_publication.py,
which reuses these fakes.

Unit tests use fakes. The integration test runs against a disposable
MushroomProcess PostgreSQL database that has migration 096 when
ROOTEDOPS_MP_TEST_PGDATABASE names it (psql connection variables apply);
otherwise it is skipped.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/commerce"))

import catalog_mapping as cm

spec = importlib.util.spec_from_file_location("commerce_catalog_requests", ROOT / "scripts/commerce_catalog_requests.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

SITE = "danks.store"
SOURCE = "mushroomprocess:danks.store:ecommerce:501"


def http_error(code):
    return HTTPError("https://woo.example.test/wp-json/wc/v3/products", code, "refused", {}, io.BytesIO(b"{}"))


class FakeMP:
    """Records worker RPC payloads; claim responses are queued per mode."""

    def __init__(self, pending=(), reconcile=(), recovered=0, refuse_complete=None, publication=(),
                 publication_reconcile=(), publication_recovered=0):
        self.calls, self.commits, self.rollbacks = [], 0, 0
        self.queues = {"pending": list(pending), "reconcile": list(reconcile)}
        self.publication = {"pending": list(publication), "reconcile": list(publication_reconcile)}
        self.publication_recovered = publication_recovered
        self.recovered = recovered
        self.refuse_complete = refuse_complete

    def actions(self):
        return [c["action"] for c in self.calls]

    def connect(self):
        mp = self

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params):
                payload = json.loads(params[0])
                mp.calls.append(payload)
                act = payload.get("action")
                if act == "claim_request":
                    queue = mp.queues[payload.get("mode", "pending")]
                    response = queue.pop(0) if queue else {}
                elif act == "claim_publication":
                    queue = mp.publication[payload.get("mode", "pending")]
                    response = queue.pop(0) if queue else {}
                elif act == "recover_stale":
                    response = {"ok": True, "recovered": mp.recovered}
                elif act == "recover_publication":
                    response = {"ok": True, "recovered": mp.publication_recovered}
                elif act == "record_item_groups":
                    response = {"ok": True, "snapshot_id": 7, "group_count": len(payload["item_groups"])}
                elif act == "complete_request" and mp.refuse_complete:
                    raise RuntimeError(mp.refuse_complete)
                else:
                    response = {"ok": True}
                return SimpleNamespace(fetchone=lambda: (response,))

            def commit(self):
                mp.commits += 1

            def rollback(self):
                mp.rollbacks += 1
        return Conn()


class FakeWoo:
    def __init__(self, products=None, *, lose_create=False, create_error=None, read_error=None):
        self.products = {int(k): v for k, v in (products or {}).items()}
        self.variations = {}
        self.created, self.meta_writes = [], []
        self.lose_create, self.create_error, self.read_error = lose_create, create_error, read_error
        self.next_id = 4100

    def find_by_source_or_sku(self, *, source_key, sku, parent_woo_id=None):
        rows = [p for p in self.products.values() if p.get("sku") == sku]
        return dict(rows[0]) if rows else None

    def create_simple_draft(self, body):
        if self.create_error:
            raise self.create_error
        self.next_id += 1
        doc = dict(body, id=self.next_id, purchasable=False)
        self.products[self.next_id] = doc
        self.created.append(doc)
        if self.lose_create:
            raise TimeoutError("response lost after WooCommerce stored the product")
        return dict(doc)

    def get_product(self, product_id):
        if self.read_error:
            raise self.read_error
        return dict(self.products[int(product_id)])

    def get_variation(self, product_id, variation_id):
        if self.read_error:
            raise self.read_error
        return dict(self.variations[int(variation_id)])

    def set_source_key(self, product_id, source_key):
        self.meta_writes.append((str(product_id), source_key))
        doc = self.products[int(product_id)]
        doc["meta_data"] = [m for m in doc.get("meta_data", []) if m["key"] != "_rootedops_source_key"]
        doc["meta_data"].append({"key": "_rootedops_source_key", "value": source_key})
        return dict(doc)


class FakeErp:
    base = "https://erp.example.test"
    authorization = "token synthetic"

    def __init__(self, *, create_error=None, sync_error=None, items=None):
        self.calls = []
        self.create_error, self.sync_error = create_error, sync_error
        self.items = items if items is not None else {}

    def request(self, url, authorization, method, body):
        payload = json.loads(body["payload"])
        name = url.rsplit(".", 1)[-1]
        self.calls.append((name, payload))
        if name == "create_or_link_product":
            if self.create_error:
                raise self.create_error
            code = payload["item_code"]
            self.items.setdefault(code, {"name": code, "item_code": code, "disabled": 0})
            return {"message": {"erp_item_code": code, "erp_content_name": code,
                                "erp_public_title": payload["public_title"], "erp_publication_status": "Draft",
                                "erp_editorial_hash": "erp-hash", "source_key": payload["source_key"]}}
        if self.sync_error:
            raise self.sync_error
        return {"message": {"name": "CCM-" + payload["external_product_id"], "item": payload["item_code"]}}

    def get_item(self, code):
        return self.items.get(code)

    def get_content(self, code):
        return {"name": code, "public_title": "Lions Mane Grain Spawn", "publication_status": "Published"}


def creation_request(**extra):
    req = {
        "request_id": "11111111-1111-1111-1111-111111111111", "claim_token": "22222222-2222-2222-2222-222222222222",
        "idempotency_key": "create_new_product:501:attempt:1", "ecommerce_id": 501, "request_kind": "create_new_product",
        "provider": "woocommerce", "site_key": SITE, "attempt": 1, "reconcile_only": False,
        "payload": {"public_title": "Lions Mane Grain Spawn - 3 lb", "sku": "MP-LM-GRAIN-501",
                    "erp_item_code": "MP-LM-GRAIN-501", "source_key": SOURCE, "uom": "Nos",
                    "category": "Grain Spawn", "price": "24.00", "currency": "USD",
                    "tax_class": "pending_erp_review", "product_type": "simple", "weight_oz": "48",
                    "catalog_visibility": "hidden"},
    }
    req.update(extra)
    return req


def link_request(**payload):
    body = {"sku": "LM-PAST", "external_product_id": "4200", "erp_item_code": "ERP-LM-PAST",
            "proposed_source_key": "mushroomprocess:danks.store:ecommerce:502", "allow_source_key_write": False}
    body.update(payload)
    return {"request_id": "33333333-3333-3333-3333-333333333333", "claim_token": "44444444-4444-4444-4444-444444444444",
            "idempotency_key": "link_existing:502:attempt:1", "ecommerce_id": 502, "request_kind": "link_existing",
            "provider": "woocommerce", "site_key": SITE, "attempt": 1, "payload": {k: v for k, v in body.items() if v is not None}}


def existing_product(meta=None, sku="LM-PAST", **extra):
    doc = {"id": 4200, "type": "simple", "sku": sku, "name": "Lions Mane Pasteurized", "status": "publish",
           "catalog_visibility": "visible", "purchasable": True,
           "meta_data": [{"key": "_rootedops_source_key", "value": meta}] if meta else []}
    doc.update(extra)
    return doc


class CreationTests(unittest.TestCase):
    def test_creation_is_erp_first_draft_only_and_verified(self):
        mp, erp, woo = FakeMP(), FakeErp(), FakeWoo()
        out = cm.execute_new_product_request(mp, erp, woo, creation_request())
        self.assertEqual(out["status"], "completed")
        self.assertEqual([c[0] for c in erp.calls], ["create_or_link_product", "sync_channel_mapping"])
        self.assertEqual(erp.calls[0][1]["idempotency_key"], "create_new_product:501:attempt:1")
        self.assertIs(erp.calls[1][1]["sync_enabled"], False)
        body = woo.created[0]
        self.assertEqual((body["status"], body["stock_quantity"], body["catalog_visibility"], body["tax_status"]),
                         ("draft", 0, "hidden", "none"))
        self.assertIn({"key": "_rootedops_source_key", "value": SOURCE}, body["meta_data"])
        complete = next(c for c in mp.calls if c["action"] == "complete_request")
        result = complete["result"]
        self.assertTrue(result["verified"])
        self.assertEqual((result["sku"], result["external_product_id"], result["erp_item_code"], result["source_key"]),
                         ("MP-LM-GRAIN-501", "4101", "MP-LM-GRAIN-501", SOURCE))
        self.assertEqual(complete["claim_token"], "22222222-2222-2222-2222-222222222222")
        readback = next(c for c in mp.calls if c.get("source") == "product_creation")
        self.assertEqual(readback["results"][0]["woo_product_id"], "4101")

    def test_lost_response_is_reconciled_without_a_duplicate(self):
        mp, erp, woo = FakeMP(), FakeErp(), FakeWoo(lose_create=True)
        first = cm.execute_new_product_request(mp, erp, woo, creation_request())
        self.assertEqual(first["status"], "uncertain")
        self.assertIn("mark_uncertain", mp.actions())
        self.assertNotIn("complete_request", mp.actions())
        woo.lose_create = False
        mp2 = FakeMP()
        again = cm.execute_new_product_request(mp2, erp, woo, creation_request(reconcile_only=True))
        self.assertEqual(again["status"], "completed")
        self.assertEqual(len(woo.products), 1)
        self.assertEqual(len(woo.created), 1)
        self.assertFalse(again["result"]["created"])
        self.assertTrue(again["result"]["reconciled"])

    def test_reconcile_never_creates_when_nothing_is_found(self):
        mp, erp, woo = FakeMP(), FakeErp(), FakeWoo()
        out = cm.execute_new_product_request(mp, erp, woo, creation_request(reconcile_only=True))
        self.assertEqual(out["status"], "failed")
        self.assertIn("Retry Request", out["error"])
        self.assertEqual((woo.created, erp.calls), ([], []))

    def test_definite_woo_rejection_fails_and_server_errors_stay_uncertain(self):
        mp = FakeMP()
        out = cm.execute_new_product_request(mp, FakeErp(), FakeWoo(create_error=http_error(400)), creation_request())
        self.assertEqual(out["status"], "failed")
        self.assertIn("HTTP 400", out["error"])
        self.assertEqual(mp.actions(), ["fail_request"])
        for error in (http_error(502), http_error(429), TimeoutError("timed out"), ConnectionResetError()):
            mp = FakeMP()
            out = cm.execute_new_product_request(mp, FakeErp(), FakeWoo(create_error=error), creation_request())
            self.assertEqual(out["status"], "uncertain", error)
            self.assertEqual(mp.actions(), ["mark_uncertain"])

    def test_sku_owned_by_another_source_key_is_refused(self):
        other = existing_product(meta="ecwid:95802503:product:7", sku="MP-LM-GRAIN-501")
        for meta in ("ecwid:95802503:product:7", None):
            mp, woo = FakeMP(), FakeWoo({4200: existing_product(meta=meta, sku="MP-LM-GRAIN-501")})
            out = cm.execute_new_product_request(mp, FakeErp(), woo, creation_request())
            self.assertEqual(out["status"], "failed")
            self.assertIn("different source key", out["error"])
            self.assertEqual(woo.created, [])
        self.assertTrue(other)

    def test_erp_failure_before_woo_is_a_safe_failure(self):
        mp, woo = FakeMP(), FakeWoo()
        out = cm.execute_new_product_request(mp, FakeErp(create_error=TimeoutError()), woo, creation_request())
        self.assertEqual(out["status"], "failed")
        self.assertIn("no WooCommerce product was created", out["error"])
        self.assertEqual(woo.created, [])

    def test_failure_after_woo_create_is_uncertain(self):
        mp, woo = FakeMP(), FakeWoo()
        out = cm.execute_new_product_request(mp, FakeErp(sync_error=http_error(417)), woo, creation_request())
        self.assertEqual(out["status"], "uncertain")
        self.assertEqual(len(woo.created), 1)
        self.assertNotIn("complete_request", mp.actions())

    def test_invalid_payloads_fail_without_remote_calls(self):
        for change in ({"price": "0"}, {"price": "1.005"}, {"source_key": ""}, {"category": None},
                       {"product_type": "variation", "parent_woo_id": "3100"}, {"catalog_visibility": "private"}):
            req = creation_request()
            req["payload"] = {k: v for k, v in dict(req["payload"], **change).items() if v is not None}
            mp, erp, woo = FakeMP(), FakeErp(), FakeWoo()
            out = cm.execute_new_product_request(mp, erp, woo, req)
            self.assertEqual(out["status"], "failed", change)
            self.assertEqual((erp.calls, woo.created), ([], []))


class LinkTests(unittest.TestCase):
    def erp(self):
        return FakeErp(items={"ERP-LM-PAST": {"name": "ERP-LM-PAST", "item_code": "ERP-LM-PAST", "disabled": 0}})

    def test_matching_identities_complete_verified_and_keep_erp_sync_state(self):
        mp, erp = FakeMP(), self.erp()
        woo = FakeWoo({4200: existing_product(meta="ecwid:95802503:product:4200")})
        out = cm.execute_link_request(mp, erp, woo, link_request())
        self.assertEqual(out["status"], "completed")
        result = next(c for c in mp.calls if c["action"] == "complete_request")["result"]
        self.assertEqual((result["sku"], result["external_product_id"], result["erp_item_code"], result["source_key"]),
                         ("LM-PAST", "4200", "ERP-LM-PAST", "ecwid:95802503:product:4200"))
        self.assertTrue(result["verified"])
        self.assertEqual(result["erp_publication_status"], "Published")
        sync = erp.calls[0][1]
        self.assertNotIn("sync_enabled", sync)
        self.assertNotIn("sync_status", sync)
        self.assertEqual(woo.meta_writes, [])

    def test_mismatches_fail_without_writes(self):
        cases = [
            (existing_product(meta="src:x", sku="OTHER"), {}, "WooCommerce SKU"),
            (existing_product(meta="src:x"), {"erp_item_code": "ERP-MISSING"}, "was not found"),
            (existing_product(meta="src:x"), {"source_key": "src:y"}, "source key"),
            (existing_product(meta="src:x", type="variable"), {}, "variable"),
        ]
        for product, change, expected in cases:
            mp, erp, woo = FakeMP(), self.erp(), FakeWoo({4200: product})
            out = cm.execute_link_request(mp, erp, woo, link_request(**change))
            self.assertEqual(out["status"], "failed", change)
            self.assertIn(expected, out["error"])
            self.assertEqual((erp.calls, woo.meta_writes), ([], []))

    def test_source_key_write_requires_confirmation(self):
        mp, erp, woo = FakeMP(), self.erp(), FakeWoo({4200: existing_product()})
        out = cm.execute_link_request(mp, erp, woo, link_request())
        self.assertEqual(out["status"], "failed")
        self.assertIn("Confirm the source-key write", out["error"])
        self.assertEqual(woo.meta_writes, [])
        mp = FakeMP()
        out = cm.execute_link_request(mp, erp, woo, link_request(allow_source_key_write=True))
        self.assertEqual(out["status"], "completed")
        self.assertEqual(woo.meta_writes, [("4200", "mushroomprocess:danks.store:ecommerce:502")])
        self.assertEqual(out["result"]["source_key"], "mushroomprocess:danks.store:ecommerce:502")

    def test_variation_source_key_is_read_from_the_parent(self):
        parent = existing_product(meta="ecwid:1:product:4200", sku="", type="variable")
        woo = FakeWoo({4200: parent})
        woo.variations[4201] = {"id": 4201, "parent_id": 4200, "sku": "LM-PAST", "status": "publish", "meta_data": []}
        mp = FakeMP()
        out = cm.execute_link_request(mp, self.erp(), woo, link_request(external_variation_id="4201"))
        self.assertEqual(out["status"], "completed")
        self.assertEqual((out["result"]["external_variation_id"], out["result"]["source_key"]),
                         ("4201", "ecwid:1:product:4200"))

    def test_read_errors_and_mp_refusal(self):
        woo = FakeWoo({4200: existing_product(meta="src:x")}, read_error=TimeoutError())
        self.assertEqual(cm.execute_link_request(FakeMP(), self.erp(), woo, link_request())["status"], "uncertain")
        woo = FakeWoo({4200: existing_product(meta="src:x")}, read_error=http_error(404))
        self.assertEqual(cm.execute_link_request(FakeMP(), self.erp(), woo, link_request())["status"], "failed")
        mp = FakeMP(refuse_complete="duplicate key value violates unique constraint")
        out = cm.execute_link_request(mp, self.erp(), FakeWoo({4200: existing_product(meta="src:x")}), link_request())
        self.assertEqual(out["status"], "failed")
        self.assertIn("refused the verified identities", out["error"])


class RunTests(unittest.TestCase):
    def test_preview_rolls_back_every_claim(self):
        mp = FakeMP(pending=[creation_request()], reconcile=[link_request()], recovered=1)
        peek = cm.preview_catalog_requests(mp, site=SITE, limit=5)
        self.assertEqual(peek["would_recover"], 1)
        self.assertEqual([r["request_kind"] for r in peek["pending"] + peek["reconcile"]],
                         ["create_new_product", "link_existing"])
        self.assertEqual((mp.commits, mp.rollbacks), (0, 1))

    def test_run_order_and_summary(self):
        woo = FakeWoo({4200: existing_product(meta="src:x")})
        erp = FakeErp(items={"ERP-LM-PAST": {"item_code": "ERP-LM-PAST", "disabled": 0}})
        mp = FakeMP(pending=[creation_request()], reconcile=[link_request()], recovered=2)
        summary = cm.process_catalog_requests(mp, erp, woo, site=SITE, limit=5)
        self.assertEqual(summary["recovered"], 2)
        self.assertEqual([(r["mode"], r["status"]) for r in summary["processed"]],
                         [("pending", "completed"), ("reconcile", "completed")])
        claims = [c.get("mode") for c in mp.calls if c["action"] == "claim_request"]
        self.assertEqual(claims, ["pending", "pending", "reconcile", "reconcile"])
        self.assertEqual(mp.calls[0]["action"], "recover_stale")
        limited = cm.process_catalog_requests(FakeMP(pending=[creation_request(), creation_request()]), FakeErp(),
                                              FakeWoo(), site=SITE, limit=1)
        self.assertEqual(len(limited["processed"]), 1)

    def test_cli_previews_unless_live_writes_are_confirmed(self):
        config = {"mp_dsn": "dbname=x", "woo_origin": "https://woo.example.test", "woo_authorization": "Basic x",
                  "erp_origin": "https://erp.example.test", "erp_authorization": "token x", "site_key": SITE}
        with patch.object(cli, "read_private_json", return_value=config), \
                patch.object(cli, "preview_catalog_requests", return_value={"pending": []}) as preview, \
                patch.object(cli, "process_catalog_requests") as process, \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(cli.main(["--config", "/nonexistent"]), 0)
        process.assert_not_called()
        preview.assert_called_once()
        self.assertEqual(json.loads(out.getvalue())["status"], "preview")
        with patch.object(cli, "read_private_json", return_value=config), \
                patch.object(cli, "process_catalog_requests",
                             return_value={"recovered": 0, "processed": [{"status": "uncertain"}]}), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(cli.main(["--config", "/nonexistent", "--confirm-live-writes"]), 1)
        self.assertEqual(json.loads(out.getvalue())["status"], "attention")

    def test_rest_clients(self):
        calls = []

        def fake(base, auth, path, method="GET", body=None):
            calls.append((base, path, method, body))
            if path.startswith("/api/resource/Item/"):
                raise http_error(404)
            if "sku=" in path:
                return [{"id": 9, "sku": "MP-X"}, {"id": 10, "sku": "MP-X-2"}]
            return {"id": 9}

        config = {"woo_origin": "https://woo.example.test", "woo_authorization": "Basic x",
                  "erp_origin": "https://erp.example.test", "erp_authorization": "token x"}
        woo, erp = cli.WooCatalog(config, call=fake), cli.ErpCatalog(config, call=fake)
        self.assertEqual(woo.find_by_source_or_sku(source_key="s", sku="MP-X")["id"], 9)
        self.assertIn("sku=MP-X&status=any", calls[-1][1])
        woo.set_source_key(9, "s")
        self.assertEqual(calls[-1][2:], ("PUT", {"meta_data": [{"key": "_rootedops_source_key", "value": "s"}]}))
        with self.assertRaises(ValueError):
            woo.create_simple_draft({"status": "publish"})
        with self.assertRaises(ValueError):
            woo.get_product("09")
        self.assertIsNone(erp.get_item("A/B"))
        self.assertTrue(calls[-1][1].endswith("/Item/A%2FB"))
        with self.assertRaises(ValueError):
            erp.request("https://elsewhere.example.test/api/method/x", "t", "POST", {})


class StorefrontCategoryTests(unittest.TestCase):
    ROWS = [{"id": 15, "name": "Growing &amp; Kits", "parent": 0}, {"id": 16, "name": "Oyster", "parent": 15},
            {"id": 17, "name": "Loop", "parent": 17}]

    class MP(FakeMP):
        """Answers the two category actions of migration 106."""
        due, old = True, False

        def connect(self):
            conn, mp = super().connect(), self

            class Categories(type(conn)):
                def execute(self, sql, params):
                    payload = json.loads(params[0])
                    if payload["action"].endswith("storefront_categories"):
                        if mp.old:
                            raise RuntimeError(f"Unsupported mp_catalog_worker action: {payload['action']}")
                        mp.calls.append(payload)
                        return SimpleNamespace(fetchone=lambda: ({"ok": True, "due": mp.due},))
                    return super().execute(sql, params)
            return Categories()

    def refresh(self, mp, rows=None):
        woo = SimpleNamespace(list_categories=lambda: self.ROWS if rows is None else rows)
        return cm.refresh_storefront_categories(mp, woo, site=SITE)

    def test_names_are_readable_and_nested(self):
        mp = self.MP()
        self.assertEqual(3, self.refresh(mp))
        self.assertEqual([{"id": 15, "name": "Growing & Kits", "path": "Growing & Kits"},
                          {"id": 16, "name": "Oyster", "path": "Growing & Kits > Oyster"},
                          {"id": 17, "name": "Loop", "path": "Loop"}], mp.calls[-1]["categories"])

    def test_nothing_is_read_or_replaced_without_need(self):
        mp = self.MP()
        with self.assertRaisesRegex(ValueError, "previous list is kept"):
            self.refresh(mp, rows=[])
        self.assertEqual(["claim_storefront_categories"], mp.actions())
        mp.due = False
        self.assertIsNone(cm.refresh_storefront_categories(mp, None, site=SITE))
        mp.old = True  # MushroomProcess without migration 106
        self.assertIsNone(cm.refresh_storefront_categories(mp, None, site=SITE))

    def test_every_page_is_read(self):
        paths = []

        def call(base, auth, path, method="GET", body=None):
            paths.append(path)
            return [{"id": i} for i in range(100 if "page=1&" in path else 5)]
        woo = cli.WooCatalog({"woo_origin": "https://woo.example.test", "woo_authorization": "Basic x"}, call=call)
        self.assertEqual(105, len(woo.list_categories()))
        self.assertEqual(2, len(paths))

    def test_a_new_product_gets_the_chosen_categories_and_search_texts(self):
        mp, erp, woo = FakeMP(), FakeErp(), FakeWoo()
        request = creation_request()
        request["payload"].update(woo_categories=[{"id": 16, "name": "Oyster"}], seo_title="Kit", seo_description="Grow it")
        self.assertEqual("completed", cm.execute_new_product_request(mp, erp, woo, request)["status"])
        self.assertEqual([{"id": 16}], woo.created[0]["categories"])
        sent = [json.dumps(call) for call in erp.calls]
        self.assertTrue(any('"seo_title": "Kit"' in call and '"seo_description": "Grow it"' in call for call in sent), sent)
        woo = FakeWoo()
        cm.execute_new_product_request(FakeMP(), FakeErp(), woo, creation_request())
        self.assertNotIn("categories", woo.created[0])


class ItemGroupTests(unittest.TestCase):
    class Erp:
        def __init__(self, rows):
            self.rows, self.limits = rows, []

        def list_leaf_item_groups(self, limit):
            self.limits.append(limit)
            return self.rows

    def test_refresh_records_leaf_groups_only(self):
        mp = FakeMP()
        erp = self.Erp([{"name": "Products", "parent_item_group": "All Item Groups", "is_group": 0},
                        {"name": " Consumable ", "parent_item_group": "", "is_group": 0}])
        result = cm.refresh_item_groups(mp, erp, site=SITE)
        self.assertEqual(result, {"snapshot_id": 7, "group_count": 2, "groups": ["Consumable", "Products"]})
        self.assertEqual(erp.limits, [cm.MAX_ITEM_GROUPS + 1])
        self.assertEqual(mp.actions(), ["record_item_groups"])
        self.assertEqual(mp.calls[0]["item_groups"],
                         [{"name": "Products", "parent": "All Item Groups"}, {"name": "Consumable", "parent": None}])
        self.assertEqual((mp.calls[0]["provider"], mp.calls[0]["site_key"]), ("woocommerce", SITE))

    def test_refresh_refuses_empty_truncated_or_malformed_lists(self):
        for rows in ([], None, [{"name": ""}], [{"parent_item_group": "x"}], [{"name": "Group", "is_group": 1}],
                     [{"name": f"G{i}"} for i in range(cm.MAX_ITEM_GROUPS + 1)]):
            mp = FakeMP()
            with self.assertRaises(ValueError, msg=str(rows)[:40]):
                cm.refresh_item_groups(mp, self.Erp(rows), site=SITE)
            self.assertEqual(mp.calls, [], "nothing is recorded")

    def test_erp_query_is_a_read_only_leaf_filter(self):
        calls = []

        def fake(base, auth, path, method="GET", body=None):
            calls.append((path, method, body))
            return {"data": [{"name": "Products"}]}

        erp = cli.ErpCatalog({"erp_origin": "https://erp.example.test", "erp_authorization": "token x"}, call=fake)
        self.assertEqual(erp.list_leaf_item_groups(limit=501), [{"name": "Products"}])
        path, method, body = calls[0]
        self.assertEqual((method, body), ("GET", None))
        self.assertTrue(path.startswith("/api/resource/Item%20Group?"))
        from urllib.parse import parse_qs, urlsplit
        query = parse_qs(urlsplit(path).query)
        self.assertEqual(json.loads(query["filters"][0]), [["is_group", "=", 0]])
        self.assertEqual(query["limit_page_length"], ["501"])

    def test_cli_refresh_processes_no_request(self):
        config = {"mp_dsn": "dbname=x", "woo_origin": "https://woo.example.test", "woo_authorization": "Basic x",
                  "erp_origin": "https://erp.example.test", "erp_authorization": "token x", "site_key": SITE}
        with patch.object(cli, "read_private_json", return_value=config), \
                patch.object(cli, "refresh_item_groups", return_value={"snapshot_id": 3, "group_count": 6, "groups": []}) as refresh, \
                patch.object(cli, "process_catalog_requests") as process, \
                patch.object(cli, "preview_catalog_requests") as preview, \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(cli.main(["--config", "/nonexistent", "--refresh-item-groups"]), 0)
        refresh.assert_called_once()
        process.assert_not_called()
        preview.assert_not_called()
        self.assertEqual(json.loads(out.getvalue())["status"], "item_groups_recorded")
        with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
            cli.main(["--config", "/nonexistent", "--refresh-item-groups", "--confirm-live-writes"])


class PsqlMP:
    """Runs each worker call through psql as the restricted mp_catalog_worker role."""

    def __init__(self, role="mp_catalog_worker"):
        self.role = role

    def sql(self, statement, role=None):
        prefix = f"SET ROLE {role};" if role else ""
        out = subprocess.run(["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", prefix + statement],
                             capture_output=True, text=True, check=False)
        if out.returncode:
            raise RuntimeError(out.stderr.strip())
        return out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ""

    def next_scheduled_run(self):
        """Disposable test database only: age claims as if the next scheduled run (a minute later) had come.

        Since MushroomProcess 099 a request is reconciled at most once per run.
        """
        for table in ("mp_catalog_requests", "mp_catalog_publication_requests", "mp_catalog_visibility_requests"):
            self.sql(f"UPDATE public.{table} SET claimed_at = claimed_at - interval '1 minute' "
                     "WHERE status = 'uncertain' AND claimed_at IS NOT NULL", role=None)

    def connect(self):
        mp = self

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, statement, params):
                literal = "'" + params[0].replace("'", "''") + "'"
                value = mp.sql(statement.replace("%s", literal), role=mp.role)
                return SimpleNamespace(fetchone=lambda: (json.loads(value) if value else None,))

            def commit(self):
                pass
        return Conn()


@unittest.skipUnless(os.environ.get("ROOTEDOPS_MP_TEST_PGDATABASE") and shutil.which("psql"),
                     "set ROOTEDOPS_MP_TEST_PGDATABASE to a disposable MushroomProcess database with migration 096")
class LostResponseIntegrationTest(unittest.TestCase):
    """Lost WooCommerce response, then reconciliation: exactly one product, verified identities."""

    def setUp(self):
        os.environ["PGDATABASE"] = os.environ["ROOTEDOPS_MP_TEST_PGDATABASE"]
        self.db = PsqlMP()
        if self.db.sql("SELECT to_regprocedure('public.mp_catalog_worker_074(jsonb)') IS NOT NULL") != "t":
            self.skipTest("migration 096 is not installed")
        tag = os.urandom(4).hex().upper()
        if self.db.sql("SELECT to_regprocedure('public.mp_catalog_worker_096(jsonb)') IS NOT NULL") == "t":
            # Migration 097: creation requests need the Item Group in the latest ERPNext snapshot.
            cm.refresh_item_groups(self.db, ItemGroupTests.Erp([{"name": "Grain Spawn", "parent_item_group": "Products"}]),
                                   site=SITE)
        self.ec = int(self.db.sql(f"""
            WITH loc AS (INSERT INTO public.locations(name, active, type) VALUES ('Worker Test {tag}', true, 'Storage') RETURNING nocopk),
                 st AS (INSERT INTO public.strains(strain_id, species_strain, active) VALUES ('STR-W-{tag}', 'Lions Mane (synthetic)', true) RETURNING nocopk),
                 it AS (INSERT INTO public.items(item_id, name, category, active, default_unit_size)
                        VALUES ('GOURMET-W-{tag}', 'Synthetic grain spawn', 'grain', true, '3 lb') RETURNING nocopk),
                 pr AS (INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by, net_weight_oz)
                        SELECT 'W-PROD-{tag}', it.nocopk, st.nocopk, loc.nocopk, CURRENT_DATE + 30, 48 FROM it, st, loc RETURNING item_id, strain_id)
            SELECT (public.mp_catalog_operator(jsonb_build_object('action', 'create_draft', 'operator', 'worker-test',
                    'request_key', 'worker-test-{tag}', 'item_id', item_id, 'strain_id', strain_id, 'status', '',
                    'provider', 'woocommerce', 'site_key', '{SITE}')))->>'ecommerce_id' FROM pr"""))
        self.db.sql(f"""SELECT public.mp_catalog_operator(jsonb_build_object('action', 'request_creation',
            'operator', 'worker-test', 'ecommerce_id', {self.ec}, 'expected_revision', 1,
            'product', jsonb_build_object('public_title', 'Synthetic Lions Mane Spawn', 'price', '21.00',
            'category', 'Grain Spawn')))""")

    def test_lost_response_then_reconcile(self):
        woo, erp = FakeWoo(lose_create=True), FakeErp()
        # limit=1 stops after the pending attempt so the persisted state can be checked.
        first = cm.process_catalog_requests(self.db, erp, woo, site=SITE, limit=1)
        mine = [r for r in first["processed"] if r["ecommerce_id"] == self.ec]
        self.assertEqual([r["status"] for r in mine], ["uncertain"])
        status = self.db.sql(f"SELECT status || ':' || reconcile_only FROM public.mp_catalog_requests WHERE ecommerce_id = {self.ec}")
        self.assertEqual(status, "uncertain:true")
        woo.lose_create = False
        self.db.next_scheduled_run()
        second = cm.process_catalog_requests(self.db, erp, woo, site=SITE, limit=5)
        mine = [r for r in second["processed"] if r["ecommerce_id"] == self.ec]
        self.assertEqual([(r["mode"], r["status"]) for r in mine], [("reconcile", "completed")])
        self.assertEqual(len(woo.products), 1)
        self.assertEqual(self.db.sql(f"""SELECT (e.external_product_id = '{woo.created[0]['id']}'
              AND m.identity_verified_digest = public.mp_catalog_identity_digest(e.nocopk))::text
            FROM public.ecommerce e JOIN public.mp_catalog_mappings m ON m.ecommerce_id = e.nocopk
            WHERE e.nocopk = {self.ec}"""), "true")
        readiness = json.loads(self.db.sql(f"SELECT public.mp_catalog_readiness({self.ec})"))
        self.assertTrue(readiness["identity"]["verified"])
        self.assertNotIn("request_open", [b["code"] for b in readiness["blockers"]])

    def test_worker_never_claims_a_remote_shutdown(self):
        if self.db.sql("SELECT to_regprocedure('public.mp_catalog_worker_096(jsonb)') IS NOT NULL") != "t":
            self.skipTest("migration 097 is not installed")
        self.db.sql(f"SELECT public.mp_catalog_operator(jsonb_build_object('action', 'cancel_request', 'operator', 'worker-test', "
                    f"'reason', 'test', 'expected_revision', (SELECT revision FROM public.mp_catalog_mappings WHERE ecommerce_id = {self.ec}), "
                    f"'request_id', (SELECT request_id FROM public.mp_catalog_requests WHERE ecommerce_id = {self.ec})))")
        # Reproduce the pre-097 disable of a never-linked draft (test database only), which queues a remote shutdown.
        self.db.sql(f"SELECT public.mp_catalog_operator_074(jsonb_build_object('action', 'disable', 'operator', 'worker-test', "
                    f"'reason', 'Stop', 'confirmed_live_impact', true, 'ecommerce_id', {self.ec}, "
                    f"'expected_revision', (SELECT revision FROM public.mp_catalog_mappings WHERE ecommerce_id = {self.ec})))", role=None)
        summary = cm.process_catalog_requests(self.db, FakeErp(), FakeWoo(), site=SITE, limit=25)
        self.assertNotIn(self.ec, [r["ecommerce_id"] for r in summary["processed"]])
        self.assertEqual(self.db.sql(f"SELECT status FROM public.mp_catalog_requests WHERE ecommerce_id = {self.ec} "
                                     "AND request_kind = 'disable_remote'"), "pending")


if __name__ == "__main__":
    unittest.main()
