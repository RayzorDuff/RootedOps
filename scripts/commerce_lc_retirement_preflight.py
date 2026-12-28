#!/usr/bin/env python3
"""READ-ONLY preflight and retirement plan for old standalone culture listings.

Reads an MP snapshot (commerce_lc_retirement_preflight.sql) and WooCommerce by GET. Changes nothing
anywhere. Zero stock is never assumed: every listing is blocked until both systems show it.
Procedure: docs/operations/lc-listing-retirement.md.
"""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "integrations/commerce"))
from ecwid_migrate import api
from staging_origin import staging_origin

OPEN_STATUSES = "pending,processing,on-hold"
MANUAL_CHECKS = (
    "ERPNext: the Item is kept; review its transaction history before any Item change (disable only, never delete).",
    "Product feeds, marketing links, menus and printed material that use the listing URL.",
    "Existing inventory records for these cultures agree with a physical count.",
)


def assess(woo_id, product, mp_rows, open_orders):
    """One listing's blockers and plan. product is None when WooCommerce has no such product."""
    blockers, notes = [], []
    rows = [r for r in mp_rows if str(r["woo_id"]) == str(woo_id) and r.get("ecommerce_id")]
    if product is None:
        blockers.append("WooCommerce has no product with this ID")
    else:
        if product.get("type") != "simple":
            blockers.append("not a standalone simple product (%s)" % product.get("type"))
        if not product.get("manage_stock"):
            blockers.append("WooCommerce does not manage its stock, so zero stock cannot be shown")
        elif (product.get("stock_quantity") or 0) > 0:
            blockers.append("WooCommerce shows stock %s" % product["stock_quantity"])
        if product.get("backorders", "no") != "no":
            notes.append("backorders are allowed now; the plan turns them off")
    if not rows:
        blockers.append("no MushroomProcess mapping; identify its owner before retiring it")
    elif len(rows) > 1:
        blockers.append("more than one MushroomProcess record points at this product")
    for row in rows:
        if row.get("physical_quantity") is None:
            blockers.append("MushroomProcess inventory is unknown for record %s" % row["ecommerce_id"])
        elif int(row["physical_quantity"]) > 0:
            blockers.append("MushroomProcess counts %s unit(s) in stock" % row["physical_quantity"])
        if int(row.get("open_order_lines") or 0):
            blockers.append("MushroomProcess has %s unfinished order line(s)" % row["open_order_lines"])
        elif int(row.get("reservations") or 0):
            notes.append("%s completed reservation(s) stay as history" % row["reservations"])
    if open_orders:
        blockers.append("WooCommerce has open order(s): " + ", ".join(str(o) for o in open_orders))
    plan = [] if blockers else [
        "Pause catalog sync for the record (Inventory & Commerce Mapping > Advanced Administration > Pause Sync).",
        "In WooCommerce set status Private, stock 0, backorders off. Do not delete or trash the product.",
        "Keep its SKU, ERP Item, mapping and history. Do not reuse the SKU for a variation.",
        "Decide where the old URL should lead and add that redirect.",
        "Run this preflight again and keep both reports.",
    ]
    return {"woo_id": str(woo_id), "name": (product or {}).get("name"), "sku": (product or {}).get("sku"),
            "url": (product or {}).get("permalink"), "status": (product or {}).get("status"),
            "stock_quantity": (product or {}).get("stock_quantity"),
            "records": [{k: r.get(k) for k in ("ecommerce_id", "erp_item_code", "mapping_state", "sync_enabled")}
                        for r in rows],
            "ready": not blockers, "blockers": blockers, "notes": notes, "plan": plan}


def read_woo(get, woo_id):
    from urllib.error import HTTPError
    try:
        product = get("products/%d" % woo_id)
    except HTTPError as error:
        if error.code != 404:
            raise
        return None, []
    orders = get("orders?product=%d&status=%s&per_page=100" % (woo_id, OPEN_STATUSES))
    return product, [o["id"] for o in orders]


def report(ids, snapshot, get):
    listings = []
    for woo_id in ids:
        product, open_orders = read_woo(get, woo_id)
        listings.append(assess(woo_id, product, snapshot["rows"], open_orders))
    return {"read_only": True, "listings": listings, "manual_checks": list(MANUAL_CHECKS),
            "ready": bool(listings) and all(x["ready"] for x in listings)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--shop", required=True, help="approved staging HTTPS origin, or --production-shop")
    parser.add_argument("--production-shop", action="store_true",
                        help="the operator authorized these read-only requests against production")
    parser.add_argument("--product-id", type=int, action="append", required=True)
    parser.add_argument("--mp-snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="private report; refuses to overwrite")
    args = parser.parse_args(argv)
    if not os.environ.get("WC_AUTHORIZATION"):
        parser.error("WC_AUTHORIZATION must be available privately (Basic credential header)")
    if args.production_shop:
        if not args.shop.startswith("https://"):
            parser.error("HTTPS shop origin required")
        shop = args.shop.rstrip("/")
    else:
        shop = staging_origin(args.shop, "shop")
    authorization = os.environ["WC_AUTHORIZATION"]
    result = report(args.product_id, json.loads(args.mp_snapshot.read_text()),
                    lambda path: api(shop + "/wp-json/wc/v3/" + path, authorization))
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(result, handle, indent=2)
    print("LC_RETIREMENT_PREFLIGHT ready=%s listings=%d" % (result["ready"], len(result["listings"])))
    return 0 if result["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
