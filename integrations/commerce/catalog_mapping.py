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


SUPPORTED_CATALOG_MODES = ("legacy_24", "dynamic_reviewed")


def validate_legacy_24_rollback(mp, config, *, site="danks.store", provider="woocommerce"):
    """Enforce rollback preconditions before operating in legacy_24 when MP 074 has dynamic state.

    Prevents a rollback to legacy_24 from silently reactivating disabled/paused legacy products,
    exposing stale quantities, or orphaning active/open-order dynamic mappings outside IDs 62..85.
    Pre-074 or unbootstrapped databases (where mp_catalog_mappings is empty) pass cleanly.
    """
    if mp is None or not callable(getattr(mp, "connect", None)):
        return {"checked": False, "reason": "no_mp_connection"}
    try:
        with mp.connect() as db:
            raw = db.execute(
                "SELECT public.mp_catalog_worker(%s::jsonb)",
                (json.dumps({"action": "active_cohort", "provider": provider, "site_key": site}),),
            ).fetchone()[0]
    except Exception as exc:
        # Allow pre-074 installations where mp_catalog_worker does not yet exist to keep running legacy_24.
        msg = str(exc).lower()
        if msg.splitlines()[0] == "function public.mp_catalog_worker(jsonb) does not exist":
            return {"checked": False, "reason": "pre_074_schema"}
        raise

    cohort = json.loads(raw) if isinstance(raw, str) else (raw or {})
    if not all(isinstance(cohort.get(k), list) for k in (
            "active_mappings", "paused_mappings", "disable_pending_mappings",
            "order_mappings", "disabled_ecommerce_ids")):
        raise ValueError("Incomplete rollback evidence")
    active = cohort["active_mappings"]
    paused = cohort.get("paused_mappings") or []
    disable_pending = cohort.get("disable_pending_mappings") or []
    order_mappings = cohort.get("order_mappings") or []
    disabled_ids = [int(ec) for ec in (cohort.get("disabled_ecommerce_ids") or [])]

    # Unbootstrapped / empty MP 074 state (no active, paused, disabled, or open-order dynamic rows):
    # safe for normal pre-cutover legacy_24 operation.
    if not (active or paused or disable_pending or order_mappings or disabled_ids):
        return {"checked": True, "safe": True, "state": "unbootstrapped"}

    legacy_rows = config.get("published_inventory") or []
    if legacy_rows:
        legacy_by_ec = {
            int(m["ecommerce_id"]): {
                "woo_id": str(m["woo_id"]),
                "sku": (m.get("sku") or ""),
                "source_key": (m.get("source_key") or ""),
            }
            for m in legacy_rows
        }
    else:
        legacy_by_ec = {
            int(m["ecommerce_id"]): {
                "woo_id": str(woo_id),
                "sku": (m.get("sku") or ""),
                "source_key": None,
            }
            for woo_id, m in (config.get("mappings") or {}).items()
            if isinstance(m, dict) and m.get("ecommerce_id") is not None and m.get("enabled") is not False
        }
    active_by_ec = {int(m["ecommerce_id"]): m for m in active}

    blockers = []
    if set(legacy_by_ec) != set(range(62, 86)) or len(active_by_ec) != len(active):
        blockers.append("incomplete or duplicate legacy identities")
    static = config.get("mappings", {})
    if static:
        approved = {k: v for k, v in static.items() if v.get("enabled") is not False}
        if (set(approved) != {v["woo_id"] for v in legacy_by_ec.values()}
                or {v.get("erp_item_code") for v in approved.values()} != set(config.get("approved_item_codes", []))):
            blockers.append("legacy admission identities differ")
    # 1. Any paused or disable_pending mapping cannot be silently rolled back without reconciliation.
    if paused:
        blockers.append(
            f"paused mapping(s) {sorted(int(m['ecommerce_id']) for m in paused)} would silently resume sync"
        )
    if disable_pending:
        blockers.append(
            f"disable_pending mapping(s) {sorted(int(m['ecommerce_id']) for m in disable_pending)} have unconfirmed Woo zero-stock/shutdown"
        )

    # 2. Any non-legacy mapping still active, paused, disable_pending, or with open orders would be orphaned.
    non_legacy_active = sorted(ec for ec in active_by_ec if ec not in legacy_by_ec)
    if non_legacy_active:
        blockers.append(
            f"non-legacy active mapping(s) {non_legacy_active} must be disabled, zeroed, and drained before rollback"
        )
    non_legacy_orders = sorted(
        int(m["ecommerce_id"]) for m in order_mappings
        if int(m["ecommerce_id"]) not in legacy_by_ec and (m.get("enabled") or int(m.get("open_order_count") or 0) > 0)
    )
    if non_legacy_orders:
        blockers.append(
            f"non-legacy mapping(s) {non_legacy_orders} still have open orders or active admission"
        )

    # 3. Any legacy 62..85 mapping disabled or drifted in MP 074 would be silently reactivated/corrupted!
    missing_or_disabled_legacy = sorted(ec for ec in legacy_by_ec if ec not in active_by_ec)
    if missing_or_disabled_legacy:
        blockers.append(
            f"legacy mapping(s) {missing_or_disabled_legacy} are disabled or inactive in MP 074 and would be reactivated"
        )
    drifted_legacy = []
    for ec, leg in sorted(legacy_by_ec.items()):
        act = active_by_ec.get(ec)
        if not act:
            continue
        source_drifted = leg["source_key"] is not None and (act.get("source_key") or "") != leg["source_key"]
        entry = static.get(leg["woo_id"])
        if entry and (entry.get("erp_item_code") != act.get("erp_item_code")
                      or entry.get("ecommerce_id") != ec or entry.get("sku") != act.get("sku")
                      or ("product_id" in entry and entry["product_id"] != act.get("product_id"))):
            drifted_legacy.append(ec)
            continue
        if str(act.get("woo_id")) != leg["woo_id"] or (act.get("sku") or "") != leg["sku"] or source_drifted:
            drifted_legacy.append(ec)
    if drifted_legacy:
        blockers.append(f"legacy mapping(s) {drifted_legacy} identity drifted from static published_inventory")

    if blockers:
        raise ValueError(
            "Unsafe rollback to legacy_24; reconcile or safely shut down affected listings first: "
            + "; ".join(blockers)
        )
    return {"checked": True, "safe": True, "state": "legacy_24_equivalent"}


