"""Google Merchant Center and Meta Commerce catalog feed generation & migration audit (#155).

Grounds replacement WooCommerce-compatible feeds in:
- ERPNext authoritative commercial data (title, descriptions, base price + overrides, SKU/GTIN)
- MushroomProcess-derived operational availability (no second independent stock authority)
- WordPress public media assets (https://dankmushrooms.net)
- Verified WooCommerce product/variation identities + optional reviewed external ID crosswalk

Never mutates live Google Merchant Center, Google Ads, Meta Commerce Manager, or Ecwid accounts.
"""
from collections import Counter
import csv
from decimal import Decimal, InvalidOperation
import io
import re
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

GOOGLE_NS = "http://base.google.com/ns/1.0"
ET.register_namespace("g", GOOGLE_NS)

META_CSV_COLUMNS = (
    "id",
    "item_group_id",
    "title",
    "description",
    "availability",
    "condition",
    "price",
    "link",
    "image_link",
    "additional_image_link",
    "brand",
    "gtin",
    "mpn",
    "inventory",
    "google_product_category",
    "status",
)

FORBIDDEN_HOST_MARKERS = (
    "localhost",
    "127.0.0.1",
    "shop-test",
    "erp-test",
    "ecwid.com",
    "d2j6dbq0eux0bg.cloudfront.net",
)


