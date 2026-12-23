"""Compare private ERP catalog and Woo REST snapshots without connecting to either system."""
import argparse
from collections import Counter
import json
from pathlib import Path

from ecwid_migrate import private_write
from editorial_projection import SEO, _meta

FIELDS = {
    "name": "public_title",
    "short_description": "short_description",
    "description": "full_description",
    **SEO,
}


def compare(catalog, products, site_key):
    """Audit flattened products and variations by explicit channel mapping."""
    destinations = {}
    for product in products:
        product_id = str(product["id"])
        parent_id = product.get("parent_id")
        key = (str(parent_id), product_id) if parent_id else (product_id, "")
        if key in destinations:
            raise ValueError(f"Duplicate Woo snapshot identity {key}")
        destinations[key] = product

    rows = []
    mapped = set()
    items = set()
    for record in catalog:
        code = record["item"]["item_code"]
        if code in items:
            raise ValueError(f"Duplicate ERP Item snapshot {code}")
        items.add(code)
        content = record.get("content") or {}
        if content and content.get("item") != code:
            raise ValueError(f"ERP content identity mismatch for {code}")
        mappings = [m for m in record["mappings"]
                    if m["provider"] == "woocommerce" and m["site_key"] == site_key]
        overrides = [override for override in content.get("channel_overrides", [])
                     if override["provider"] == "woocommerce" and override["site_key"] == site_key]
        if len(overrides) > 1:
            raise ValueError(f"Ambiguous Woo content override for {code}")
        if not mappings:
            rows.append({"erp_item": code, "status": "unmapped_erp"})
        for mapping in mappings:
            key = (str(mapping["external_product_id"]), str(mapping.get("external_variation_id") or ""))
            if mapping["item"] != code or key in mapped:
                raise ValueError(f"Ambiguous ERP mapping for Woo identity {key}")
            mapped.add(key)
            row = {"erp_item": code, "woo_product": key[0], "woo_variation": key[1],
                   "sync_enabled": bool(mapping.get("sync_enabled"))}
            product = destinations.get(key)
            if product is None:
                row["status"] = "missing_woo"
            else:
                row["woo_status"] = product.get("status")
                row["sku_matches_mapping"] = bool(mapping.get("external_sku")) and (
                    product.get("sku") == mapping["external_sku"]
                )
                differences = {}
                override = overrides[0] if overrides else {}
                for woo_field, erp_field in FIELDS.items():
                    # Woo variations expose their own description and inherit the
                    # other editorial fields from the parent listing.
                    if key[1] and woo_field != "description":
                        continue
                    override_field = "title" if erp_field == "public_title" else erp_field
                    override_value = override.get(override_field)
                    expected = override_value or content.get(erp_field)
                    if woo_field in SEO:
                        actual = (_meta(product, woo_field) or {}).get("value")
                    else:
                        actual = product.get(woo_field)
                    if (expected or "") != (actual or ""):
                        differences[woo_field] = {
                            "erp": expected, "woo": actual,
                            "basis": "override" if override_value else "shared",
                        }
                row["differences"] = differences
                row["status"] = (
                    "missing_erp_content" if not content.get("public_title")
                    else "review" if differences or not row["sku_matches_mapping"]
                    else "match"
                )
            rows.append(row)

    for key in sorted(destinations.keys() - mapped):
        rows.append({"woo_product": key[0], "woo_variation": key[1], "status": "unmapped_woo"})
    return {"site_key": site_key, "erp_items": len(items), "woo_records": len(destinations),
            "counts": dict(Counter(row["status"] for row in rows)), "records": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--erp", type=Path, required=True, help="JSON array of ERP catalog records")
    parser.add_argument("--woo", type=Path, required=True, help="Flattened Woo product/variation JSON array")
    parser.add_argument("--site-key", required=True, help="Stable channel site key in ERP mappings")
    parser.add_argument("--output", type=Path, required=True, help="Private report path")
    args = parser.parse_args()
    if args.output.resolve() in {args.erp.resolve(), args.woo.resolve()}:
        parser.error("Output must differ from both input snapshots")
    report = compare(json.loads(args.erp.read_text()), json.loads(args.woo.read_text()), args.site_key)
    private_write(args.output, report)
    print(json.dumps({key: value for key, value in report.items() if key != "records"}))


if __name__ == "__main__":
    main()