def load_reviewed_cohort(mp, config, *, site="danks.store", provider="woocommerce"):
    """Load the active reviewed mapping cohort consistently for stock publication and order admission.

    Supports:
    - catalog_mode == 'dynamic_reviewed': reads versioned cohort from MP mp_catalog_worker('active_cohort').
      Fails closed if mp is None.
    - catalog_mode == 'legacy_24' (default when omitted): preserves exact 24-product cohort (62..85)
      and enforces rollback preconditions whenever MP 074 contains dynamic state.
    - Any other catalog_mode fails closed.
    """
    mode = config.get("catalog_mode", "legacy_24")
    if mode not in SUPPORTED_CATALOG_MODES:
        raise ValueError(f"Unsupported catalog_mode: {mode}")

    if mode == "legacy_24":
        mappings = config.get("published_inventory")
        if not isinstance(mappings, list) or len(mappings) != 24:
            raise ValueError("Reviewed 24-product inventory cohort required")
        if {m["ecommerce_id"] for m in mappings} != set(LEGACY_COHORT_IDS):
            raise ValueError("Inventory cohort differs from reviewed owner handoff")
        if len({m["woo_id"] for m in mappings}) != 24:
            raise ValueError("Duplicate Woo stock target")
        if mp is not None:
            validate_legacy_24_rollback(mp, config, site=site, provider=provider)
        return {
            "catalog_mode": "legacy_24",
            "cohort_revision": "legacy-24-62-85",
            "active_mappings": mappings,
            "paused_mappings": [],
            "disable_pending_mappings": [],
            "order_mappings": [],
        }

    if mp is None:
        raise ValueError("MushroomProcess connection required in dynamic_reviewed mode")

    with mp.connect() as db:
        raw = db.execute(
            "SELECT public.mp_catalog_worker(%s::jsonb)",
            (json.dumps({"action": "active_cohort", "provider": provider, "site_key": site}),),
        ).fetchone()[0]
    cohort = json.loads(raw) if isinstance(raw, str) else raw
    if not cohort.get("cohort_revision"):
        raise ValueError("Missing reviewed cohort revision")
    min_active = int(config.get("min_active_mappings", 0 if cohort.get("disable_pending_mappings") else 1))
    if min_active < 0:
        raise ValueError("Negative minimum cohort size")
    # A safety floor must never prevent an emergency zero. Suppress every
    # positive projection and new admission until the population is reviewed.
    shutdown_only = bool(cohort.get("disable_pending_mappings")) and len(cohort["active_mappings"]) < min_active
    if shutdown_only:
        min_active = 0
    active = validate_cohort_rows(cohort.get("active_mappings") or [], require_nonempty=min_active > 0, min_count=min_active)
    paused = validate_cohort_rows(cohort.get("paused_mappings") or [], require_nonempty=False, min_count=0)
    disable_pending = validate_cohort_rows(cohort.get("disable_pending_mappings") or [], require_nonempty=False, min_count=0)
    # Active, paused, and disable_pending sets must never share a Woo target
    active_ids = {m["woo_id"] for m in active}
    paused_ids = {m["woo_id"] for m in paused}
    disable_ids = {m["woo_id"] for m in disable_pending}
    overlap = (active_ids & disable_ids) | (active_ids & paused_ids) | (paused_ids & disable_ids)
    if overlap:
        raise ValueError(f"Woo target(s) in conflicting lifecycle states: {sorted(overlap)}")
    return {
        "catalog_mode": "dynamic_reviewed",
        "cohort_revision": cohort.get("cohort_revision") or "",
        "active_mappings": [] if shutdown_only else active,
        "paused_mappings": paused,
        "disable_pending_mappings": disable_pending,
        "order_mappings": [] if shutdown_only else cohort.get("order_mappings") or [],
    }