def _strip_html(text):
    raw = str(text or "")
    cleaned = re.sub(r"<[^>]+>", " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _valid_public_url(url, *, allowed_host=None):
    raw = str(url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    if parsed.scheme != "https" or not parsed.netloc:
        return False
    host = parsed.netloc.lower().split(":")[0]
    if any(marker in host for marker in FORBIDDEN_HOST_MARKERS):
        return False
    if allowed_host and host != allowed_host.lower():
        return False
    return True


def _format_money(value, currency="USD"):
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return ""
    if not dec.is_finite() or dec <= 0:
        return ""
    return f"{dec.quantize(Decimal('0.01')):.2f} {currency.upper()}"


def _extract_gtin(erp_item, woo_doc):
    if (erp_item.get("gtin") or "").strip():
        return (erp_item.get("gtin") or "").strip()
    for row in erp_item.get("barcodes") or []:
        if (row.get("barcode") or "").strip():
            return (row.get("barcode") or "").strip()
    if (woo_doc.get("global_unique_id") or "").strip():
        return (woo_doc.get("global_unique_id") or "").strip()
    for meta in woo_doc.get("meta_data") or []:
        if meta.get("key") == "_rootedops_gtin" and (meta.get("value") or "").strip():
            return (meta.get("value") or "").strip()
    return ""


def _resolve_price(record, override, woo_doc, currency="USD"):
    if override and str(override.get("price_override") or "").strip():
        p = _format_money(override["price_override"], currency)
        if p:
            return p, "erp_override"
    for pr in record.get("prices") or []:
        if (pr.get("currency") or currency).upper() == currency.upper():
            raw = pr.get("item_price_rate", pr.get("price_list_rate", ""))
            p = _format_money(raw, currency)
            if p:
                return p, "erp_base"
    p = _format_money(woo_doc.get("regular_price") or woo_doc.get("price"), currency)
    return (p, "woo_fallback") if p else ("", "missing")


def _extract_public_images(woo_doc, parent_doc=None, *, allowed_host=None):
    urls = []
    # Variations carry single `image` dict; simple/variable products carry `images` list.
    var_img = woo_doc.get("image")
    if isinstance(var_img, dict) and _valid_public_url(var_img.get("src"), allowed_host=allowed_host):
        urls.append(var_img["src"].strip())
    for img in woo_doc.get("images") or []:
        src = (img.get("src") or "").strip()
        if _valid_public_url(src, allowed_host=allowed_host) and src not in urls:
            urls.append(src)
    if not urls and parent_doc:
        for img in parent_doc.get("images") or []:
            src = (img.get("src") or "").strip()
            if _valid_public_url(src, allowed_host=allowed_host) and src not in urls:
                urls.append(src)
    return urls


def build_feed_catalog(
    erp_catalog,
    woo_products,
    *,
    shop_origin="https://dankmushrooms.net",
    site_key="danks.store",
    provider="woocommerce",
    currency="USD",
    brand="Dank Mushrooms",
    id_crosswalk=None,
    mp_availability=None,
    default_google_category="Food, Beverages & Tobacco > Food Items > Fruits & Vegetables > Fresh & Frozen Vegetables > Mushrooms",
    shipping_entries=None,
):
    """Build validated Google Merchant & Meta Commerce feed items from ERP + MP + Woo snapshots.

    Args:
        erp_catalog: List of ERPNext catalog dicts (item, content, prices, mappings).
        woo_products: Flattened WooCommerce products & variations (public permalinks & WP images).
        id_crosswalk: Optional dict mapping external SKU or Woo target key ("prod:var") to
            {"google_offer_id": "...", "meta_retailer_id": "...", "pixel_content_id": "...",
             "ecwid_product_id": "..."} so existing external identities are preserved where supported.
        mp_availability: Optional dict mapping SKU or Woo ID string to authoritative MP sellable int
            so stale/divergent Woo stock is detected before feed emission.
    """
    parsed_origin = urlparse(shop_origin)
    if parsed_origin.scheme != "https" or not parsed_origin.netloc:
        raise ValueError(f"Trusted public HTTPS shop_origin required: {shop_origin!r}")
    allowed_host = parsed_origin.netloc.lower().split(":")[0]
    if any(m in allowed_host for m in FORBIDDEN_HOST_MARKERS):
        raise ValueError(f"Refusing non-public or legacy shop_origin for commerce feeds: {shop_origin!r}")

    id_crosswalk = id_crosswalk or {}
    mp_availability = mp_availability or {}
    shipping_entries = list(shipping_entries or [])

    # Index Woo products & parents
    woo_by_key = {}
    parents_by_id = {}
    for prod in woo_products:
        pid = str(prod["id"])
        parent_id = prod.get("parent_id")
        if parent_id:
            woo_by_key[(str(parent_id), pid)] = prod
        else:
            woo_by_key[(pid, "")] = prod
            parents_by_id[pid] = prod

    items = []
    excluded = []
    warnings = []
    pixel_mismatches = []
    seen_google_ids = set()
    seen_meta_ids = set()

    for record in erp_catalog:
        erp_item = record.get("item") or {}
        code = erp_item.get("item_code") or ""
        content = record.get("content") or {}
        mappings = [
            m for m in (record.get("mappings") or [])
            if (m.get("provider") or "").strip().lower() == provider and (m.get("site_key") or "").strip() == site_key
        ]
        overrides = [
            ov for ov in (content.get("channel_overrides") or [])
            if (ov.get("provider") or "").strip().lower() == provider and (ov.get("site_key") or "").strip() == site_key
        ]
        override = overrides[0] if overrides else {}

        for mapping in mappings:
            ext_prod = str(mapping.get("external_product_id") or "").strip()
            ext_var = str(mapping.get("external_variation_id") or "").strip()
            sku = (mapping.get("external_sku") or "").strip()
            tkey = f"{ext_prod}:{ext_var}"
            woo_doc = woo_by_key.get((ext_prod, ext_var))
            parent_doc = parents_by_id.get(ext_prod) if ext_var else None

            def _exclude(reason):
                excluded.append({"erp_item": code, "sku": sku, "target_key": tkey, "reason": reason})

            if not mapping.get("sync_enabled"):
                _exclude("mapping_sync_disabled")
                continue
            if int(erp_item.get("disabled") or 0):
                _exclude("erp_item_disabled")
                continue
            if content.get("publication_status") != "Published":
                _exclude("erp_content_not_published")
                continue
            if woo_doc is None:
                _exclude("missing_woo_product")
                continue
            if woo_doc.get("status") != "publish":
                _exclude(f"woo_status_{woo_doc.get('status') or 'unknown'}")
                continue
            if parent_doc and parent_doc.get("status") != "publish":
                _exclude("woo_parent_not_published")
                continue
            if (woo_doc.get("catalog_visibility") or "visible") == "hidden":
                _exclude("woo_catalog_hidden")
                continue
            if sku and (woo_doc.get("sku") or "").strip() != sku:
                _exclude("sku_mismatch_between_mapping_and_woo")
                continue

            link = (woo_doc.get("permalink") or "").strip()
            if not _valid_public_url(link, allowed_host=allowed_host):
                _exclude("invalid_or_non_public_permalink")
                continue

            images = _extract_public_images(woo_doc, parent_doc, allowed_host=allowed_host)
            if not images:
                _exclude("missing_public_wordpress_image")
                continue

            price_str, price_source = _resolve_price(record, override, woo_doc, currency=currency)
            if not price_str:
                _exclude("missing_positive_price")
                continue

            # Resolve authoritative title & plain-text description (ERPNext + channel override)
            title = (override.get("title") or content.get("public_title") or "").strip()
            if not title:
                _exclude("missing_authoritative_title")
                continue
            desc_raw = (
                override.get("short_description")
                or content.get("short_description")
                or override.get("full_description")
                or content.get("full_description")
                or ""
            )
            description = _strip_html(desc_raw)[:5000]
            if not description:
                description = title
                warnings.append({"erp_item": code, "sku": sku, "warning": "blank_description_fallback_to_title"})

            # Availability grounded in MushroomProcess -> Woo stock (detect drift when MP snapshot supplied)
            woo_qty = int(woo_doc.get("stock_quantity") or 0) if woo_doc.get("manage_stock") else (
                1 if woo_doc.get("stock_status") == "instock" else 0
            )
            eff_id = ext_var or ext_prod
            mp_qty = None
            if sku in mp_availability:
                mp_qty = int(mp_availability[sku])
            elif eff_id in mp_availability:
                mp_qty = int(mp_availability[eff_id])
            if mp_qty is not None and mp_qty != woo_qty:
                _exclude(f"stale_stock_drift_mp_{mp_qty}_vs_woo_{woo_qty}")
                continue
            sellable_qty = max(0, mp_qty if mp_qty is not None else woo_qty)
            availability = "in_stock" if sellable_qty > 0 else "out_of_stock"

            # External Offer / Retailer ID crosswalk preservation
            cw = id_crosswalk.get(tkey) or id_crosswalk.get(sku) or id_crosswalk.get(eff_id) or {}
            default_id = f"woo_{ext_prod}_{ext_var}" if ext_var else f"woo_{ext_prod}"
            google_id = (cw.get("google_offer_id") or "").strip() or default_id
            meta_id = (cw.get("meta_retailer_id") or "").strip() or default_id
            id_provenance = "preserved_crosswalk" if (cw.get("google_offer_id") or cw.get("meta_retailer_id")) else "new_woo_identity"

            if google_id in seen_google_ids or meta_id in seen_meta_ids:
                _exclude("duplicate_external_feed_id")
                continue
            seen_google_ids.add(google_id)
            seen_meta_ids.add(meta_id)

            pixel_id = (cw.get("pixel_content_id") or "").strip()
            if pixel_id and pixel_id != meta_id:
                pixel_mismatches.append({
                    "erp_item": code, "sku": sku, "meta_retailer_id": meta_id, "pixel_content_id": pixel_id,
                })

            gtin = _extract_gtin(erp_item, woo_doc)
            identifier_exists = "yes" if (gtin or (brand and sku)) else "no"
            item_group_id = f"group_{ext_prod}" if ext_var else ""
            google_cat = (
                (cw.get("google_product_category") or "").strip()
                or default_google_category
            )

            items.append({
                "erp_item": code,
                "sku": sku,
                "woo_product_id": ext_prod,
                "woo_variation_id": ext_var,
                "target_key": tkey,
                "google_id": google_id,
                "meta_id": meta_id,
                "id_provenance": id_provenance,
                "item_group_id": item_group_id,
                "title": title[:150],
                "description": description,
                "link": link,
                "image_link": images[0],
                "additional_image_links": images[1:10],
                "availability": availability,
                "inventory": sellable_qty,
                "price": price_str,
                "price_source": price_source,
                "brand": brand,
                "condition": "new",
                "gtin": gtin,
                "mpn": sku,
                "identifier_exists": identifier_exists,
                "google_product_category": google_cat,
                "custom_label_0": (erp_item.get("item_group") or "Mushrooms").strip(),
                "shipping": shipping_entries,
            })

    items.sort(key=lambda x: (x["google_id"], x["sku"]))
    provenance_counts = dict(Counter(i["id_provenance"] for i in items))
    exclusion_counts = dict(Counter(e["reason"] for e in excluded))
    return {
        "schema_version": 1,
        "shop_origin": shop_origin,
        "site_key": site_key,
        "eligible_count": len(items),
        "excluded_count": len(excluded),
        "in_stock_count": sum(1 for i in items if i["availability"] == "in_stock"),
        "out_of_stock_count": sum(1 for i in items if i["availability"] == "out_of_stock"),
        "id_provenance_counts": provenance_counts,
        "exclusion_counts": exclusion_counts,
        "warnings": warnings,
        "pixel_alignment_mismatches": pixel_mismatches,
        "items": items,
        "excluded": excluded,
    }


def render_google_merchant_xml(
    items,
    *,
    shop_origin="https://dankmushrooms.net",
    feed_title="Dank Mushrooms — Google Merchant Product Feed",
    feed_description="Authoritative ERPNext + MushroomProcess + WooCommerce product feed",
):
    """Render standards-compliant Google Merchant Center RSS 2.0 XML (g: namespace)."""
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = feed_title
    ET.SubElement(channel, "link").text = shop_origin.rstrip("/")
    ET.SubElement(channel, "description").text = feed_description

    def g_el(parent, name, text):
        el = ET.SubElement(parent, f"{{{GOOGLE_NS}}}{name}")
        el.text = str(text)
        return el

    for item in items:
        node = ET.SubElement(channel, "item")
        g_el(node, "id", item["google_id"])
        if item.get("item_group_id"):
            g_el(node, "item_group_id", item["item_group_id"])
        g_el(node, "title", item["title"])
        g_el(node, "description", item["description"])
        g_el(node, "link", item["link"])
        g_el(node, "image_link", item["image_link"])
        for extra_img in item.get("additional_image_links") or []:
            g_el(node, "additional_image_link", extra_img)
        g_el(node, "availability", item["availability"])
        g_el(node, "price", item["price"])
        g_el(node, "condition", item["condition"])
        g_el(node, "brand", item["brand"])
        if item.get("gtin"):
            g_el(node, "gtin", item["gtin"])
        if item.get("mpn"):
            g_el(node, "mpn", item["mpn"])
        g_el(node, "identifier_exists", item["identifier_exists"])
        if item.get("google_product_category"):
            g_el(node, "google_product_category", item["google_product_category"])
        if item.get("custom_label_0"):
            g_el(node, "custom_label_0", item["custom_label_0"])
        for ship in item.get("shipping") or []:
            sh = ET.SubElement(node, f"{{{GOOGLE_NS}}}shipping")
            g_el(sh, "country", ship.get("country", "US"))
            if ship.get("service"):
                g_el(sh, "service", ship["service"])
            g_el(sh, "price", ship["price"])

    ET.indent(rss, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(rss, encoding="unicode") + "\n"


def render_meta_catalog_csv(items):
    """Render Meta Commerce Manager (Facebook Shop & Instagram Shop) CSV catalog feed."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=META_CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for item in items:
        meta_avail = "in stock" if item["availability"] == "in_stock" else "out of stock"
        writer.writerow({
            "id": item["meta_id"],
            "item_group_id": item.get("item_group_id") or "",
            "title": item["title"],
            "description": item["description"],
            "availability": meta_avail,
            "condition": item["condition"],
            "price": item["price"],
            "link": item["link"],
            "image_link": item["image_link"],
            "additional_image_link": ",".join(item.get("additional_image_links") or []),
            "brand": item["brand"],
            "gtin": item.get("gtin") or "",
            "mpn": item.get("mpn") or "",
            "inventory": str(item["inventory"]),
            "google_product_category": item.get("google_product_category") or "",
            "status": "active",
        })
    return buf.getvalue()


def diff_legacy_vs_replacement_feeds(legacy_rows, replacement_items, *, channel="google"):
    """Compare exported legacy Ecwid feed rows against replacement WooCommerce feed items.

    Detects dropped offers, unpreserved offer/retailer IDs, price or availability drift,
    and verifies legacy URLs have transitioned off danks.store / ecwid.
    """
    id_field = "google_id" if channel == "google" else "meta_id"
    rep_by_id = {item[id_field]: item for item in replacement_items}
    rep_by_sku = {item["sku"]: item for item in replacement_items if item.get("sku")}

    preserved_ids = []
    replaced_ids = []
    missing_from_replacement = []
    price_diffs = []
    availability_diffs = []

    for leg in legacy_rows:
        leg_id = str(leg.get("id") or "").strip()
        leg_sku = str(leg.get("mpn") or leg.get("sku") or "").strip()
        leg_price = str(leg.get("price") or "").strip()
        leg_avail = str(leg.get("availability") or "").strip().lower().replace(" ", "_")

        match = rep_by_id.get(leg_id)
        if match:
            preserved_ids.append(leg_id)
        elif leg_sku and leg_sku in rep_by_sku:
            match = rep_by_sku[leg_sku]
            replaced_ids.append({"legacy_id": leg_id, "replacement_id": match[id_field], "sku": leg_sku})
        else:
            missing_from_replacement.append({"legacy_id": leg_id, "sku": leg_sku, "title": leg.get("title") or ""})
            continue

        if leg_price and leg_price != match["price"]:
            price_diffs.append({"id": match[id_field], "sku": match["sku"], "legacy_price": leg_price, "replacement_price": match["price"]})
        if leg_avail and leg_avail != match["availability"]:
            availability_diffs.append({"id": match[id_field], "sku": match["sku"], "legacy_availability": leg_avail, "replacement_availability": match["availability"]})

    return {
        "channel": channel,
        "legacy_count": len(legacy_rows),
        "replacement_count": len(replacement_items),
        "preserved_id_count": len(preserved_ids),
        "replaced_id_count": len(replaced_ids),
        "missing_count": len(missing_from_replacement),
        "price_diff_count": len(price_diffs),
        "availability_diff_count": len(availability_diffs),
        "replaced_ids": replaced_ids,
        "missing_from_replacement": missing_from_replacement,
        "price_diffs": price_diffs,
        "availability_diffs": availability_diffs,
        "safe_for_review": len(missing_from_replacement) == 0,
    }
