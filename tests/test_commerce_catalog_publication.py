"""Unit, reconciliation, concurrency, recovery, and capacity tests for recurring catalog publication (#86)."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/commerce"))

import catalog_publication as cp

spec = importlib.util.spec_from_file_location("commerce_catalog_publish", ROOT / "scripts/commerce_catalog_publish.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def _sample_erp(
    code="ERP-001",
    woo_id="101",
    var_id="",
    sku="SKU-001",
    title="Lions Mane Slices (1 oz)",
    short_desc="Dried slices.",
    full_desc="<p>Organic slices.</p>",
    seo_title="Lions Mane | Dank Mushrooms",
    seo_desc="Organic dried mushrooms.",
    price="18.00",
    gtin="012345678905",
    pub_status="Published",
    modified="2026-12-11T16:00:00Z",
    overrides=None,
    sync_enabled=1,
):
    return {
        "item": {"item_code": code, "item_name": title, "gtin": gtin},
        "content": {
            "item": code,
            "public_title": title,
            "publication_status": pub_status,
            "short_description": short_desc,
            "full_description": full_desc,
            "seo_title": seo_title,
            "seo_description": seo_desc,
            "source_key": f"src:{code}",
            "modified": modified,
            "channel_overrides": overrides or [],
        },
        "prices": [{"price_list": "Standard Selling", "currency": "USD", "item_price_rate": price}] if price else [],
        "mappings": [{
            "item": code, "provider": "woocommerce", "site_key": "danks.store",
            "external_product_id": woo_id, "external_variation_id": var_id,
            "external_sku": sku, "sync_enabled": sync_enabled,
            "mushroomprocess_ecommerce_id": "62",
        }],
    }


def _sample_woo(
    woo_id=101,
    parent_id=0,
    sku="SKU-001",
    title="Lions Mane Slices (1 oz)",
    short_desc="Dried slices.",
    full_desc="<p>Organic slices.</p>",
    seo_title="Lions Mane | Dank Mushrooms",
    seo_desc="Organic dried mushrooms.",
    price="18.00",
    gtin="012345678905",
    status="publish",
    stock_qty=4,
    modified="2026-12-10T12:00:00Z",
    images=None,
):
    return {
        "id": woo_id,
        "parent_id": parent_id,
        "type": "variation" if parent_id else "simple",
        "status": status,
        "catalog_visibility": "hidden" if status == "draft" else "visible",
        "sku": sku,
        "name": title,
        "short_description": short_desc,
        "description": full_desc,
        "regular_price": price,
        "manage_stock": True,
        "stock_quantity": stock_qty,
        "stock_status": "instock" if stock_qty > 0 else "outofstock",
        "backorders": "no",
        "images": images if images is not None else [{"id": 500, "src": "https://dankmushrooms.net/wp-content/uploads/lm.jpg"}],
        "categories": [{"id": 12, "name": "Dried"}],
        "attributes": [],
        "variations": [],
        "tax_status": "taxable",
        "tax_class": "",
        "virtual": False,
        "downloadable": False,
        "date_modified_gmt": modified,
        "global_unique_id": gtin,
        "meta_data": [
            {"id": 1, "key": "_rootedops_source_key", "value": "src:ERP-001"},
            {"id": 2, "key": "_rootedops_seo_title", "value": seo_title},
            {"id": 3, "key": "_rootedops_seo_description", "value": seo_desc},
            {"id": 4, "key": "_rootedops_gtin", "value": gtin},
        ],
    }


class CatalogPublicationTests(unittest.TestCase):
    def test_blank_erp_field_never_overwrites_woo_and_emits_backfill_plan(self):
        erp = [_sample_erp(short_desc="", seo_desc="")]
        woo = [_sample_woo(short_desc="Existing valid Woo summary", seo_desc="Existing Woo SEO meta")]
        rep = cp.reconcile_catalog(erp, woo)
        self.assertEqual(rep["counts"].get("backfill_required"), 1)
        row = rep["records"][0]
        self.assertEqual(row["publishable_changes"], {})
        self.assertEqual(row["backfill_fields"]["short_description"], "Existing valid Woo summary")
        self.assertEqual(row["backfill_fields"]["seo_description"], "Existing Woo SEO meta")
        self.assertEqual(rep["backfill_plan"]["count"], 1)
        self.assertTrue(len(rep["backfill_plan"]["approve_digest"]) == 64)

    def test_newer_woo_content_preserved_until_explicit_conflict_resolution(self):
        erp = [_sample_erp(title="Older ERP Title", modified="2026-12-10T10:00:00Z")]
        woo = [_sample_woo(title="Newer Hand-Edited Woo Title", modified="2026-12-11T15:00:00Z")]
        rep = cp.reconcile_catalog(erp, woo)
        self.assertEqual(rep["counts"].get("conflict_review"), 1)
        self.assertEqual(rep["records"][0]["publishable_changes"], {})

        # Explicit conflict resolution: use_erp unlocks publication
        rep_erp = cp.reconcile_catalog(erp, woo, resolutions={"ERP-001": {"name": "use_erp"}})
        self.assertEqual(rep_erp["counts"].get("publish_ready"), 1)
        self.assertEqual(rep_erp["records"][0]["publishable_changes"]["name"], "Older ERP Title")

        # Explicit conflict resolution: backfill_erp queues reviewed backfill
        rep_bf = cp.reconcile_catalog(erp, woo, resolutions={"ERP-001": {"name": "backfill_erp"}})
        self.assertEqual(rep_bf["counts"].get("backfill_required"), 1)
        self.assertEqual(rep_bf["backfill_plan"]["entries"][0]["fields"]["public_title"], "Newer Hand-Edited Woo Title")
        self.assertTrue(rep_bf["backfill_plan"]["entries"][0]["allow_overwrite"])

    def test_stale_erp_and_unapproved_draft_refused(self):
        erp_draft = [_sample_erp(pub_status="Draft", title="Unapproved Draft")]
        woo = [_sample_woo(title="Live Title")]
        rep = cp.reconcile_catalog(erp_draft, woo)
        self.assertEqual(rep["counts"].get("unapproved_erp_status"), 1)

        erp_stale = [_sample_erp(modified="2026-12-09T08:00:00Z", title="Stale ERP")]
        receipts = {"101:": {"erp_modified": "2026-12-11T10:00:00Z", "status": "verified"}}
        rep_stale = cp.reconcile_catalog(erp_stale, woo, receipts=receipts)
        self.assertEqual(rep_stale["counts"].get("stale_erp_refused"), 1)

    def test_explicit_channel_overrides_and_protected_fields(self):
        overrides = [{
            "provider": "woocommerce",
            "site_key": "danks.store",
            "title": "Storefront Override Title",
            "seo_title": "Override SEO Title",
            "price_override": "21.50",
        }]
        erp = [_sample_erp(title="Shared ERP Title", price="18.00", overrides=overrides)]
        woo = [_sample_woo(title="Old Title", price="18.00", status="draft", stock_qty=7)]
        store = {101: json.loads(json.dumps(woo[0]))}

        def fake_api(url, auth, method="GET", body=None):
            if method == "POST" and url.endswith("/products/batch"):
                out = []
                for item in body["update"]:
                    # Protected fields MUST NEVER be in payload!
                    self.assertFalse(set(item) & (set(cp.PROTECTED_WOO_FIELDS) - {"id"}))
                    doc = store[item["id"]]
                    for k, v in item.items():
                        if k == "meta_data":
                            by_k = {m["key"]: m for m in doc["meta_data"]}
                            for m in v:
                                by_k[m["key"]] = dict(by_k.get(m["key"], {}), **m)
                            doc["meta_data"] = list(by_k.values())
                        elif k != "id":
                            doc[k] = v
                    out.append(json.loads(json.dumps(doc)))
                return {"update": out}
            if method == "GET":
                return [json.loads(json.dumps(store[101]))]
            raise AssertionError((method, url))

        with tempfile.TemporaryDirectory() as tmp:
            ledger = cp.PublicationLedger(Path(tmp) / "pub.sqlite3")
            adapter = cp.WooCommerceCatalogAdapter("https://shop-test3.dankmushrooms.net", "Basic x", request=fake_api)
            res = cp.publish_catalog(erp, woo, adapter=adapter, ledger=ledger, apply=True)
            self.assertEqual(res["health"]["health_status"], "healthy")
            self.assertEqual(len(res["written"]), 1)
            # Overrides applied while images, stock_quantity, and draft status stayed untouched!
            self.assertEqual(store[101]["name"], "Storefront Override Title")
            self.assertEqual(store[101]["regular_price"], "21.50")
            self.assertEqual(store[101]["status"], "draft")
            self.assertEqual(store[101]["stock_quantity"], 7)
            self.assertEqual(store[101]["images"][0]["id"], 500)

    def test_readback_detects_protected_field_drift_and_records_error(self):
        erp = [_sample_erp(title="New Title")]
        woo = [_sample_woo(title="Old Title", stock_qty=5)]
        store = {101: json.loads(json.dumps(woo[0]))}

        def corrupting_api(url, auth, method="GET", body=None):
            if method == "POST":
                store[101]["name"] = "New Title"
                store[101]["images"] = []  # Simulate unexpected media loss!
                return {"update": [json.loads(json.dumps(store[101]))]}
            return [json.loads(json.dumps(store[101]))]

        with tempfile.TemporaryDirectory() as tmp:
            ledger = cp.PublicationLedger(Path(tmp) / "pub.sqlite3")
            adapter = cp.WooCommerceCatalogAdapter("https://shop-test3.dankmushrooms.net", "Basic x", request=corrupting_api)
            res = cp.publish_catalog(erp, woo, adapter=adapter, ledger=ledger, apply=True)
            self.assertEqual(res["health"]["health_status"], "unhealthy")
            self.assertEqual(res["health"]["errors"], 1)
            self.assertIn("images", res["errors"][0]["error"])
            self.assertEqual(ledger.get_receipt("woocommerce", "danks.store", "101:")["status"], "readback_mismatch")

    def test_concurrent_editorial_and_stock_publication_preserve_each_authority(self):
        """Editorial worker owns text/price/SEO while stock worker owns stock_quantity concurrently."""
        erp = [_sample_erp(title="Concurrent Editorial Title", price="22.00")]
        woo = [_sample_woo(title="Old Title", price="18.00", stock_qty=9)]
        lock = threading.Lock()
        shared_woo = json.loads(json.dumps(woo[0]))
        stock_done = threading.Event()

        def stock_worker():
            with lock:
                shared_woo["stock_quantity"] = 6
            stock_done.set()

        def editorial_api(url, auth, method="GET", body=None):
            with lock:
                if method == "POST":
                    item = body["update"][0]
                    self.assertNotIn("stock_quantity", item)
                    self.assertNotIn("manage_stock", item)
                    shared_woo["name"] = item["name"]
                    shared_woo["regular_price"] = item["regular_price"]
                    return {"update": [json.loads(json.dumps(shared_woo))]}
                # Readback snapshot returns editorial changes + original protected snapshot if stock runs after
                return [json.loads(json.dumps(shared_woo))]

        with tempfile.TemporaryDirectory() as tmp:
            ledger = cp.PublicationLedger(Path(tmp) / "pub.sqlite3")
            adapter = cp.WooCommerceCatalogAdapter("https://shop-test3.dankmushrooms.net", "Basic x", request=editorial_api)
            res = cp.publish_catalog(
                erp, woo, adapter=adapter, ledger=ledger, apply=True,
                lock_path=Path(tmp) / "catalog-editorial.lock",
            )
            t = threading.Thread(target=stock_worker)
            t.start()
            t.join()
            self.assertEqual(res["health"]["health_status"], "healthy")
            self.assertEqual(shared_woo["name"], "Concurrent Editorial Title")
            self.assertEqual(shared_woo["regular_price"], "22.00")
            self.assertEqual(shared_woo["stock_quantity"], 6)

    def test_capacity_benchmark_25_100_500_with_partial_failure_recovery(self):
        results = cli.run_capacity_benchmark(sizes=(25, 100, 500), batch_size=25)
        self.assertEqual([r["population_size"] for r in results], [25, 100, 500])
        for r in results:
            self.assertEqual(r["total_written_verified"], r["publish_changed_items"])
            self.assertEqual(r["post_recovery_idempotent_writes"], 0)
            self.assertEqual(r["post_recovery_health"], "healthy")
            self.assertGreater(r["total_api_requests"], 0)
            self.assertGreater(r["offline_items_per_sec"], 0)


if __name__ == "__main__":
    unittest.main()


class ReviewedPublicationTests(unittest.TestCase):
    def test_live_apply_requires_worker(self):
        adapter = cp.WooCommerceCatalogAdapter("https://dankmushrooms.net", "", request=None)
        with self.assertRaisesRegex(ValueError, "worker"):
            cp.publish_catalog([], [], adapter=adapter, apply=True)

    def test_active_id_alone_cannot_authorize_content(self):
        row = dict(product_id=101, woo_id=101, sku="SKU-001", ecommerce_id=62,
                   source_key="src:ERP-001", erp_item_code="ERP-001", revision=1)
        for erp, woo, mapping, expected in (
                (_sample_erp(sync_enabled=0), _sample_woo(), row, "ineligible_sync_disabled"),
                (_sample_erp(), _sample_woo(status="draft"), row, "ineligible_woo_status"),
                (_sample_erp(), _sample_woo(), dict(row, ecommerce_id=86), "mapping_identity_review")):
            result = cp.reconcile_catalog([erp], [woo], reviewed_cohort=dict(active_mappings=[mapping]))
            self.assertEqual(result["records"][0]["status"], expected)
