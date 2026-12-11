"""Reviewed dynamic catalog cohort, idempotent draft product creation, and editorial drift checks (#222).

Preserves system ownership:
- MushroomProcess owns physical inventory, mappings, reservations, and fulfillment.
- ERPNext owns Item, Item Price, Commercial Product Content (canonical title/descriptions/SEO/gallery),
  and Commerce Channel Mapping.
- WooCommerce projects ERPNext content and MP availability while owning storefront layout & media.
"""
from decimal import Decimal, InvalidOperation
import hashlib
import json

from editorial_projection import SEO, PROTECTED

LEGACY_COHORT_IDS = frozenset(range(62, 86))


def editorial_hash(title="", short_description="", full_description="", seo_title="", seo_description=""):
    canonical = json.dumps([
        (title or "").strip(),
        (short_description or "").strip(),
        (full_description or "").strip(),
        (seo_title or "").strip(),
        (seo_description or "").strip(),
    ], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def woo_meta_value(woo_product, key):
    for row in woo_product.get("meta_data") or []:
        if row.get("key") == key:
            return row.get("value") or ""
    return ""


def woo_editorial_hash(woo_product):
    return editorial_hash(
        woo_product.get("name") or "",
        woo_product.get("short_description") or "",
        woo_product.get("description") or "",
        woo_meta_value(woo_product, "_rootedops_seo_title"),
        woo_meta_value(woo_product, "_rootedops_seo_description"),
    )


def detect_editorial_drift(erp_content, woo_product):
    """Read-only comparison of canonical ERPNext Commercial Product Content vs observed WooCommerce fields.

    Never writes to WooCommerce and never reverse-syncs WooCommerce into ERPNext.
    Images and protected WooCommerce presentation fields are intentionally excluded.
    """
    erp_fields = {
        "title": (erp_content.get("public_title") or "").strip(),
        "short_description": (erp_content.get("short_description") or "").strip(),
        "full_description": (erp_content.get("full_description") or "").strip(),
        "seo_title": (erp_content.get("seo_title") or "").strip(),
        "seo_description": (erp_content.get("seo_description") or "").strip(),
    }
    woo_fields = {
        "title": (woo_product.get("name") or "").strip(),
        "short_description": (woo_product.get("short_description") or "").strip(),
        "full_description": (woo_product.get("description") or "").strip(),
        "seo_title": woo_meta_value(woo_product, "_rootedops_seo_title").strip(),
        "seo_description": woo_meta_value(woo_product, "_rootedops_seo_description").strip(),
    }
    e_hash = editorial_hash(**erp_fields)
    w_hash = editorial_hash(**woo_fields)
    diffs = sorted(k for k in erp_fields if erp_fields[k] != woo_fields[k])
    if not diffs:
        status = "in_sync"
        detail = ""
    elif (woo_product.get("status") or "").lower() == "draft" and not woo_fields["full_description"] and not woo_fields["short_description"]:
        status = "pending_projection"
        detail = "WooCommerce draft awaiting reviewed editorial projection: " + ", ".join(diffs)
    else:
        status = "drift_detected"
        detail = "Channel differs from canonical ERPNext content on: " + ", ".join(diffs)
    return {
        "erp_editorial_hash": e_hash,
        "woo_editorial_hash": w_hash,
        "editorial_drift_status": status,
        "editorial_drift_detail": detail,
        "changed_fields": diffs,
    }


def validate_cohort_rows(rows, *, require_nonempty=True, min_count=1):
    if not isinstance(rows, list):
        raise ValueError("Reviewed mapping cohort list required")
    if require_nonempty and len(rows) < min_count:
        raise ValueError(f"Reviewed cohort requires at least {min_count} mapping(s); found {len(rows)}")
    seen_ec, seen_woo, seen_sku, seen_source = set(), set(), set(), set()
    for row in rows:
        ec_id = row.get("ecommerce_id")
        woo_id = row.get("woo_id")
        sku = (row.get("sku") or "").strip()
        source_key = (row.get("source_key") or "").strip()
        if type(ec_id) is not int or ec_id <= 0:
            raise ValueError("Positive integer ecommerce_id required in reviewed cohort")
        if type(woo_id) is not int or woo_id <= 0:
            raise ValueError(f"Positive integer woo_id required for ecommerce_id {ec_id}")
        if not sku or not source_key:
            raise ValueError(f"Non-empty sku and source_key required for ecommerce_id {ec_id}")
        if ec_id in seen_ec:
            raise ValueError(f"Duplicate ecommerce_id {ec_id} in reviewed cohort")
        if woo_id in seen_woo:
            raise ValueError(f"Duplicate woo_id {woo_id} in reviewed cohort")
        if sku.upper() in seen_sku:
            raise ValueError(f"Duplicate SKU {sku} in reviewed cohort")
        if source_key in seen_source:
            raise ValueError(f"Duplicate source_key {source_key} in reviewed cohort")
        seen_ec.add(ec_id)
        seen_woo.add(woo_id)
        seen_sku.add(sku.upper())
        seen_source.add(source_key)
    return rows


def load_reviewed_cohort(mp, config, *, site="danks.store", provider="woocommerce"):
    """Load the active reviewed mapping cohort consistently for stock publication and order admission.

    Supports:
    - catalog_mode == 'dynamic_reviewed': reads versioned cohort from MP mp_catalog_worker('active_cohort').
    - default/legacy mode: preserves exact existing 24-product cohort (ecommerce_id 62..85).
    """
    mode = config.get("catalog_mode", "legacy_24")
    if mode == "legacy_24":
        mappings = config.get("published_inventory")
        if not isinstance(mappings, list) or len(mappings) != 24:
            raise ValueError("Reviewed 24-product inventory cohort required")
        if {m["ecommerce_id"] for m in mappings} != set(LEGACY_COHORT_IDS):
            raise ValueError("Inventory cohort differs from reviewed owner handoff")
        if len({m["woo_id"] for m in mappings}) != 24:
            raise ValueError("Duplicate Woo stock target")
        return {
            "catalog_mode": "legacy_24",
            "cohort_revision": "legacy-24-62-85",
            "active_mappings": mappings,
            "paused_mappings": [],
            "disable_pending_mappings": [],
            "order_mappings": [],
        }

    if mode != "dynamic_reviewed":
        raise ValueError(f"Unsupported catalog_mode: {mode}")

    with mp.connect() as db:
        raw = db.execute(
            "SELECT public.mp_catalog_worker(%s::jsonb)",
            (json.dumps({"action": "active_cohort", "provider": provider, "site_key": site}),),
        ).fetchone()[0]
    cohort = json.loads(raw) if isinstance(raw, str) else raw
    min_active = int(config.get("min_active_mappings", 1))
    active = validate_cohort_rows(cohort.get("active_mappings") or [], require_nonempty=min_active > 0, min_count=min_active)
    disable_pending = validate_cohort_rows(cohort.get("disable_pending_mappings") or [], require_nonempty=False, min_count=0)
    # Active and disable_pending sets must never share a Woo target
    overlap = {m["woo_id"] for m in active} & {m["woo_id"] for m in disable_pending}
    if overlap:
        raise ValueError(f"Woo target(s) simultaneously active and disable_pending: {sorted(overlap)}")
    return {
        "catalog_mode": "dynamic_reviewed",
        "cohort_revision": cohort.get("cohort_revision") or "",
        "active_mappings": active,
        "paused_mappings": cohort.get("paused_mappings") or [],
        "disable_pending_mappings": disable_pending,
        "order_mappings": cohort.get("order_mappings") or [],
    }


def bootstrap_existing_cohort(mp, config, *, actor, reason="Bootstrap existing 24-product reviewed cohort",
                              site="danks.store", provider="woocommerce"):
    """Idempotently bootstrap the existing reviewed cohort from private orders.json into MP 074."""
    published = config.get("published_inventory") or []
    if not published:
        raise ValueError("Existing published_inventory cohort required for bootstrap")
    validate_cohort_rows(published, require_nonempty=True, min_count=1)
    payload_rows = [{
        "ecommerce_id": row["ecommerce_id"],
        "woo_id": str(row["woo_id"]),
        "sku": row["sku"],
        "source_key": row["source_key"],
    } for row in published]
    with mp.connect() as db:
        raw = db.execute(
            "SELECT public.mp_catalog_worker(%s::jsonb)",
            (json.dumps({
                "action": "bootstrap_cohort",
                "provider": provider,
                "site_key": site,
                "actor": actor,
                "reason": reason,
                "mappings": payload_rows,
            }),),
        ).fetchone()[0]
        db.commit()
    return json.loads(raw) if isinstance(raw, str) else raw


def merge_order_admission_config(config, cohort):
    """Build consistent order-admission mappings and approved_item_codes from the reviewed cohort.

    Disabled mappings are emitted with enabled=False so new orders fail closed ('item_disabled'),
    while existing open orders and reservations remain intact.
    """
    if cohort.get("catalog_mode") != "dynamic_reviewed":
        return dict(config.get("mappings") or {}), list(config.get("approved_item_codes") or [])
    mappings = dict(config.get("mappings") or {})
    approved_items = set(config.get("approved_item_codes") or [])
    for row in cohort.get("order_mappings") or []:
        woo_key = str(row["woo_id"])
        entry = {
            "sku": row["sku"],
            "erp_item_code": row["erp_item_code"],
            "ecommerce_id": row["ecommerce_id"],
            "enabled": bool(row.get("enabled", False)),
        }
        if row.get("product_id"):
            entry["product_id"] = row["product_id"]
        mappings[woo_key] = entry
        if row.get("enabled") and row.get("erp_item_code"):
            approved_items.add(row["erp_item_code"])
    return mappings, sorted(approved_items)


def execute_new_product_request(mp, erp, woo, req, *, actor="catalog-worker", price_list="Standard Selling"):
    """Execute one claimed MP create_new_product request with canonical ERP-first creation,
    idempotent WooCommerce non-sellable draft creation, and safe uncertain recovery.

    - Never auto-publishes products.
    - Never fabricates $0 price or infers tax policy.
    - Never overwrites existing WooCommerce imagery or protected fields.
    """
    request_id = str(req["request_id"])
    claim_token = str(req["claim_token"]) if req.get("claim_token") else None
    idem_key = req["idempotency_key"]
    p = dict(req["payload"])
    sku = (p.get("sku") or "").strip()
    title = (p.get("public_title") or "").strip()
    erp_item_code = (p.get("erp_item_code") or sku).strip()
    source_key = (p.get("source_key") or f"rootedops:catalog:{idem_key}").strip()
    product_type = p.get("product_type") or "simple"
    parent_woo_id = (str(p["parent_woo_id"]).strip() if p.get("parent_woo_id") else None)

    try:
        price = Decimal(str(p["price"]))
        if not price.is_finite() or price <= 0 or price != price.quantize(Decimal("0.01")):
            raise ValueError
    except (KeyError, TypeError, InvalidOperation, ValueError):
        raise ValueError("Explicit positive reviewed price required")

    if not all((sku, title, erp_item_code, p.get("uom"), p.get("category"), p.get("currency"), p.get("tax_class"))):
        raise ValueError("Incomplete reviewed product creation payload")

    # 1. Establish canonical ERPNext Item, Commercial Product Content (Draft), and Item Price FIRST
    erp_payload = {
        "idempotency_key": idem_key,
        "item_code": erp_item_code,
        "public_title": title,
        "item_group": p["category"],
        "stock_uom": p["uom"],
        "price": format(price, ".2f"),
        "currency": p["currency"],
        "price_list": price_list,
        "tax_class": p["tax_class"],
        "source_key": source_key,
        "provider": req.get("provider", "woocommerce"),
        "site_key": req.get("site_key", "danks.store"),
        "sku": sku,
        "ecommerce_id": req.get("ecommerce_id"),
    }
    erp_res = erp.request(
        erp.base + "/api/method/rootedops_commerce.catalog_mapping.create_or_link_product",
        erp.authorization,
        "POST",
        {"payload": json.dumps(erp_payload)},
    )["message"]

    # 2. Idempotent WooCommerce non-sellable draft creation (reconcile existing by source_key/SKU first!)
    try:
        existing = woo.find_by_source_or_sku(source_key=source_key, sku=sku, parent_woo_id=parent_woo_id)
        if existing is not None:
            woo_doc = existing
        else:
            draft_body = {
                "name": title,
                "sku": sku,
                "status": "draft",
                "catalog_visibility": "hidden",
                "regular_price": format(price, ".2f"),
                "manage_stock": True,
                "stock_quantity": 0,
                "backorders": "no",
                "meta_data": [
                    {"key": "_rootedops_source_key", "value": source_key},
                    {"key": "_rootedops_tax_class_review", "value": p["tax_class"]},
                ],
            }
            if p.get("weight_oz"):
                draft_body["weight"] = str(p["weight_oz"])
            if p.get("dimensions"):
                draft_body["dimensions"] = p["dimensions"]
            if product_type == "variation":
                if not parent_woo_id:
                    raise ValueError("parent_woo_id required for variation draft")
                woo_doc = woo.create_variation_draft(parent_woo_id, draft_body)
            else:
                draft_body["type"] = "simple"
                woo_doc = woo.create_simple_draft(draft_body)
    except Exception as exc:
        with mp.connect() as db:
            db.execute(
                "SELECT public.mp_catalog_worker(%s::jsonb)",
                (json.dumps({
                    "action": "mark_uncertain",
                    "request_id": request_id,
                    "claim_token": claim_token,
                    "error": f"WooCommerce draft creation uncertain ({type(exc).__name__}); reconcile with same idempotency_key",
                }),),
            )
            db.commit()
        raise

    if woo_doc.get("status") != "draft":
        raise ValueError("WooCommerce newly created record must remain non-sellable draft")

    if product_type == "variation":
        ext_prod_id = str(parent_woo_id)
        ext_var_id = str(woo_doc["id"])
    else:
        ext_prod_id = str(woo_doc["id"])
        ext_var_id = None

    # 3. Link Commerce Channel Mapping in ERPNext (sync_enabled=0 until explicit activation!)
    ccm_res = erp.request(
        erp.base + "/api/method/rootedops_commerce.catalog_mapping.sync_channel_mapping",
        erp.authorization,
        "POST",
        {"payload": json.dumps({
            "item_code": erp_res["erp_item_code"],
            "provider": req.get("provider", "woocommerce"),
            "site_key": req.get("site_key", "danks.store"),
            "external_product_id": ext_prod_id,
            "external_variation_id": ext_var_id or "",
            "external_sku": sku,
            "ecommerce_id": req.get("ecommerce_id"),
            "sync_enabled": False,
            "sync_status": "Pending",
        })},
    )["message"]

    drift = detect_editorial_drift(
        {"public_title": erp_res["erp_public_title"], "short_description": "", "full_description": "", "seo_title": "", "seo_description": ""},
        woo_doc,
    )

    completion = {
        "erp_item_code": erp_res["erp_item_code"],
        "erp_content_name": erp_res["erp_content_name"],
        "erp_channel_mapping_name": ccm_res["name"],
        "erp_public_title": erp_res["erp_public_title"],
        "erp_publication_status": erp_res["erp_publication_status"],
        "erp_editorial_hash": erp_res["erp_editorial_hash"],
        "sku": sku,
        "external_product_id": ext_prod_id,
        "external_variation_id": ext_var_id,
        "woo_title": woo_doc.get("name") or title,
        "woo_status": woo_doc.get("status") or "draft",
        "woo_editorial_hash": drift["woo_editorial_hash"],
        "editorial_drift_status": drift["editorial_drift_status"],
        "source_key": source_key,
    }
    with mp.connect() as db:
        db.execute(
            "SELECT public.mp_catalog_worker(%s::jsonb)",
            (json.dumps({
                "action": "complete_request",
                "request_id": request_id,
                "claim_token": claim_token,
                "actor": actor,
                "reason": "Completed coordinated ERP canonical + WooCommerce draft creation",
                "result": completion,
            }),),
        )
        db.commit()
    return completion