def bootstrap_existing_cohort(mp, config, *, actor, reason="Bootstrap existing 24-product reviewed cohort",
                              site="danks.store", provider="woocommerce"):
    """Idempotently bootstrap the existing reviewed cohort from private orders.json into MP 074."""
    published = config.get("published_inventory") or []
    if len(published) != 24 or {m["ecommerce_id"] for m in published} != set(LEGACY_COHORT_IDS):
        raise ValueError("Exact existing 24-product cohort required for bootstrap")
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

    In dynamic_reviewed mode, NEVER seeds stale static mappings or approved_item_codes from config:
    - Active (including sync_paused active) rows in order_mappings are admitted with enabled=True.
    - Disabled rows with pending remote shutdown or open orders are emitted with enabled=False
      so new orders fail closed ('item_disabled'), while existing commitments remain intact.
    - Fully drained disabled rows (omitted from order_mappings) stay absent and fail closed
      ('item_unmapped') with zero stale static survival.
    """
    mode = cohort.get("catalog_mode")
    if mode not in SUPPORTED_CATALOG_MODES:
        raise ValueError(f"Unsupported cohort catalog_mode: {mode}")
    if mode == "legacy_24":
        return dict(config.get("mappings") or {}), list(config.get("approved_item_codes") or [])
    mappings = {}
    approved_items = set()
    for row in cohort.get("order_mappings") or []:
        woo_key = str(row["woo_id"])
        enabled = row.get("enabled")
        if type(enabled) is not bool or woo_key in mappings or any(
            x["ecommerce_id"] == row["ecommerce_id"] for x in mappings.values()
        ):
            raise ValueError("Ambiguous reviewed order mapping")
        entry = {
            "sku": row["sku"],
            "erp_item_code": row["erp_item_code"],
            "ecommerce_id": row["ecommerce_id"],
            "enabled": enabled,
        }
        if row.get("product_id"):
            entry["product_id"] = row["product_id"]
        mappings[woo_key] = entry
        if enabled and row.get("erp_item_code"):
            approved_items.add(row["erp_item_code"])
    return mappings, sorted(approved_items)


CATALOG_VISIBILITIES = ("visible", "catalog", "search", "hidden")


def woo_meta_value_or_none(woo_product, key):
    for item in woo_product.get("meta_data") or []:
        if item.get("key") == key:
            return item.get("value")
    return None


def visibility_readback(ecommerce_id, product, variation=None, *, error=None):
    """Build an MP 094 visibility readback from WooCommerce REST documents.

    `product` is the simple product or the variation's parent; Woo stores
    catalog visibility on that parent. A variation is complete only when every
    parent variation attribute has a fixed value ("Any" attributes are omitted).
    """
    entry = {"ecommerce_id": int(ecommerce_id), "woo_product_id": str(product["id"])}
    if variation is not None:
        entry["woo_variation_id"] = str(variation["id"])
    if error:
        entry["error"] = str(error)[:500]
        return entry
    entry.update(catalog_visibility=product.get("catalog_visibility"))
    if variation is None:
        entry.update(product_type=product.get("type"), status=product.get("status"),
                     purchasable=product.get("purchasable") is True)
        return entry
    required = {a.get("name") for a in product.get("attributes") or [] if a.get("variation")}
    fixed = {a.get("name") for a in variation.get("attributes") or [] if a.get("option")}
    entry.update(product_type=variation.get("type") or "variation", status=variation.get("status"),
                 parent_status=product.get("status"), purchasable=variation.get("purchasable") is True,
                 attributes_complete=bool(required) and required <= fixed)
    return entry


def _visibility_worker(mp, payload):
    with mp.connect() as db:
        raw = db.execute("SELECT public.mp_catalog_visibility_worker(%s::jsonb)", (json.dumps(payload),)).fetchone()[0]
        db.commit()
    return json.loads(raw) if isinstance(raw, str) else raw


def execute_visibility_request(mp, woo, *, site="danks.store", actor="catalog-worker"):
    """Claim and apply one reviewed MP 094 catalog visibility request.

    Writes only `catalog_visibility` on the verified parent/simple product,
    never status, stock, price, tax or content. An exception after the write was
    sent leaves the request uncertain; it is resolved by readback, not resent.
    Returns the MP completion result, or None when nothing is pending.
    """
    req = _visibility_worker(mp, {"action": "claim", "provider": "woocommerce", "site_key": site, "actor": actor})
    if not req or req.get("status") != "claimed":
        return req or None
    base = {"request_id": req["request_id"], "claim_token": req["claim_token"], "actor": actor}
    if req["visibility"] not in CATALOG_VISIBILITIES:
        return _visibility_worker(mp, dict(base, action="fail", error="Unsupported visibility"))
    product_id, variation_id = req["target_product_id"], req.get("variation_id")

    def read():
        product = woo.get_product(product_id)
        variation = woo.get_variation(product_id, variation_id) if variation_id else None
        return product, variation

    try:
        product, variation = read()
    except Exception as exc:
        return _visibility_worker(mp, dict(base, action="fail", error=f"Woo readback failed ({type(exc).__name__})"))
    owner = variation if variation is not None else product
    identity_ok = (
        str(product.get("id")) == str(product_id)
        and (variation is None or (str(variation.get("id")) == str(variation_id)
                                    and str(variation.get("parent_id") or product_id) == str(product_id)))
        and (variation is not None or product.get("type") != "variable")
        and (not req.get("sku") or owner.get("sku") == req["sku"])
        and (not req.get("source_key") or woo_meta_value_or_none(product, "_rootedops_source_key") == req["source_key"])
    )
    if not identity_ok:
        return _visibility_worker(mp, dict(base, action="fail",
                                           error="Woo identity differs from the reviewed mapping; no change made"))
    if product.get("catalog_visibility") != req["visibility"]:
        try:
            woo.set_catalog_visibility(product_id, req["visibility"])
        except Exception as exc:
            _visibility_worker(mp, dict(base, action="uncertain",
                                        error=f"Woo visibility write uncertain ({type(exc).__name__}); read back before retrying"))
            raise
        try:
            product, variation = read()
        except Exception as exc:
            _visibility_worker(mp, dict(base, action="uncertain",
                                        error=f"Woo readback after write failed ({type(exc).__name__})"))
            raise
    return _visibility_worker(mp, dict(base, action="complete",
                                       readback=visibility_readback(req["ecommerce_id"], product, variation)))


def record_stock_visibility(mp, site, active, receipt, actor):
    """Report visibility observed by stock publication to MP 094 (read-only).

    Failure never invalidates the already-confirmed stock receipt; it is returned
    for the caller to log. Older Woo plugins that omit visibility are skipped.
    """
    by_woo = {int(m["woo_id"]): m for m in active}
    rows = []
    for item in receipt.get("products") or []:
        m = by_woo.get(int(item.get("woo_id", 0)))
        if m is None or "catalog_visibility" not in item:
            continue
        parent = int(m.get("parent_woo_id") or 0)
        entry = {"ecommerce_id": int(m["ecommerce_id"]),
                 "woo_product_id": str(parent or m["woo_id"]),
                 "catalog_visibility": item.get("catalog_visibility"),
                 "product_type": item.get("type"), "status": item.get("woo_status"),
                 "purchasable": item.get("purchasable") is True}
        if parent:
            entry.update(woo_variation_id=str(m["woo_id"]), parent_status=item.get("parent_status"),
                         attributes_complete=item.get("attributes_complete") is True)
        rows.append(entry)
    if not rows:
        return {"updated": 0}
    try:
        return _visibility_worker(mp, {"action": "record_readback", "provider": "woocommerce", "site_key": site,
                                       "actor": actor, "source": "stock_publication", "results": rows})
    except Exception as exc:  # reported, never fatal to stock publication
        return {"updated": 0, "error": f"{type(exc).__name__}: {exc}"[:300]}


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
    # MP 094 carries the declared storefront visibility; without it keep the
    # established hidden draft. Woo stores visibility on the parent product.
    visibility = p.get("catalog_visibility") or "hidden"
    if visibility not in CATALOG_VISIBILITIES:
        raise ValueError("Reviewed catalog_visibility must be visible, catalog, search or hidden")
    parent_woo_id = (str(p["parent_woo_id"]).strip() if p.get("parent_woo_id") else None)
    tax_hint = p.get("tax_class") or "pending_erp_review"

    try:
        price = Decimal(str(p["price"]))
        if not price.is_finite() or price <= 0 or price != price.quantize(Decimal("0.01")):
            raise ValueError
    except (KeyError, TypeError, InvalidOperation, ValueError):
        raise ValueError("Explicit positive reviewed price required")

    if not all((sku, title, erp_item_code, p.get("uom"), p.get("category"), p.get("currency"))):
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
        "tax_class": tax_hint,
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
                "catalog_visibility": visibility,
                "regular_price": format(price, ".2f"),
                "manage_stock": True,
                "stock_quantity": 0,
                "backorders": "no",
                "meta_data": [
                    {"key": "_rootedops_source_key", "value": source_key},
                ],
            }
            if tax_hint == "pending_erp_review":
                draft_body["tax_status"] = "none"
            else:
                draft_body["meta_data"].append({"key": "_rootedops_tax_class_review", "value": tax_hint})
            if p.get("weight_oz"):
                draft_body["weight"] = str(p["weight_oz"])
            if p.get("dimensions"):
                draft_body["dimensions"] = p["dimensions"]
            if product_type == "variation":
                if not parent_woo_id:
                    raise ValueError("parent_woo_id required for variation draft")
                # A variation has no catalog visibility of its own.
                draft_body.pop("catalog_visibility")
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
        "woo_catalog_visibility": woo_doc.get("catalog_visibility") if product_type != "variation" else None,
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


from contextlib import contextmanager


@contextmanager
def publication_guard(mp):
    # Separate from the inventory lock. Admissions can run during Woo I/O.
    with mp.connect() as guard:
        guard.execute("SELECT pg_advisory_xact_lock(520075)")
        yield


def confirm_stock(mp, site, snapshot, active, pending, receipt, actor):
    result = receipt.get("publication", receipt)
    expected = {int(m["woo_id"]): m for m in active + pending}
    limits = {int(m["woo_id"]): m["available"] for m in snapshot["products"]}
    limits.update({int(m["woo_id"]): 0 for m in pending})
    if (result.get("status") != "published" or result.get("revision") != snapshot["revision"]
            or len(expected) != len(active) + len(pending) or set(expected) != set(limits)):
        raise ValueError("Stock revision or cohort differs")
    rows = []
    for item in receipt["products"]:
        key = item["woo_id"]
        m = expected.pop(key, None)
        qty = item.get("quantity")
        if (not m or item.get("ecommerce_id", m["ecommerce_id"]) != m["ecommerce_id"]
                or item.get("sku") != m["sku"] or type(qty) is not int
                or not 0 <= qty <= limits[key] or not item.get("woo_status")):
            raise ValueError("Unverified Woo stock readback")
        rows.append(dict(ecommerce_id=m["ecommerce_id"], mapping_revision=m["revision"],
                         woo_stock=qty, woo_status=item["woo_status"], woo_title=item.get("woo_title"),
                         woo_editorial_hash=item.get("woo_editorial_hash")))
    if expected:
        raise ValueError("Incomplete Woo stock readback")
    if rows:
        with mp.connect() as db:
            db.execute("SELECT public.mp_catalog_worker(%s::jsonb)", (json.dumps(dict(
                action="record_sync_readback", provider="woocommerce", site_key=site, actor=actor,
                revision=str(snapshot["revision"]), results=rows)),))
