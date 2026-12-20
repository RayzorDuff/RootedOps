"""Reviewed storefront publication and editorial-check requests (MushroomProcess migration 098).

Unit tests use fakes. The integration test runs the full product workflow
(creation, verification, canonical content, reviewed publication, activation,
stock cohort) against a disposable MushroomProcess PostgreSQL database with
migration 098 when ROOTEDOPS_MP_TEST_PGDATABASE names it; otherwise skipped.
Synthetic lawful gourmet fixtures only. The recurring publisher for active
products is tested separately in test_commerce_catalog_publication.py.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("catalog_request_fixtures", ROOT / "tests/test_commerce_catalog_requests.py")
fx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fx)
cm, cli = fx.cm, fx.cli

SITE = fx.SITE
SOURCE = "mushroomprocess:danks.store:ecommerce:601"
CONTENT = {
    "name": "MP-CH-601", "item": "MP-CH-601", "source_key": SOURCE, "publication_status": "Published",
    "public_title": "Chestnut Gourmet Fruiting Block", "short_description": "Synthetic lawful fruiting block.",
    "full_description": "<div><p>Grows chestnut mushrooms.</p></div>",
    "seo_title": "Chestnut Fruiting Block", "seo_description": "Synthetic SEO description.",
}


def woo_draft(**extra):
    doc = {"id": 5601, "type": "simple", "sku": "MP-CH-601", "name": "Chestnut Gourmet Fruiting Block",
           "status": "draft", "catalog_visibility": "hidden", "purchasable": True, "regular_price": "15.00",
           "description": "", "short_description": "", "tax_status": "none", "tax_class": "",
           "manage_stock": True, "stock_quantity": 0, "stock_status": "outofstock", "backorders": "no",
           "images": [{"id": 77, "src": "https://woo.example.test/chestnut.jpg"}],
           "categories": [{"id": 3, "name": "Fruiting Blocks"}],
           "meta_data": [{"key": "_rootedops_source_key", "value": SOURCE}]}
    doc.update(extra)
    return doc


def pub_request(kind="publish_product", **extra):
    req = {"request_id": "55555555-5555-5555-5555-555555555555", "claim_token": "66666666-6666-6666-6666-666666666666",
           "ecommerce_id": 601, "request_kind": kind, "provider": "woocommerce", "site_key": SITE,
           "target_product_id": "5601", "target_variation_id": None, "sku": "MP-CH-601",
           "erp_item_code": "MP-CH-601", "source_key": SOURCE,
           "intended_visibility": "hidden" if kind == "publish_product" else None,
           "attempt": 1, "reconcile_only": False, "status": "claimed"}
    req.update(extra)
    return req


class PubWoo(fx.FakeWoo):
    """Applies PUTs like WooCommerce; ``lose_update`` loses the response after storing."""

    def __init__(self, products=None, *, lose_update=False, update_error=None, mutate=None):
        super().__init__(products)
        self.updates = []
        self.lose_update, self.update_error, self.mutate = lose_update, update_error, mutate

    def update_publication(self, product_id, body):
        if self.update_error:
            raise self.update_error
        doc = self.products[int(product_id)]
        self.updates.append(copy.deepcopy(body))
        for key, value in body.items():
            if key == "meta_data":
                for row in value:
                    doc["meta_data"] = [m for m in doc["meta_data"] if m["key"] != row["key"]] + [dict(row)]
            else:
                doc[key] = value
        if self.mutate:
            self.mutate(doc)
        if self.lose_update:
            raise TimeoutError("response lost after WooCommerce stored the update")
        return dict(doc)


class PubErp(fx.FakeErp):
    def __init__(self, content=None, prices=("15.00",), **kw):
        super().__init__(**kw)
        self.content = dict(CONTENT, **(content or {}))
        self.prices = list(prices)

    def get_content(self, code):
        return dict(self.content) if code == self.content["item"] else None

    def get_item_prices(self, code, price_list):
        return [{"name": f"IP-{i}", "price_list_rate": p, "currency": "USD"} for i, p in enumerate(self.prices)]


def settled(mp):
    return [c for c in mp.calls if c["action"] in ("complete_publication", "fail_publication",
                                                   "mark_publication_uncertain")]


class PublicationTests(unittest.TestCase):
    def run_one(self, woo, erp, req=None):
        mp = fx.FakeMP()
        outcome = cm.execute_publication_request(mp, erp, woo, req or pub_request())
        return mp, outcome

    def test_publish_writes_only_content_seo_status_and_visibility(self):
        woo = PubWoo({5601: woo_draft()})
        mp, outcome = self.run_one(woo, PubErp())
        self.assertEqual("completed", outcome["status"])
        body = woo.updates[0]
        self.assertEqual({"description", "short_description", "meta_data", "status"}, set(body))
        self.assertEqual("publish", body["status"])
        self.assertEqual({"_rootedops_seo_title", "_rootedops_seo_description"}, {m["key"] for m in body["meta_data"]})
        product = woo.products[5601]
        self.assertEqual(("15.00", "none", 0, 77), (product["regular_price"], product["tax_status"],
                                                   product["stock_quantity"], product["images"][0]["id"]))
        self.assertEqual("complete_publication", settled(mp)[0]["action"])
        result = settled(mp)[0]["result"]
        self.assertEqual(("publish", "hidden", "in_sync", True, True),
                         (result["woo_status"], result["catalog_visibility"], result["editorial_drift_status"],
                          result["price_matches"], result["woo_written"]))
        self.assertEqual({"woo_product_id": "5601", "catalog_visibility": "hidden", "product_type": "simple",
                          "status": "publish", "purchasable": True}, result["visibility_readback"])

    def test_visible_intent_is_applied_and_repeat_is_idempotent(self):
        woo = PubWoo({5601: woo_draft()})
        self.run_one(woo, PubErp(), pub_request(intended_visibility="visible"))
        self.assertEqual("visible", woo.updates[0]["catalog_visibility"])
        mp, outcome = self.run_one(woo, PubErp(), pub_request(intended_visibility="visible"))
        self.assertEqual("completed", outcome["status"])
        self.assertEqual(1, len(woo.updates))
        self.assertFalse(settled(mp)[0]["result"]["woo_written"])

    def test_draft_erp_content_is_refused_without_writes(self):
        woo = PubWoo({5601: woo_draft()})
        _, outcome = self.run_one(woo, PubErp({"publication_status": "Draft"}))
        self.assertEqual("failed", outcome["status"])
        self.assertIn("ERPNext content is Draft", outcome["error"])
        self.assertEqual([], woo.updates)

    def test_price_mismatch_or_ambiguous_price_is_refused_without_writes(self):
        for prices, text in ((("16.00",), "ERPNext Item Price 16.00"), ((), "no single ERPNext selling price"),
                             (("15.00", "14.00"), "no single ERPNext selling price")):
            with self.subTest(prices=prices):
                woo = PubWoo({5601: woo_draft()})
                _, outcome = self.run_one(woo, PubErp(prices=prices))
                self.assertEqual("failed", outcome["status"])
                self.assertIn(text, outcome["error"])
                self.assertEqual([], woo.updates)

    def test_identity_mismatch_is_refused(self):
        for change in ({"sku": "OTHER"}, {"meta_data": []}, {"type": "variable"}, {"id": 9999}):
            with self.subTest(change=change):
                woo = PubWoo({5601: woo_draft(**change)})
                _, outcome = self.run_one(woo, PubErp())
                self.assertEqual("failed", outcome["status"])
                self.assertEqual([], woo.updates)
        _, outcome = self.run_one(PubWoo({5601: woo_draft()}), PubErp({"source_key": "other"}))
        self.assertIn("different source key", outcome["error"])

    def test_lost_response_is_uncertain_then_reconciled_without_double_effects(self):
        woo = PubWoo({5601: woo_draft()}, lose_update=True)
        _, outcome = self.run_one(woo, PubErp())
        self.assertEqual("uncertain", outcome["status"])
        woo.lose_update = False
        _, outcome = self.run_one(woo, PubErp(), pub_request(reconcile_only=True))
        self.assertEqual("completed", outcome["status"])
        self.assertEqual(1, len(woo.updates))

    def test_definite_refusal_fails_and_server_error_is_uncertain(self):
        _, outcome = self.run_one(PubWoo({5601: woo_draft()}, update_error=fx.http_error(400)), PubErp())
        self.assertEqual("failed", outcome["status"])
        _, outcome = self.run_one(PubWoo({5601: woo_draft()}, update_error=fx.http_error(502)), PubErp())
        self.assertEqual("uncertain", outcome["status"])
        woo = PubWoo({5601: woo_draft()})
        woo.read_error = fx.http_error(503)
        _, outcome = self.run_one(woo, PubErp())
        self.assertEqual("uncertain", outcome["status"])

    def test_change_to_unowned_fields_fails(self):
        woo = PubWoo({5601: woo_draft()}, mutate=lambda doc: doc.update(regular_price="9.00"))
        _, outcome = self.run_one(woo, PubErp())
        self.assertEqual("failed", outcome["status"])
        self.assertIn("regular_price", outcome["error"])

    def test_editorial_check_is_read_only(self):
        woo = PubWoo({5601: woo_draft(status="publish", name="Edited in Woo")})
        mp, outcome = self.run_one(woo, PubErp({"publication_status": "Draft"}), pub_request("editorial_check"))
        self.assertEqual("completed", outcome["status"])
        self.assertEqual([], woo.updates)
        result = settled(mp)[0]["result"]
        self.assertEqual(("drift_detected", False, "Draft"), (result["editorial_drift_status"], result["woo_written"],
                                                              result["erp_publication_status"]))
        self.assertIn("title", result["changed_fields"])

    def test_run_processes_publication_after_creation_requests(self):
        woo = PubWoo({5601: woo_draft()})
        mp = fx.FakeMP(publication=[pub_request()], publication_recovered=1)
        summary = cm.process_catalog_requests(mp, PubErp(), woo, site=SITE, limit=5)
        self.assertEqual(1, summary["recovered"])
        self.assertEqual([("publish_product", "pending", "completed")],
                         [(r["request_kind"], r["mode"], r["status"]) for r in summary["processed"]])
        self.assertEqual(["recover_stale", "claim_request", "claim_request", "recover_publication",
                          "claim_publication", "complete_publication", "claim_publication",
                          "claim_publication"], mp.actions())
        peek = cm.preview_catalog_requests(fx.FakeMP(publication=[pub_request()]), site=SITE)
        self.assertEqual(["publish_product"], [r["request_kind"] for r in peek["publication"]])

    def test_rest_client_publication_write_is_restricted(self):
        calls = []

        def fake(base, auth, path, method="GET", body=None):
            calls.append((path, method, body))
            return {"data": []} if path.startswith("/api/") else {"id": 1}

        config = {"woo_origin": "https://woo.example.test", "woo_authorization": "Basic x",
                  "erp_origin": "https://erp.example.test", "erp_authorization": "token x"}
        woo, erp = cli.WooCatalog(config, call=fake), cli.ErpCatalog(config, call=fake)
        woo.update_publication(5, {"status": "publish", "catalog_visibility": "hidden"})
        self.assertEqual(("/wp-json/wc/v3/products/5", "PUT"), calls[-1][:2])
        for body in ({"regular_price": "1"}, {"status": "draft"}, {"tax_status": "none"}, {},
                     {"meta_data": [{"key": "_rootedops_source_key", "value": "x"}]}):
            with self.assertRaises(ValueError):
                woo.update_publication(5, body)
        erp.get_item_prices("MP-CH-601", "Standard Selling")
        path = calls[-1][0]
        self.assertTrue(path.startswith("/api/resource/Item%20Price?"))
        self.assertIn("MP-CH-601", path)
        self.assertEqual("GET", calls[-1][1])


@unittest.skipUnless(os.environ.get("ROOTEDOPS_MP_TEST_PGDATABASE") and shutil.which("psql"),
                     "set ROOTEDOPS_MP_TEST_PGDATABASE to a disposable MushroomProcess database with migration 098")
class PublicationWorkflowIntegrationTest(unittest.TestCase):
    """Create -> verify -> content -> publish -> activate -> stock cohort, hidden and visible."""

    def setUp(self):
        os.environ["PGDATABASE"] = os.environ["ROOTEDOPS_MP_TEST_PGDATABASE"]
        self.db = fx.PsqlMP()
        if self.db.sql("SELECT to_regclass('public.mp_catalog_publication_requests') IS NOT NULL") != "t":
            self.skipTest("migration 098 is not installed")
        cm.refresh_item_groups(self.db, fx.ItemGroupTests.Erp([{"name": "Fruiting Blocks", "parent_item_group": "Products"}]),
                               site=SITE)
        # Disposable test database only: settle work left by other tests so runs observe only this test.
        self.db.sql("UPDATE public.mp_catalog_publication_requests SET status = 'cancelled', claim_token = NULL "
                    "WHERE status IN ('pending', 'claimed', 'uncertain')", role=None)
        self.db.sql("UPDATE public.mp_catalog_requests SET status = 'cancelled', claim_token = NULL "
                    "WHERE status IN ('pending', 'claimed', 'uncertain')", role=None)

    def operator(self, body):
        return json.loads(self.db.sql("SELECT public.mp_catalog_operator('" + json.dumps(body).replace("'", "''")
                                      + "'::jsonb)", role="mp_catalog_operator"))

    def rev(self, ec):
        return int(self.db.sql(f"SELECT revision FROM public.mp_catalog_mappings WHERE ecommerce_id = {ec}"))

    def new_mapping(self, visibility):
        tag = os.urandom(4).hex().upper()
        ec = int(self.db.sql(f"""
            WITH loc AS (INSERT INTO public.locations(name, active, type) VALUES ('Pub Test {tag}', true, 'Storage') RETURNING nocopk),
                 st AS (INSERT INTO public.strains(strain_id, species_strain, active) VALUES ('STR-P-{tag}', 'Chestnut (synthetic)', true) RETURNING nocopk),
                 it AS (INSERT INTO public.items(item_id, name, category, active, default_unit_size)
                        VALUES ('GOURMET-P-{tag}', 'Synthetic fruiting block', 'fruiting_block', true, '5 lb') RETURNING nocopk),
                 pr AS (INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by, net_weight_oz)
                        SELECT 'P-PROD-{tag}', it.nocopk, st.nocopk, loc.nocopk, CURRENT_DATE + 30, 80 FROM it, st, loc RETURNING item_id, strain_id)
            SELECT (public.mp_catalog_operator(jsonb_build_object('action', 'create_draft', 'operator', 'pub-test',
                    'request_key', 'pub-test-{tag}', 'item_id', item_id, 'strain_id', strain_id, 'status', '',
                    'provider', 'woocommerce', 'site_key', '{SITE}')))->>'ecommerce_id' FROM pr""", role=None))
        product = {"public_title": "Synthetic Chestnut Block", "price": "15.00", "category": "Fruiting Blocks"}
        if visibility:
            product["catalog_visibility"] = visibility
        self.operator({"action": "request_creation", "operator": "pub-test", "ecommerce_id": ec,
                       "expected_revision": self.rev(ec), "product": product})
        return ec

    def readiness(self, ec):
        return self.operator({"action": "readiness", "ecommerce_id": ec})

    def steps(self, ec):
        return {s["key"]: s["state"] for s in self.readiness(ec)["workflow"]}

    def request_publication(self, ec, reason):
        self.operator({"action": "request_publication", "operator": "pub-test", "ecommerce_id": ec,
                       "expected_revision": self.rev(ec), "reason": reason, "confirm_publication": True})

    def mine(self, run, ec):
        return [(r["mode"], r["status"]) for r in run["processed"] if r["ecommerce_id"] == ec]

    def run_workflow(self, visibility):
        ec = self.new_mapping(visibility)
        intended = visibility or "hidden"
        woo, erp = PubWoo(), fx.FakeErp()
        woo.next_id = 60000 + int.from_bytes(os.urandom(2), "big")  # distinct Woo IDs per run in the shared database
        cm.process_catalog_requests(self.db, erp, woo, site=SITE, limit=5)
        product = woo.products[woo.created[-1]["id"]]
        product.update(description="", short_description="")
        steps = self.steps(ec)
        self.assertEqual(("done", "done", "pending", "pending"),
                         (steps["identity"], steps["visibility"], steps["content"], steps["publication"]))
        self.assertEqual(intended, self.readiness(ec)["visibility"]["intended_visibility"])
        self.assertEqual(intended, product["catalog_visibility"])

        code = product["sku"]
        source = next(m["value"] for m in product["meta_data"] if m["key"] == "_rootedops_source_key")
        price = product["regular_price"]
        # Canonical content still Draft in ERPNext: publication is refused and nothing is written.
        draft_erp = PubErp({"item": code, "name": code, "source_key": source, "publication_status": "Draft"},
                           prices=(price,))
        self.request_publication(ec, "Reviewed content, price and visibility")
        self.assertEqual([("pending", "failed")],
                         self.mine(cm.process_catalog_requests(self.db, draft_erp, woo, site=SITE, limit=5), ec))
        self.assertEqual([], woo.updates)
        self.assertEqual("attention", self.steps(ec)["publication"])

        # Content marked Published in ERPNext; a lost response is reconciled with one write.
        erp_pub = PubErp({"item": code, "name": code, "source_key": source}, prices=(price,))
        self.request_publication(ec, "ERPNext content published after review")
        woo.lose_update = True
        self.assertEqual([("pending", "uncertain")],
                         self.mine(cm.process_catalog_requests(self.db, erp_pub, woo, site=SITE, limit=1), ec))
        woo.lose_update = False
        self.db.next_scheduled_run()
        self.assertEqual([("reconcile", "completed")],
                         self.mine(cm.process_catalog_requests(self.db, erp_pub, woo, site=SITE, limit=5), ec))
        self.assertEqual(1, len(woo.updates))
        self.assertEqual(("publish", intended), (product["status"], product["catalog_visibility"]))
        ready = self.readiness(ec)
        steps = {s["key"]: s["state"] for s in ready["workflow"]}
        self.assertEqual(("done", "done", "done", "done"),
                         (steps["content"], steps["price"], steps["visibility"], steps["publication"]))
        self.assertEqual("ready_with_advisories", steps["activation"])
        self.assertEqual(["tax_unverified"], ready["activation"]["acknowledgement_required"])
        self.assertEqual("draft", ready["lifecycle_state"])

        # Activation is separate and requires acknowledging the advisory tax item.
        self.operator({"action": "activate", "operator": "pub-test", "ecommerce_id": ec, "reason": "Go live",
                       "expected_revision": self.rev(ec), "confirmed_live_impact": True,
                       "acknowledged_warnings": ["tax_unverified"]})
        cohort = json.loads(self.db.sql("SELECT public.mp_catalog_worker('{\"action\":\"active_cohort\",\"provider\":"
                                        "\"woocommerce\",\"site_key\":\"" + SITE + "\"}'::jsonb)"))
        self.assertIn(ec, [r["ecommerce_id"] for r in cohort["active_mappings"]])
        return ec

    def test_hidden_product_workflow(self):
        ec = self.run_workflow(None)
        self.assertIn("no stock has been verified", self.readiness(ec)["storefront"]["detail"])

    def test_visible_product_workflow(self):
        ec = self.run_workflow("visible")
        self.assertEqual("visible", self.readiness(ec)["visibility"]["remote_visibility"])


if __name__ == "__main__":
    unittest.main()
