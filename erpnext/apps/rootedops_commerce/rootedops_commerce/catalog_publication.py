"""Authenticated ERPNext commercial catalog publication export, reviewed backfill, and receipt APIs (#86).

ERPNext owns shared product titles, short/full descriptions, shared SEO metadata,
commercial identifiers (SKU/barcode/GTIN), base pricing, and explicit channel overrides.
WordPress owns primary public media assets and storefront presentation.
MushroomProcess owns physical inventory and operational availability.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json

import frappe
from rootedops_commerce.catalog_mapping import editorial_hash
from rootedops_commerce.contract import mapping_key
from rootedops_commerce.external_receipt import finish, lock_receipt

BACKFILL_FIELDS = ("public_title", "short_description", "full_description", "seo_title", "seo_description")


def _require_catalog_manager():
    if not ({"System Manager", "Sales Manager"} & set(frappe.get_roles())):
        frappe.throw("Commerce catalog publication requires Sales Manager", frappe.PermissionError)


def _canonical_digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _extract_gtin(erp_item):
    """Extract preferred commercial barcode (UPC/EAN/GTIN) from Item.barcodes child table."""
    barcodes = erp_item.get("barcodes") or []
    preferred = ("UPC-A", "UPC", "EAN", "EAN-13", "GTIN", "GTIN-12", "GTIN-13", "GTIN-14")
    for btype in preferred:
        for row in barcodes:
            if (row.get("barcode_type") or "").strip().upper() == btype and (row.get("barcode") or "").strip():
                return (row.get("barcode") or "").strip()
    for row in barcodes:
        if (row.get("barcode") or "").strip():
            return (row.get("barcode") or "").strip()
    return ""


@frappe.whitelist(methods=["GET"])
def export_publication_catalog(
    provider="woocommerce",
    site_key="danks.store",
    price_list="Standard Selling",
    only_approved=1,
    limit=200,
    offset=0,
):
    """Paginated read-only export of authoritative ERPNext commercial records for channel projection."""
    _require_catalog_manager()
    prov = (provider or "woocommerce").strip().lower()
    site = (site_key or "danks.store").strip()
    pl = (price_list or "Standard Selling").strip()
    approved_only = only_approved in (True, 1, "1", "true", "True")
    limit = max(1, min(int(limit or 200), 1000))
    offset = max(0, int(offset or 0))

    mappings = frappe.get_list(
        "Commerce Channel Mapping",
        filters={"provider": prov, "site_key": site},
        fields=[
            "name", "item", "provider", "site_key", "external_product_id",
            "external_variation_id", "external_sku", "mushroomprocess_ecommerce_id",
            "sync_enabled", "sync_status", "last_synced", "last_error",
        ],
        order_by="item asc, name asc",
        limit_start=offset,
        limit_page_length=limit,
    )
    total = frappe.db.count("Commerce Channel Mapping", {"provider": prov, "site_key": site})

    records = []
    by_item = {}
    for m in mappings:
        by_item.setdefault(m["item"], []).append(m)

    for code, item_mappings in by_item.items():
        if not frappe.db.exists("Item", code):
            continue
        erp_item = frappe.get_doc("Item", code)
        erp_item.check_permission("read")
        content = None
        if frappe.db.exists("Commercial Product Content", code):
            c = frappe.get_doc("Commercial Product Content", code)
            c.check_permission("read")
            if approved_only and c.publication_status != "Published":
                continue
            overrides = [
                {
                    "provider": (ov.get("provider") or "").strip().lower(),
                    "site_key": (ov.get("site_key") or "").strip(),
                    "title": ov.get("title") or "",
                    "short_description": ov.get("short_description") or "",
                    "full_description": ov.get("full_description") or "",
                    "seo_title": ov.get("seo_title") or "",
                    "seo_description": ov.get("seo_description") or "",
                    "price_override": str(ov.get("price_override")) if ov.get("price_override") else "",
                }
                for ov in (c.get("channel_overrides") or [])
            ]
            gallery = [
                {
                    "image_url": g.get("image_url") or "",
                    "alt_text": g.get("alt_text") or "",
                    "sort_order": int(g.get("sort_order") or 0),
                }
                for g in (c.get("gallery") or [])
            ]
            content = {
                "name": c.name,
                "item": c.item,
                "public_title": c.public_title or "",
                "publication_status": c.publication_status or "Draft",
                "short_description": c.short_description or "",
                "full_description": c.full_description or "",
                "seo_title": c.seo_title or "",
                "seo_description": c.seo_description or "",
                "source_key": c.source_key or "",
                "modified": str(c.modified or ""),
                "editorial_hash": editorial_hash(
                    c.public_title, c.short_description, c.full_description,
                    c.seo_title, c.seo_description,
                ),
                "channel_overrides": overrides,
                "gallery": gallery,
            }
        elif approved_only:
            continue

        prices = frappe.get_list(
            "Item Price",
            filters={"item_code": code, "price_list": pl, "selling": 1},
            fields=["name", "price_list", "currency", "price_list_rate", "uom", "valid_from", "valid_upto"],
        )
        for price in prices:
            price["item_price_rate"] = format(Decimal(str(price.pop("price_list_rate"))), ".2f")

        records.append({
            "item": {
                "item_code": erp_item.item_code,
                "item_name": erp_item.item_name or "",
                "item_group": erp_item.item_group or "",
                "stock_uom": erp_item.stock_uom or "",
                "disabled": int(erp_item.disabled or 0),
                "has_variants": int(erp_item.has_variants or 0),
                "variant_of": erp_item.variant_of or "",
                "gtin": _extract_gtin(erp_item),
                "barcodes": [
                    {"barcode": b.get("barcode") or "", "barcode_type": b.get("barcode_type") or ""}
                    for b in (erp_item.get("barcodes") or [])
                ],
                "taxes": [{"item_tax_template": t.item_tax_template} for t in (erp_item.get("taxes") or [])],
            },
            "content": content,
            "prices": prices,
            "mappings": item_mappings,
        })

    return {
        "schema_version": 1,
        "provider": prov,
        "site_key": site,
        "price_list": pl,
        "total_mappings": total,
        "offset": offset,
        "limit": limit,
        "count": len(records),
        "records": records,
    }


@frappe.whitelist(methods=["POST"])
def apply_reviewed_backfill(payload):
    """Apply a digest-locked, explicitly reviewed one-time backfill to ERPNext Commercial Product Content.

    - Populates missing/blank ERP fields from reviewed destination values.
    - Refuses to overwrite non-empty ERP values unless the entry explicitly sets
      `allow_overwrite=True` AND supplies `expected_before` matching the live ERP value.
    - Never alters Item Price, stock, accounting, or WooCommerce directly.
    """
    _require_catalog_manager()
    data = deepcopy(frappe.parse_json(payload))
    idem_key = (data.get("idempotency_key") or "").strip()
    approve_digest = (data.get("approve_digest") or "").strip()
    entries = data.get("entries") or []
    if not idem_key or not approve_digest or not isinstance(entries, list) or not entries:
        frappe.throw("idempotency_key, approve_digest, and non-empty entries are required")

    computed = _canonical_digest({"entries": entries})
    if computed != approve_digest:
        frappe.throw("Backfill approve_digest mismatch; recompute reviewed backfill plan")

    receipt = lock_receipt("catalog_backfill", [idem_key], {"approve_digest": approve_digest})
    if receipt.result:
        return json.loads(receipt.result)

    updated = []
    for entry in entries:
        code = (entry.get("item_code") or "").strip()
        updates = entry.get("fields") or {}
        allow_overwrite = bool(entry.get("allow_overwrite"))
        expected_before = entry.get("expected_before") or {}
        if not code or not updates or not frappe.db.exists("Commercial Product Content", code):
            frappe.throw(f"Valid existing Commercial Product Content required for backfill: {code}")
        doc = frappe.get_doc("Commercial Product Content", code)
        doc.check_permission("write")
        changed_fields = []
        for field, new_val in updates.items():
            if field not in BACKFILL_FIELDS:
                frappe.throw(f"Unsupported backfill field: {field}")
            val = (new_val or "").strip() if field != "full_description" else (new_val or "")
            if not val:
                frappe.throw(f"Refusing blank backfill value for {code}.{field}")
            cur = (doc.get(field) or "").strip() if field != "full_description" else (doc.get(field) or "")
            if cur and cur != val:
                if not allow_overwrite:
                    frappe.throw(f"Conflict: {code}.{field} is non-empty; explicit conflict resolution required")
                exp = expected_before.get(field)
                if exp is None or exp != (doc.get(field) or ""):
                    frappe.throw(f"Stale conflict resolution expected_before for {code}.{field}")
            if cur != val:
                doc.set(field, val)
                changed_fields.append(field)
        if changed_fields:
            doc.save()
            updated.append({"item_code": code, "fields": sorted(changed_fields), "modified": str(doc.modified)})

    result = {
        "schema_version": 1,
        "idempotency_key": idem_key,
        "approve_digest": approve_digest,
        "updated_count": len(updated),
        "updated": updated,
        "stock_changed": False,
        "prices_changed": False,
    }
    return finish(receipt, result)


@frappe.whitelist(methods=["POST"])
def record_publication_receipt(payload):
    """Record durable commercial catalog publication readback on Commerce Channel Mapping."""
    _require_catalog_manager()
    data = deepcopy(frappe.parse_json(payload))
    idem_key = (data.get("idempotency_key") or "").strip()
    provider = (data.get("provider") or "woocommerce").strip().lower()
    site_key = (data.get("site_key") or "danks.store").strip()
    ext_prod = (data.get("external_product_id") or "").strip()
    ext_var = (data.get("external_variation_id") or "").strip()
    status = (data.get("sync_status") or "Synced").strip()
    if status not in ("Pending", "Synced", "Error"):
        frappe.throw("Invalid sync_status")
    if not idem_key or not ext_prod:
        frappe.throw("idempotency_key and external_product_id are required")

    receipt = lock_receipt("catalog_pub", [idem_key], data)
    if receipt.result:
        return json.loads(receipt.result)

    key = mapping_key(provider, site_key, ext_prod, ext_var or None)
    if not frappe.db.exists("Commerce Channel Mapping", key):
        frappe.throw(f"Commerce Channel Mapping not found: {key}")
    doc = frappe.get_doc("Commerce Channel Mapping", key)
    doc.check_permission("write")
    doc.sync_status = status
    doc.last_error = (data.get("last_error") or "")[:140]
    if status == "Synced":
        doc.last_synced = frappe.utils.now_datetime()
    doc.save()
    result = {
        "name": doc.name,
        "item": doc.item,
        "sync_status": doc.sync_status,
        "last_synced": str(doc.last_synced or ""),
        "last_error": doc.last_error or "",
    }
    return finish(receipt, result)
