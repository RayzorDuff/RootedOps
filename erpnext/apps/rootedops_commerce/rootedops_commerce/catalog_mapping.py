"""Authenticated ERPNext catalog search and idempotent reviewed product creation/linking (#222).

ERPNext owns Item, Item Price, Commercial Product Content (canonical public title,
short/full description, SEO title/description, canonical gallery/alt text, channel overrides),
and Commerce Channel Mapping. Never writes WooCommerce directly.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json

import frappe
from rootedops_commerce.contract import mapping_key
from rootedops_commerce.external_receipt import finish, lock_receipt


def editorial_hash(title="", short_description="", full_description="", seo_title="", seo_description=""):
    canonical = json.dumps([
        (title or "").strip(),
        (short_description or "").strip(),
        (full_description or "").strip(),
        (seo_title or "").strip(),
        (seo_description or "").strip(),
    ], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# The dedicated catalog request integration role (RootedOps
# config/erpnext-integration-identities/catalog-requests.json). Its doctype
# permissions are granted explicitly, so it needs no ERPNext selling role.
CATALOG_REQUESTS_ROLE = "RootedOps Catalog Requests"
CATALOG_MANAGER_ROLES = {"System Manager", "Sales Manager", CATALOG_REQUESTS_ROLE}


def _require_catalog_manager():
    if not (CATALOG_MANAGER_ROLES & set(frappe.get_roles())):
        frappe.throw("Commerce catalog management requires Sales Manager or the catalog requests role",
                     frappe.PermissionError)


@frappe.whitelist(methods=["GET"])
def search_catalog(query="", provider="woocommerce", site_key="danks.store", limit=25):
    """Read-only search of existing ERPNext Items, Commercial Product Content, Prices, and Mappings."""
    _require_catalog_manager()
    limit = max(1, min(int(limit or 25), 100))
    needle = (query or "").strip().lower()
    items = frappe.get_list(
        "Item",
        filters={"disabled": 0},
        fields=["name", "item_code", "item_name", "item_group", "stock_uom", "has_variants", "variant_of"],
        limit_page_length=250,
    )
    results = []
    for item in items:
        code = item["item_code"]
        content = None
        if frappe.db.exists("Commercial Product Content", code):
            c = frappe.get_doc("Commercial Product Content", code)
            c.check_permission("read")
            content = {
                "name": c.name,
                "public_title": c.public_title,
                "publication_status": c.publication_status,
                "source_key": c.source_key,
                "editorial_hash": editorial_hash(
                    c.public_title, c.short_description, c.full_description,
                    c.seo_title, c.seo_description,
                ),
            }
        mappings = frappe.get_list(
            "Commerce Channel Mapping",
            filters={"item": code, "provider": (provider or "woocommerce").strip().lower(), "site_key": (site_key or "danks.store").strip()},
            fields=["name", "provider", "site_key", "external_product_id", "external_variation_id",
                    "external_sku", "mushroomprocess_ecommerce_id", "sync_enabled", "sync_status"],
        )
        haystack = " ".join([
            code,
            item.get("item_name") or "",
            item.get("item_group") or "",
            (content or {}).get("public_title") or "",
            " ".join((m.get("external_sku") or "") + " " + (m.get("external_product_id") or "") for m in mappings),
        ]).lower()
        if needle and needle not in haystack:
            continue
        prices = frappe.get_list(
            "Item Price",
            filters={"item_code": code, "selling": 1},
            fields=["name", "price_list", "currency", "price_list_rate", "uom"],
        )
        results.append({
            "item": item,
            "content": content,
            "prices": prices,
            "mappings": mappings,
        })
        if len(results) >= limit:
            break
    return {"schema_version": 1, "count": len(results), "results": results}


@frappe.whitelist(methods=["POST"])
def create_or_link_product(payload):
    """Idempotently establish canonical ERPNext Item, Commercial Product Content (Draft),
    Item Price, and optional Commerce Channel Mapping before or with Woo draft creation.
    """
    _require_catalog_manager()
    data = deepcopy(frappe.parse_json(payload))
    idem_key = (data.get("idempotency_key") or "").strip()
    if not idem_key:
        frappe.throw("idempotency_key is required")

    item_code = (data.get("item_code") or "").strip()
    public_title = (data.get("public_title") or "").strip()
    item_group = (data.get("item_group") or "").strip()
    stock_uom = (data.get("stock_uom") or "").strip()
    currency = (data.get("currency") or "").strip()
    price_list = (data.get("price_list") or "Standard Selling").strip()
    tax_class = (data.get("tax_class") or "pending_erp_review").strip()
    source_key = (data.get("source_key") or "").strip()
    provider = (data.get("provider") or "woocommerce").strip().lower()
    site_key = (data.get("site_key") or "danks.store").strip()

    if not all((item_code, public_title, item_group, stock_uom, currency, source_key)):
        frappe.throw("Reviewed item_code, public_title, item_group, stock_uom, currency, and source_key are required")

    try:
        rate = Decimal(str(data["price"]))
        if not rate.is_finite() or rate <= 0 or rate != rate.quantize(Decimal("0.01")):
            raise ValueError
    except (KeyError, TypeError, InvalidOperation, ValueError):
        frappe.throw("Explicit positive reviewed price is required; never default to zero")

    receipt = lock_receipt("catalog_product", [idem_key], data)
    if receipt.result:
        return json.loads(receipt.result)

    full_desc = data.get("full_description") or ""
    short_desc = data.get("short_description") or ""
    seo_title = data.get("seo_title") or ""
    seo_desc = data.get("seo_description") or ""

    if not frappe.db.exists("Item", item_code):
        item_doc = frappe.get_doc({
            "doctype": "Item",
            "item_code": item_code,
            "item_name": public_title,
            "item_group": item_group,
            "stock_uom": stock_uom,
            "is_stock_item": 0,
            "description": full_desc,
        })
        item_doc.insert()
    else:
        existing_item = frappe.get_doc("Item", item_code)
        existing_item.check_permission("read")
        if existing_item.item_group != item_group or existing_item.stock_uom != stock_uom:
            frappe.throw("Existing ERP Item group/UOM differs from reviewed payload")

    provenance = {"created_via": "catalog_mapping"}
    if tax_class != "pending_erp_review":
        provenance["tax_class"] = tax_class
    if not frappe.db.exists("Commercial Product Content", item_code):
        content_doc = frappe.get_doc({
            "doctype": "Commercial Product Content",
            "item": item_code,
            "public_title": public_title,
            "publication_status": "Draft",
            "short_description": short_desc,
            "full_description": full_desc,
            "seo_title": seo_title,
            "seo_description": seo_desc,
            "source_key": source_key,
            "source_payload": json.dumps(provenance, sort_keys=True),
        })
        content_doc.insert()
    else:
        content_doc = frappe.get_doc("Commercial Product Content", item_code)
        content_doc.check_permission("read")
        if content_doc.source_key and content_doc.source_key != source_key:
            frappe.throw("Existing Commercial Product Content source_key conflict")

    # Reviewed Item Price (never silently overwrite an existing different price)
    pl_doc = frappe.get_doc("Price List", price_list)
    pl_doc.check_permission("read")
    if not pl_doc.selling or not pl_doc.enabled or pl_doc.currency != currency:
        frappe.throw("Reviewed selling Price List currency mismatch")
    existing_prices = frappe.get_list(
        "Item Price",
        filters={"item_code": item_code, "price_list": price_list, "currency": currency, "uom": stock_uom},
        fields=["name", "price_list_rate"],
    )
    if existing_prices:
        if len(existing_prices) > 1 or Decimal(str(existing_prices[0]["price_list_rate"])) != rate:
            frappe.throw("Existing Item Price differs from reviewed price; reconcile explicitly")
        price_name = existing_prices[0]["name"]
    else:
        price_doc = frappe.get_doc({
            "doctype": "Item Price",
            "item_code": item_code,
            "price_list": price_list,
            "currency": currency,
            "uom": stock_uom,
            "price_list_rate": float(rate),
            "selling": 1,
        })
        price_doc.insert()
        price_name = price_doc.name

    mapping_name = None
    ext_prod = (data.get("external_product_id") or "").strip()
    ext_var = (data.get("external_variation_id") or "").strip()
    if ext_prod:
        key = mapping_key(provider, site_key, ext_prod, ext_var or None)
        if frappe.db.exists("Commerce Channel Mapping", key):
            m_doc = frappe.get_doc("Commerce Channel Mapping", key)
            m_doc.check_permission("read")
            if m_doc.item != item_code:
                frappe.throw("External channel identity already belongs to another ERP Item")
            mapping_name = m_doc.name
        else:
            m_doc = frappe.get_doc({
                "doctype": "Commerce Channel Mapping",
                "item": item_code,
                "provider": provider,
                "site_key": site_key,
                "external_product_id": ext_prod,
                "external_variation_id": ext_var,
                "external_sku": (data.get("sku") or "").strip(),
                "mushroomprocess_ecommerce_id": str(data.get("ecommerce_id") or ""),
                "sync_enabled": 0,
                "sync_status": "Pending",
            })
            m_doc.insert()
            mapping_name = m_doc.name

    result = {
        "erp_item_code": item_code,
        "erp_content_name": content_doc.name,
        "erp_public_title": content_doc.public_title,
        "erp_publication_status": content_doc.publication_status,
        "erp_editorial_hash": editorial_hash(
            content_doc.public_title, content_doc.short_description,
            content_doc.full_description, content_doc.seo_title, content_doc.seo_description,
        ),
        "item_price_name": price_name,
        "erp_channel_mapping_name": mapping_name,
        "source_key": source_key,
        "tax_class": tax_class,
        "woo_synchronized": False,
    }
    return finish(receipt, result)


FAMILY_SOURCE_PREFIX = "mp-family:"


@frappe.whitelist(methods=["POST"])
def create_family_content(payload):
    """Idempotently create the canonical editorial record of one product family parent.

    The anchor Item is non-stock and non-sales: it owns only the parent title and
    descriptions, never a price, tax classification, channel mapping or stock.
    Existing content is returned unchanged; ERPNext owns it after creation.
    """
    _require_catalog_manager()
    data = deepcopy(frappe.parse_json(payload))
    values = {k: (data.get(k) or "").strip() for k in ("item_code", "public_title", "item_group", "stock_uom",
                                                       "source_key")}
    if not all(values.values()):
        frappe.throw("Reviewed item_code, public_title, item_group, stock_uom and source_key are required")
    code, source_key = values["item_code"], values["source_key"]
    family = source_key[len(FAMILY_SOURCE_PREFIX):] if source_key.startswith(FAMILY_SOURCE_PREFIX) else ""
    if not family or code != "MPF-" + family.upper():
        frappe.throw("A family anchor uses the Item code MPF-<KEY> and the source key mp-family:<key>")

    if not frappe.db.exists("Item", code):
        frappe.get_doc({
            "doctype": "Item", "item_code": code, "item_name": values["public_title"],
            "item_group": values["item_group"], "stock_uom": values["stock_uom"], "is_stock_item": 0,
            "is_sales_item": 0, "description": data.get("full_description") or "",
        }).insert()
    else:
        item = frappe.get_doc("Item", code)
        item.check_permission("read")
        if item.is_sales_item or item.is_stock_item:
            frappe.throw("Item %s exists and is not a product family anchor" % code)

    if not frappe.db.exists("Commercial Product Content", code):
        content = frappe.get_doc({
            "doctype": "Commercial Product Content", "item": code, "public_title": values["public_title"],
            "publication_status": "Draft", "short_description": data.get("short_description") or "",
            "full_description": data.get("full_description") or "", "source_key": source_key,
        })
        content.insert()
        content.reload()
        # Remembers what the operator approved in MushroomProcess, as ERPNext stored it.
        content.db_set("source_payload", json.dumps({
            "created_via": "product_family",
            "family_editorial_hash": editorial_hash(content.public_title, content.short_description,
                                                    content.full_description, content.seo_title,
                                                    content.seo_description),
        }, sort_keys=True))
    else:
        content = frappe.get_doc("Commercial Product Content", code)
        content.check_permission("read")
        if content.source_key != source_key:
            frappe.throw("Existing Commercial Product Content source_key conflict")

    return {
        "erp_item_code": code, "erp_content_name": content.name, "public_title": content.public_title,
        "short_description": content.short_description or "", "full_description": content.full_description or "",
        "seo_title": content.seo_title or "", "seo_description": content.seo_description or "",
        "publication_status": content.publication_status, "source_key": source_key,
    }


@frappe.whitelist(methods=["POST"])
def sync_channel_mapping(payload):
    """Create or update Commerce Channel Mapping status without altering immutable channel keys."""
    _require_catalog_manager()
    data = deepcopy(frappe.parse_json(payload))
    item_code = (data.get("item_code") or "").strip()
    provider = (data.get("provider") or "woocommerce").strip().lower()
    site_key = (data.get("site_key") or "danks.store").strip()
    ext_prod = (data.get("external_product_id") or "").strip()
    ext_var = (data.get("external_variation_id") or "").strip()
    if not all((item_code, provider, site_key, ext_prod)):
        frappe.throw("item_code, provider, site_key, and external_product_id are required")

    key = mapping_key(provider, site_key, ext_prod, ext_var or None)
    if frappe.db.exists("Commerce Channel Mapping", key):
        doc = frappe.get_doc("Commerce Channel Mapping", key)
        doc.check_permission("write")
        if doc.item != item_code:
            frappe.throw("Channel mapping belongs to a different ERP Item")
        if "external_sku" in data and data["external_sku"] is not None:
            doc.external_sku = str(data["external_sku"]).strip()
        if "ecommerce_id" in data and data["ecommerce_id"] is not None:
            doc.mushroomprocess_ecommerce_id = str(data["ecommerce_id"]).strip()
        if "sync_enabled" in data:
            doc.sync_enabled = 1 if data["sync_enabled"] else 0
        if "sync_status" in data and data["sync_status"] in ("Pending", "Synced", "Error"):
            doc.sync_status = data["sync_status"]
        if "last_error" in data:
            doc.last_error = data["last_error"] or ""
        if doc.sync_status == "Synced":
            doc.last_synced = frappe.utils.now_datetime()
        doc.save()
    else:
        doc = frappe.get_doc({
            "doctype": "Commerce Channel Mapping",
            "item": item_code,
            "provider": provider,
            "site_key": site_key,
            "external_product_id": ext_prod,
            "external_variation_id": ext_var,
            "external_sku": (data.get("external_sku") or "").strip(),
            "mushroomprocess_ecommerce_id": str(data.get("ecommerce_id") or ""),
            "sync_enabled": 1 if data.get("sync_enabled") else 0,
            "sync_status": data.get("sync_status") if data.get("sync_status") in ("Pending", "Synced", "Error") else "Pending",
            "last_error": data.get("last_error") or "",
        })
        doc.insert()
    return {"name": doc.name, "item": doc.item, "sync_enabled": bool(doc.sync_enabled), "sync_status": doc.sync_status}
