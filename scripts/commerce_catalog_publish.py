#!/usr/bin/env python3
"""CLI and scheduled worker entrypoint for recurring ERPNext -> WooCommerce commercial catalog publication (#86).

Read-only by default. Explicit `--apply` is required to write approved changes to WooCommerce.
Never modifies WordPress media/images, physical stock, reservations, orders, or draft visibility.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/commerce"))

from catalog_publication import (
    PublicationLedger,
    WooCommerceCatalogAdapter,
    publish_catalog,
    reconcile_catalog,
)
from ecwid_migrate import api, private_write


def _basic_auth(key, secret):
    token = base64.b64encode(f"{key}:{secret}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _build_synthetic_population(size):
    """Generate deterministic synthetic ERP & Woo populations for capacity benchmarking (25/100/500)."""
    erp_records = []
    woo_products = []
    for idx in range(1, size + 1):
        is_var = (idx % 5 == 0)
        parent_id = 10000 + (idx // 5) if is_var else (20000 + idx)
        var_id = (30000 + idx) if is_var else ""
        sku = f"SYN-CAP-{idx:04d}"
        code = f"ERP-CAP-{idx:04d}"
        changed = (idx % 2 == 0)
        override = (
            [{"provider": "woocommerce", "site_key": "danks.store", "title": f"Override Title {idx}", "price_override": f"{18 + (idx % 10)}.99"}]
            if idx % 7 == 0 else []
        )
        erp_records.append({
            "item": {"item_code": code, "item_name": f"Catalog Item {idx}", "gtin": f"0012345{idx:05d}"},
            "content": {
                "item": code,
                "public_title": f"Authoritative Mushroom Product {idx}",
                "publication_status": "Published",
                "short_description": f"Short description {idx}",
                "full_description": f"<p>Authoritative full description {idx}.</p>",
                "seo_title": f"SEO Title {idx} | Dank Mushrooms",
                "seo_description": f"SEO meta description {idx}.",
                "source_key": f"src:cap:{idx}",
                "modified": "2026-12-11T16:00:00Z",
                "channel_overrides": override,
            },
            "prices": [{"price_list": "Standard Selling", "currency": "USD", "item_price_rate": f"{14 + (idx % 15)}.50"}],
            "mappings": [{
                "item": code, "provider": "woocommerce", "site_key": "danks.store",
                "external_product_id": str(parent_id), "external_variation_id": str(var_id),
                "external_sku": sku, "sync_enabled": 1, "mushroomprocess_ecommerce_id": str(1000 + idx),
            }],
        })
        doc = {
            "id": int(var_id) if is_var else int(parent_id),
            "parent_id": int(parent_id) if is_var else 0,
            "type": "variation" if is_var else "simple",
            "status": "publish",
            "catalog_visibility": "visible",
            "sku": sku,
            "name": f"Old Title {idx}" if changed else (override[0]["title"] if override else f"Authoritative Mushroom Product {idx}"),
            "short_description": f"Old Short {idx}" if changed else f"Short description {idx}",
            "description": f"<p>Old description {idx}.</p>" if changed else f"<p>Authoritative full description {idx}.</p>",
            "regular_price": f"{12 + (idx % 15)}.00" if changed else (override[0]["price_override"] if override else f"{14 + (idx % 15)}.50"),
            "manage_stock": True,
            "stock_quantity": 5,
            "stock_status": "instock",
            "backorders": "no",
            "images": [{"id": 7000 + idx, "src": f"https://dankmushrooms.net/wp-content/uploads/syn-{idx}.jpg"}],
            "date_modified_gmt": "2026-12-10T10:00:00Z",
            "global_unique_id": f"0012345{idx:05d}",
            "meta_data": [
                {"id": idx * 10 + 1, "key": "_rootedops_source_key", "value": f"src:cap:{idx}"},
                {"id": idx * 10 + 2, "key": "_rootedops_seo_title", "value": f"SEO Title {idx} | Dank Mushrooms"},
                {"id": idx * 10 + 3, "key": "_rootedops_seo_description", "value": f"SEO meta description {idx}."},
                {"id": idx * 10 + 4, "key": "_rootedops_gtin", "value": f"0012345{idx:05d}"},
            ],
        }
        woo_products.append(doc)
    return erp_records, woo_products


def run_capacity_benchmark(sizes=(25, 100, 500), batch_size=25, simulated_api_latency_ms=0.0):
    """Benchmark offline comparison capacity separately from batched publication & restart recovery."""
    results = []
    for size in sizes:
        erp_records, woo_products = _build_synthetic_population(size)

        # 1. Offline comparison capacity (no API calls)
        t_off = time.perf_counter()
        off_report = reconcile_catalog(erp_records, woo_products, site_key="danks.store")
        off_sec = round(time.perf_counter() - t_off, 6)

        # 2. Batched publication + readback + simulated mid-run crash & restart recovery
        store = {
            (str(d["parent_id"]) if d.get("parent_id") else str(d["id"]),
             str(d["id"]) if d.get("parent_id") else ""): json.loads(json.dumps(d))
            for d in woo_products
        }
        crash_state = {"fail_on_call": 3, "calls": 0}

        def synth_woo_api(url, auth, method="GET", body=None):
            if simulated_api_latency_ms > 0:
                time.sleep(simulated_api_latency_ms / 1000.0)
            crash_state["calls"] += 1
            if crash_state["fail_on_call"] and crash_state["calls"] == crash_state["fail_on_call"] and method == "POST":
                raise TimeoutError("Simulated mid-batch network failure")
            if method == "GET":
                import urllib.parse
                parsed = urllib.parse.urlparse(url)
                qs = dict(urllib.parse.parse_qsl(parsed.query))
                ids = {int(x) for x in qs.get("include", "").split(",") if x}
                if "/variations" in parsed.path:
                    parent_id = parsed.path.split("/products/")[1].split("/variations")[0]
                    return [json.loads(json.dumps(v)) for (p, vid), v in store.items() if p == parent_id and vid and int(vid) in ids]
                return [json.loads(json.dumps(v)) for (p, vid), v in store.items() if not vid and int(p) in ids]
            if method == "POST" and "/batch" in url:
                updated = []
                is_var_batch = "/variations/batch" in url
                parent_id = url.split("/products/")[1].split("/variations")[0] if is_var_batch else ""
                for item in (body or {}).get("update", []):
                    key = (parent_id, str(item["id"])) if is_var_batch else (str(item["id"]), "")
                    doc = store[key]
                    for k, v in item.items():
                        if k == "meta_data":
                            by_k = {m["key"]: m for m in doc.get("meta_data", [])}
                            for m in v:
                                by_k[m["key"]] = dict(by_k.get(m["key"], {}), **m)
                            doc["meta_data"] = list(by_k.values())
                        elif k != "id":
                            doc[k] = v
                    doc["date_modified_gmt"] = "2026-12-11T16:05:00Z"
                    updated.append(json.loads(json.dumps(doc)))
                return {"update": updated}
            raise ValueError(f"Unexpected synthetic call: {method} {url}")

        with tempfile.TemporaryDirectory() as tmp:
            ledger = PublicationLedger(Path(tmp) / f"cap-{size}.sqlite3")
            adapter1 = WooCommerceCatalogAdapter(
                "https://shop-test3.dankmushrooms.net", "Basic syn",
                request=synth_woo_api, batch_size=batch_size,
            )
            # First run hits simulated crash on 3rd API call
            t_pub = time.perf_counter()
            run1 = publish_catalog(
                erp_records, [json.loads(json.dumps(v)) for v in store.values()],
                adapter=adapter1, ledger=ledger, apply=True,
                lock_path=Path(tmp) / "editorial.lock",
            )
            # Disable crash and resume cleanly from durable ledger + live destination snapshot
            crash_state["fail_on_call"] = 0
            adapter2 = WooCommerceCatalogAdapter(
                "https://shop-test3.dankmushrooms.net", "Basic syn",
                request=synth_woo_api, batch_size=batch_size,
            )
            run2 = publish_catalog(
                erp_records, [json.loads(json.dumps(v)) for v in store.values()],
                adapter=adapter2, ledger=ledger, apply=True,
                lock_path=Path(tmp) / "editorial.lock",
            )
            pub_sec = round(time.perf_counter() - t_pub, 6)
            # Third pass proves 100% idempotency (0 writes, 0 API calls)
            adapter3 = WooCommerceCatalogAdapter(
                "https://shop-test3.dankmushrooms.net", "Basic syn",
                request=synth_woo_api, batch_size=batch_size,
            )
            run3 = publish_catalog(
                erp_records, [json.loads(json.dumps(v)) for v in store.values()],
                adapter=adapter3, ledger=ledger, apply=True,
                lock_path=Path(tmp) / "editorial.lock",
            )
            assert run3["health"]["written"] == 0 and run3["health"]["api_requests"] == 0, run3["health"]
            assert run3["health"]["health_status"] == "healthy", run3["health"]

        total_written = len(run1["written"]) + len(run2["written"])
        total_api = run1["health"]["api_requests"] + run2["health"]["api_requests"]
        results.append({
            "population_size": size,
            "batch_size": batch_size,
            "offline_comparison_seconds": off_sec,
            "offline_items_per_sec": round(size / off_sec, 1) if off_sec > 0 else 0.0,
            "publish_changed_items": off_report["counts"].get("publish_ready", 0),
            "written_before_simulated_crash": len(run1["written"]),
            "written_on_restart_recovery": len(run2["written"]),
            "total_written_verified": total_written,
            "total_api_requests": total_api,
            "publication_seconds": pub_sec,
            "publication_items_per_sec": round(total_written / pub_sec, 1) if pub_sec > 0 else 0.0,
            "post_recovery_idempotent_writes": run3["health"]["written"],
            "post_recovery_health": run3["health"]["health_status"],
        })
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("reconcile", help="Compare ERP and Woo snapshots and emit backfill/publish plan")
    p_rec.add_argument("--erp", type=Path, required=True)
    p_rec.add_argument("--woo", type=Path, required=True)
    p_rec.add_argument("--site-key", default="danks.store")
    p_rec.add_argument("--output", type=Path, required=True)
    p_rec.add_argument("--allow-draft", action="store_true")

    p_pub = sub.add_parser("publish", help="Dry-run or apply reviewed ERPNext -> WooCommerce commercial updates")
    p_pub.add_argument("--erp", type=Path, required=True)
    p_pub.add_argument("--woo", type=Path, required=True)
    p_pub.add_argument("--site-key", default="danks.store")
    p_pub.add_argument("--ledger", type=Path, required=True)
    p_pub.add_argument("--lock", type=Path, default=None)
    p_pub.add_argument("--batch-size", type=int, default=25)
    p_pub.add_argument("--shop-origin", default=os.environ.get("WOO_SHOP_ORIGIN", ""))
    p_pub.add_argument("--resolutions", type=Path, default=None)
    p_pub.add_argument("--apply", action="store_true", help="Write approved deltas to WooCommerce")
    p_pub.add_argument("--allow-draft", action="store_true")
    p_pub.add_argument("--output", type=Path, required=True)

    p_bench = sub.add_parser("benchmark", help="Benchmark 25/100/500 synthetic mappings offline vs batched publication")
    p_bench.add_argument("--sizes", default="25,100,500")
    p_bench.add_argument("--batch-size", type=int, default=25)
    p_bench.add_argument("--output", type=Path, default=None)

    args = parser.parse_args()

    if args.cmd == "benchmark":
        sizes = tuple(int(x.strip()) for x in args.sizes.split(",") if x.strip())
        res = run_capacity_benchmark(sizes=sizes, batch_size=args.batch_size)
        if args.output:
            private_write(args.output, {"schema_version": 1, "benchmarks": res})
        print(json.dumps({"benchmarks": res}, indent=2))
        return

    if args.cmd == "reconcile":
        report = reconcile_catalog(
            json.loads(args.erp.read_text()),
            json.loads(args.woo.read_text()),
            site_key=args.site_key,
            allow_draft_content=args.allow_draft,
        )
        private_write(args.output, report)
        print(json.dumps({k: v for k, v in report.items() if k != "records"}, indent=2))
        return

    if args.cmd == "publish":
        ledger = PublicationLedger(args.ledger)
        resolutions = json.loads(args.resolutions.read_text()) if args.resolutions else None
        adapter = None
        worker = None
        if args.apply:
            if (os.environ.get("COMMERCE_EDITORIAL_ENABLED") != "1" or args.allow_draft
                    or args.shop_origin != "https://dankmushrooms.net" or args.site_key != "danks.store"):
                parser.error("Reviewed live editorial activation and exact destination required")
            from types import SimpleNamespace
            import psycopg
            from psycopg.conninfo import conninfo_to_dict
            dsn = os.environ["MP_CATALOG_WORKER_DSN"]
            params = conninfo_to_dict(dsn)
            if params.get("dbname") != "mushroomprocess_bridge" or params.get("user") != "mp_catalog_worker":
                parser.error("Restricted MushroomProcess catalog worker required")
            worker = SimpleNamespace(connect=lambda: psycopg.connect(dsn, options="-c lock_timeout=10000"))
            key = os.environ.get("WOO_CATALOG_CONSUMER_KEY", "").strip()
            secret = os.environ.get("WOO_CATALOG_CONSUMER_SECRET", "").strip()
            if not args.shop_origin or not key or not secret:
                parser.error("--apply requires --shop-origin and WOO_CATALOG_CONSUMER_KEY/SECRET")
            adapter = WooCommerceCatalogAdapter(
                args.shop_origin, _basic_auth(key, secret), request=api, batch_size=args.batch_size,
            )
        res = publish_catalog(
            json.loads(args.erp.read_text()),
            json.loads(args.woo.read_text()),
            adapter=adapter,
            ledger=ledger,
            site_key=args.site_key,
            resolutions=resolutions,
            apply=args.apply, mp_worker=worker,
            allow_draft_content=args.allow_draft,
            lock_path=args.lock,
        )
        private_write(args.output, res)
        print(json.dumps({"run_id": res["run_id"], "health": res["health"]}, indent=2))


if __name__ == "__main__":
    main()
