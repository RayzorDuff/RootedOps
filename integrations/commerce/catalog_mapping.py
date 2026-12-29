"""Reviewed dynamic catalog cohort, verified product creation and linking, and editorial drift checks.

Preserves system ownership:
- MushroomProcess owns physical inventory, mappings, reservations, and fulfillment.
- ERPNext owns Item, Item Price, Commercial Product Content (canonical title/descriptions/SEO/gallery),
  and Commerce Channel Mapping.
- WooCommerce projects ERPNext content and MP availability while owning storefront layout & media.
"""
from decimal import Decimal, InvalidOperation
import hashlib
import html
import json

from editorial_html import compare_html, presentation_differs
from editorial_projection import SEO, PROTECTED

LEGACY_COHORT_IDS = frozenset(range(62, 86))


RICH_TEXT_FIELDS = ("short_description", "full_description")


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


def editorial_field_hashes(product, variation=None):
    """One hash per field, exactly as the stock publisher computes them in WordPress (MP 117).

    ``product`` is the simple product or family parent read with ``context=edit``; a variation's
    description is formatted by WooCommerce in every context. PHP ``trim`` removes only these characters.
    """
    texts = {"title": product.get("name"), "short_description": product.get("short_description"),
             "full_description": product.get("description"),
             "seo_title": woo_meta_value(product, "_rootedops_seo_title"),
             "seo_description": woo_meta_value(product, "_rootedops_seo_description")}
    if variation is not None:
        texts["variation_description"] = variation.get("description")
    return {name: hashlib.sha256((text or "").strip(" \t\n\r\0\x0b").encode()).hexdigest()
            for name, text in texts.items()}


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
    Descriptions are compared by content: ``normalized_fields`` lists those WordPress stored with
    different markup but the same words, structure, links and images (see ``editorial_html``).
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
    diffs, normalized, explained = [], [], {}
    for k in sorted(erp_fields):
        if erp_fields[k] == woo_fields[k]:
            continue
        if k in RICH_TEXT_FIELDS:
            how, why = compare_html(erp_fields[k], woo_fields[k])
            if how == "serialization":
                normalized.append(k)
                continue
            explained[k] = why
        diffs.append(k)
    if not diffs:
        status = "in_sync"
        detail = ""
    elif (woo_product.get("status") or "").lower() == "draft" and not woo_fields["full_description"] and not woo_fields["short_description"]:
        status = "pending_projection"
        detail = "WooCommerce draft awaiting reviewed editorial projection: " + ", ".join(diffs)
    else:
        status = "drift_detected"
        detail = "Channel differs from canonical ERPNext content on: " + ", ".join(
            f"{k} ({explained[k]})" if explained.get(k) else k for k in diffs)
    return {
        "erp_editorial_hash": e_hash,
        "woo_editorial_hash": w_hash,
        "editorial_drift_status": status,
        "editorial_drift_detail": detail,
        "changed_fields": diffs,
        "normalized_fields": normalized,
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


def stock_interface(mp):
    """True when this connection may use only MushroomProcess's narrow stock publisher function (MP 104)."""
    return getattr(mp, "stock_interface", False) is True


def stock_call(mp, action, site, **fields):
    with mp.connect() as db:
        raw = db.execute("SELECT public.mp_stock_publisher(%s::jsonb)",
                         (json.dumps(dict(fields, action=action, provider="woocommerce", site_key=site)),)).fetchone()[0]
        db.commit()
    return json.loads(raw) if isinstance(raw, str) else raw


def read_cohort(mp, provider, site):
    if stock_interface(mp):
        return stock_call(mp, "active_cohort", site)
    with mp.connect() as db:
        raw = db.execute(
            "SELECT public.mp_catalog_worker(%s::jsonb)",
            (json.dumps({"action": "active_cohort", "provider": provider, "site_key": site}),),
        ).fetchone()[0]
    return json.loads(raw) if isinstance(raw, str) else raw


def validate_legacy_24_rollback(mp, config, *, site="danks.store", provider="woocommerce"):
    """Enforce rollback preconditions before operating in legacy_24 when MP 074 has dynamic state.

    Prevents a rollback to legacy_24 from silently reactivating disabled/paused legacy products,
    exposing stale quantities, or orphaning active/open-order dynamic mappings outside IDs 62..85.
    Pre-074 or unbootstrapped databases (where mp_catalog_mappings is empty) pass cleanly.
    """
    if mp is None or not callable(getattr(mp, "connect", None)):
        return {"checked": False, "reason": "no_mp_connection"}
    try:
        cohort = read_cohort(mp, provider, site) or {}
    except Exception as exc:
        # Allow pre-074 installations where mp_catalog_worker does not yet exist to keep running legacy_24.
        msg = str(exc).lower()
        if msg.splitlines()[0] == "function public.mp_catalog_worker(jsonb) does not exist":
            return {"checked": False, "reason": "pre_074_schema"}
        raise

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

    cohort = read_cohort(mp, provider, site)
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


FAMILY_SOURCE_PREFIX = "mp-family:"
SOURCE_META = "_rootedops_source_key"


def sellable_source_key(product, variation=None):
    """The source key of the thing sold: a variation's own, else (linked before families) its parent's."""
    own = woo_meta_value_or_none(variation, SOURCE_META) if variation is not None else None
    return own or woo_meta_value_or_none(product, SOURCE_META)


def family_parent(product):
    return str(woo_meta_value_or_none(product, SOURCE_META) or "").startswith(FAMILY_SOURCE_PREFIX)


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
    return apply_visibility_request(mp, woo, req, actor=actor)


def apply_visibility_request(mp, woo, req, *, actor="catalog-worker", read_failure="fail"):
    """Apply one claimed visibility request (a pending claim or a reconcile-only claim).

    The product is read first; the field is written only when Woo differs, and
    the request completes only on a readback for the verified identity. The
    write sets an absolute value, so a reconcile claim may repeat it after a
    readback shows the change did not apply. ``read_failure="uncertain"`` leaves
    a failed first read uncertain (retried by bounded reconciliation) instead of
    failing the request.
    """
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
        if read_failure == "uncertain" and not _definite_rejection(exc):
            return _visibility_worker(mp, dict(base, action="uncertain",
                                               error=f"Woo readback failed ({_describe(exc)}); retried automatically"))
        return _visibility_worker(mp, dict(base, action="fail", error=f"Woo readback failed ({type(exc).__name__})"))
    owner = variation if variation is not None else product
    identity_ok = (
        str(product.get("id")) == str(product_id)
        and (variation is None or (str(variation.get("id")) == str(variation_id)
                                    and str(variation.get("parent_id") or product_id) == str(product_id)))
        and (variation is not None or product.get("type") != "variable")
        and (not req.get("sku") or owner.get("sku") == req["sku"])
        and (not req.get("source_key") or sellable_source_key(product, variation) == req["source_key"])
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


def process_visibility_requests(mp, woo, *, site, provider="woocommerce", limit=5, stale_minutes=15,
                                actor="catalog-request-worker"):
    """Recover interrupted visibility claims, then apply pending and reconcile uncertain ones (MP 099).

    Each request was saved and confirmed by an operator. Reconciliation is
    bounded by MushroomProcess (five attempts); after that the operator reviews
    and cancels the request from the page.
    """
    base = {"provider": provider, "site_key": site, "actor": actor}
    recovered = _catalog_worker(mp, dict(base, action="recover_visibility",
                                         stale_minutes=stale_minutes)).get("recovered", 0)
    processed = []
    for mode in ("pending", "reconcile"):
        while len(processed) < limit:
            req = _catalog_worker(mp, dict(base, action="claim_visibility", mode=mode))
            if not req:
                break
            row = {"request_id": str(req["request_id"]), "ecommerce_id": req.get("ecommerce_id"),
                   "request_kind": "apply_visibility", "mode": mode}
            if req.get("status") != "claimed":  # refused at claim (identity changed)
                processed.append(dict(row, status=req.get("status")))
                continue
            try:
                outcome = apply_visibility_request(mp, woo, req, actor=actor, read_failure="uncertain")
            except Exception as exc:
                outcome = {"status": "uncertain", "error": f"Woo outcome uncertain ({_describe(exc)})"}
            row["status"] = (outcome or {}).get("status")
            if (outcome or {}).get("error"):
                row["error"] = outcome["error"]
            processed.append(row)
    return {"recovered": recovered, "processed": processed}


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
        if stock_interface(mp):
            return stock_call(mp, "record_visibility", site, results=rows)
        return _visibility_worker(mp, {"action": "record_readback", "provider": "woocommerce", "site_key": site,
                                       "actor": actor, "source": "stock_publication", "results": rows})
    except Exception as exc:  # reported, never fatal to stock publication
        return {"updated": 0, "error": f"{type(exc).__name__}: {exc}"[:300]}


ERP_CREATE = "/api/method/rootedops_commerce.catalog_mapping.create_or_link_product"
ERP_SYNC_MAPPING = "/api/method/rootedops_commerce.catalog_mapping.sync_channel_mapping"
ERP_FAMILY_CONTENT = "/api/method/rootedops_commerce.catalog_mapping.create_family_content"
REQUEST_KINDS = ("create_new_product", "link_existing")


class CatalogRequestRejected(Exception):
    """A definite refusal: nothing was written remotely by this step."""


def _definite_rejection(exc):
    """True when a remote refusal is definite (HTTP 4xx except timeout/throttle)."""
    if isinstance(exc, (CatalogRequestRejected, ValueError)):
        return True
    code = getattr(exc, "code", None)
    return isinstance(code, int) and 400 <= code < 500 and code not in (408, 425, 429)


def _describe(exc):
    if isinstance(exc, CatalogRequestRejected):
        return str(exc)[:300]
    code = getattr(exc, "code", None)
    detail = f"HTTP {code}" if isinstance(code, int) else type(exc).__name__
    text = str(exc).strip()
    return (f"{detail}: {text}" if text and text != detail else detail)[:300]


def _catalog_worker(mp, payload):
    with mp.connect() as db:
        raw = db.execute("SELECT public.mp_catalog_worker(%s::jsonb)", (json.dumps(payload),)).fetchone()[0]
        db.commit()
    return json.loads(raw) if isinstance(raw, str) else raw


def _settle(mp, req, action, actor, **fields):
    body = dict(action=action, request_id=str(req["request_id"]), actor=actor, **fields)
    if req.get("claim_token"):
        body["claim_token"] = str(req["claim_token"])
    return _catalog_worker(mp, body)


def _fail(mp, req, actor, message):
    _settle(mp, req, "fail_request", actor, error=message[:500])
    return {"request_id": str(req["request_id"]), "status": "failed", "error": message[:500]}


def _uncertain(mp, req, actor, message):
    _settle(mp, req, "mark_uncertain", actor, error=message[:500])
    return {"request_id": str(req["request_id"]), "status": "uncertain", "error": message[:500]}


def _erp_call(erp, path, payload):
    return erp.request(erp.base + path, erp.authorization, "POST", {"payload": json.dumps(payload)})["message"]


def _record_creation_visibility(mp, req, product, variation, actor):
    """Report the WooCommerce visibility observed after creation or link (MP 094).

    Informational: a failure is returned for the summary and never changes
    the request outcome; the stock publisher reports visibility again later.
    """
    try:
        entry = visibility_readback(req["ecommerce_id"], product, variation)
        _visibility_worker(mp, {"action": "record_readback", "provider": req.get("provider") or "woocommerce",
                                "site_key": req.get("site_key") or "danks.store", "actor": actor,
                                "source": "product_creation", "results": [entry]})
        return None
    except Exception as exc:  # reported, never fatal
        return f"Visibility readback not recorded ({_describe(exc)})"


def _owned_by(doc, source_key):
    return woo_meta_value_or_none(doc, "_rootedops_source_key") == source_key


def _family_complete(family):
    if not isinstance(family, dict):
        return False
    attributes, values = family.get("attributes"), family.get("values")
    return bool(family.get("title") and str(family.get("parent_source_key", "")).startswith(FAMILY_SOURCE_PREFIX)
                and family.get("parent_sku") and isinstance(attributes, list) and attributes
                and isinstance(values, dict)
                and all(a.get("key") and a.get("label") and values.get(a["key"]) for a in attributes))


def _find_family_parent(woo, family):
    doc = woo.find_by_source_or_sku(source_key=family["parent_source_key"], sku=family["parent_sku"])
    if doc is None:
        return None
    if doc.get("type") != "variable" or not _owned_by(doc, family["parent_source_key"]):
        raise CatalogRequestRejected(f"WooCommerce SKU {family['parent_sku']} belongs to another product; it is not "
                                     "the parent of this product family")
    return woo.get_product(str(doc["id"]))


def _merged_attributes(existing, family):
    """Parent attributes with this variation's options added. Nothing already offered is removed."""
    merged = [dict(a) for a in existing or []]
    changed = False
    for attribute in family["attributes"]:
        option = family["values"][attribute["key"]]
        row = next((a for a in merged if a.get("name") == attribute["label"]), None)
        if row is None:
            merged.append({"name": attribute["label"], "visible": True, "variation": True, "options": [option]})
            changed = True
            continue
        options = list(row.get("options") or [])
        if option not in options or not row.get("variation"):
            row.update(options=options if option in options else options + [option], variation=True)
            changed = True
    return merged, changed


def _ensure_family_parent(erp, woo, family, payload):
    """Find or create the draft variable parent of a family and offer this variation's options on it."""
    content = _erp_call(erp, ERP_FAMILY_CONTENT, {
        "item_code": family["parent_sku"], "public_title": family["title"], "item_group": payload["category"],
        "stock_uom": payload["uom"], "source_key": family["parent_source_key"],
        "short_description": family.get("short_description") or "",
        "full_description": family.get("full_description") or "",
    })
    parent = _find_family_parent(woo, family)
    if parent is None:
        body = {
            "type": "variable", "name": content["public_title"], "sku": family["parent_sku"], "status": "draft",
            "catalog_visibility": family.get("catalog_visibility") or "hidden",
            "short_description": content.get("short_description") or "",
            "description": content.get("full_description") or "",
            "attributes": _merged_attributes([], family)[0], "tax_status": "none",
            "meta_data": [{"key": SOURCE_META, "value": family["parent_source_key"]}],
        }
        if payload.get("woo_categories"):
            body["categories"] = [{"id": int(c["id"])} for c in payload["woo_categories"]]
        parent = woo.create_variable_draft(body)
        return woo.get_product(str(parent["id"]))
    attributes, changed = _merged_attributes(parent.get("attributes"), family)
    if changed:
        woo.set_parent_attributes(str(parent["id"]), attributes)
        parent = woo.get_product(str(parent["id"]))
    return parent


def variation_drift(content, parent_content, product, variation):
    """Editorial comparison of a family variation: the parent against its own content, the variation
    description against the child Item's content. Child content is never compared with the parent."""
    drift = detect_editorial_drift(parent_content, product)
    child = (content.get("full_description") or "").strip()
    stored = (variation.get("description") or "").strip()
    how, why = ("same", "") if child == stored else compare_html(child, stored)
    changed = [f"parent {name}" for name in drift["changed_fields"]]
    if how == "content":
        changed.append("variation description")
    status = "in_sync"
    if changed:
        unpublished = variation.get("status") != "publish" and not stored
        status = "pending_projection" if unpublished else "drift_detected"
    detail = "" if not changed else "Channel differs from canonical ERPNext content on: " + ", ".join(
        changed) + (f" ({why})" if why else "")
    return {
        "erp_editorial_hash": editorial_hash(content.get("public_title"), content.get("short_description"),
                                             content.get("full_description"), content.get("seo_title"),
                                             content.get("seo_description")),
        "woo_editorial_hash": editorial_hash(full_description=stored),
        "editorial_drift_status": status, "editorial_drift_detail": detail, "changed_fields": changed,
        "normalized_fields": drift["normalized_fields"] + (["variation description"] if how == "serialization" else []),
    }


def execute_new_product_request(mp, erp, woo, req, *, actor="catalog-worker", price_list="Standard Selling"):
    """Execute one claimed MP create_new_product request (MP 096).

    ERPNext stays canonical: its Item, draft Commercial Product Content and
    Item Price are established first with the request's idempotency key. The
    WooCommerce product is then found by SKU and verified by its
    `_rootedops_source_key` meta, or created once as a non-sellable draft.

    Outcomes (returned, never raised for remote errors):
    - completed: identities read back and recorded as verified.
    - failed: a definite refusal before any WooCommerce create was sent, or a
      reconcile that found no product. Retrying is safe because every attempt
      searches before it creates and WooCommerce enforces unique SKUs.
    - uncertain: the create request was sent and its outcome is unknown, or a
      later step failed. The request is then only reconciled, never re-created.
    """
    p = dict(req.get("payload") or {})
    reconcile = bool(req.get("reconcile_only"))
    sku = str(p.get("sku") or "").strip()
    title = str(p.get("public_title") or "").strip()
    erp_item_code = str(p.get("erp_item_code") or "").strip()
    source_key = str(p.get("source_key") or "").strip()
    product_type = p.get("product_type") or "simple"
    visibility = p.get("catalog_visibility") or "hidden"
    tax_hint = p.get("tax_class") or "pending_erp_review"
    site = req.get("site_key") or "danks.store"
    provider = req.get("provider") or "woocommerce"

    try:
        price = Decimal(str(p.get("price")))
        if not price.is_finite() or price <= 0 or price != price.quantize(Decimal("0.01")):
            raise ValueError
    except (TypeError, InvalidOperation, ValueError):
        return _fail(mp, req, actor, "Explicit positive reviewed price required")
    if not all((sku, title, erp_item_code, source_key, p.get("uom"), p.get("category"), p.get("currency"))):
        return _fail(mp, req, actor, "Incomplete reviewed product creation payload (title, SKU, ERP Item, source key, "
                                     "UOM, category and currency are required)")
    if visibility not in CATALOG_VISIBILITIES:
        return _fail(mp, req, actor, "Reviewed catalog_visibility must be visible, catalog, search or hidden")
    family = p.get("family") if product_type == "variation" else None
    if product_type != "simple" and not (product_type == "variation" and _family_complete(family)):
        return _fail(mp, req, actor, "The request worker creates simple products and variations of an approved "
                                     "product family only. For any other variation, create it in WooCommerce "
                                     "and use link verification")

    parent_id = None

    def find():
        doc = woo.find_by_source_or_sku(source_key=source_key, sku=sku, parent_woo_id=parent_id)
        if doc is not None and not _owned_by(doc, source_key):
            raise CatalogRequestRejected(f"WooCommerce SKU {sku} already belongs to product {doc.get('id')} with a "
                                         "different source key; use link verification or choose another SKU")
        return doc

    erp_payload = {
        "idempotency_key": req["idempotency_key"], "item_code": erp_item_code, "public_title": title,
        "item_group": p["category"], "stock_uom": p["uom"], "price": format(price, ".2f"),
        "currency": p["currency"], "price_list": price_list, "tax_class": tax_hint, "source_key": source_key,
        "provider": provider, "site_key": site, "sku": sku, "ecommerce_id": req.get("ecommerce_id"),
    }
    for field in ("short_description", "full_description", "seo_title", "seo_description"):
        if p.get(field):
            erp_payload[field] = p[field]

    # 1. Reconcile first when the earlier outcome is unknown: never create.
    woo_doc = None
    if reconcile and family:
        try:
            parent = _find_family_parent(woo, family)
        except CatalogRequestRejected as exc:
            return _fail(mp, req, actor, _describe(exc))
        except Exception as exc:
            return _uncertain(mp, req, actor, f"WooCommerce lookup failed ({_describe(exc)}); reconcile again")
        if parent is None:
            return _fail(mp, req, actor, f"Reconciliation found no WooCommerce parent {family['parent_sku']}; no "
                                         "variation was created. Review, then Retry Request")
        parent_id = str(parent["id"])
    if reconcile:
        try:
            woo_doc = find()
        except Exception as exc:
            if _definite_rejection(exc):
                return _fail(mp, req, actor, _describe(exc))
            return _uncertain(mp, req, actor, f"WooCommerce lookup failed ({_describe(exc)}); reconcile again")
        if woo_doc is None:
            return _fail(mp, req, actor, f"Reconciliation found no WooCommerce product with SKU {sku} and source key "
                                         f"{source_key}; nothing was created. Review, then Retry Request")

    # 2. Canonical ERPNext records (idempotent by request key and item code).
    try:
        erp_res = _erp_call(erp, ERP_CREATE, erp_payload)
    except Exception as exc:
        if woo_doc is not None:
            return _uncertain(mp, req, actor, f"WooCommerce product {woo_doc.get('id')} exists but ERPNext failed "
                                              f"({_describe(exc)}); reconcile again")
        return _fail(mp, req, actor, f"ERPNext refused or failed before WooCommerce creation ({_describe(exc)}); "
                                     "no WooCommerce product was created. Correct the cause, then Retry Request")

    # 3. WooCommerce: adopt the product already carrying this source key, else create one draft.
    created = False
    if woo_doc is None:
        try:
            woo_doc = find()
        except CatalogRequestRejected as exc:
            return _fail(mp, req, actor, _describe(exc))
        except Exception as exc:
            return _fail(mp, req, actor, f"WooCommerce lookup failed before creation ({_describe(exc)}); "
                                         "nothing was created. Retry Request is safe")
    parent = None
    if family:
        # The parent is presentation only. Creating or extending it sells nothing: it has no price or stock.
        try:
            parent = _ensure_family_parent(erp, woo, family, p)
            parent_id = str(parent["id"])
            if woo_doc is None:
                woo_doc = find()
        except CatalogRequestRejected as exc:
            return _fail(mp, req, actor, _describe(exc))
        except Exception as exc:
            return _fail(mp, req, actor, f"Product family parent not ready ({_describe(exc)}); no variation was "
                                         "created. Retry Request is safe")
    if woo_doc is None and family:
        body = {
            "sku": sku, "status": "private", "regular_price": format(price, ".2f"), "manage_stock": True,
            "stock_quantity": 0, "backorders": "no",
            "attributes": [{"name": a["label"], "option": family["values"][a["key"]]} for a in family["attributes"]],
            "meta_data": [{"key": SOURCE_META, "value": source_key}],
        }
        if tax_hint != "pending_erp_review":
            body["meta_data"].append({"key": "_rootedops_tax_class_review", "value": tax_hint})
        if p.get("weight_oz"):
            body["weight"] = str(p["weight_oz"])
        if p.get("dimensions"):
            body["dimensions"] = p["dimensions"]
        try:
            woo_doc = woo.create_variation_draft(parent_id, body)
            created = True
        except Exception as exc:
            if _definite_rejection(exc) and not isinstance(exc, ValueError):
                return _fail(mp, req, actor, f"WooCommerce rejected the variation ({_describe(exc)}); it was not created")
            return _uncertain(mp, req, actor, f"WooCommerce variation creation outcome unknown ({_describe(exc)}); "
                                              "the worker will reconcile by SKU and source key")
    if woo_doc is None:
        body = {
            "type": "simple", "name": title, "sku": sku, "status": "draft", "catalog_visibility": visibility,
            "regular_price": format(price, ".2f"), "manage_stock": True, "stock_quantity": 0, "backorders": "no",
            "meta_data": [{"key": "_rootedops_source_key", "value": source_key}],
        }
        if tax_hint == "pending_erp_review":
            body["tax_status"] = "none"
        else:
            body["meta_data"].append({"key": "_rootedops_tax_class_review", "value": tax_hint})
        if p.get("weight_oz"):
            body["weight"] = str(p["weight_oz"])
        if p.get("woo_categories"):  # chosen from WooCommerce's own list (MP 106); a new product only
            body["categories"] = [{"id": int(c["id"])} for c in p["woo_categories"]]
        if p.get("dimensions"):
            body["dimensions"] = p["dimensions"]
        try:
            woo_doc = woo.create_simple_draft(body)
            created = True
        except Exception as exc:
            if _definite_rejection(exc) and not isinstance(exc, ValueError):
                return _fail(mp, req, actor, f"WooCommerce rejected the draft ({_describe(exc)}); nothing was created")
            return _uncertain(mp, req, actor, f"WooCommerce draft creation outcome unknown ({_describe(exc)}); "
                                              "the worker will reconcile by SKU and source key")

    # 4. Read back, verify, link ERPNext channel mapping (sync disabled) and complete.
    try:
        variation_id = str(woo_doc["id"]) if family else ""
        product_id = parent_id if family else str(woo_doc["id"])
        doc = woo.get_product(product_id)
        variation = woo.get_variation(product_id, variation_id) if family else None
        owner = variation if family else doc
        if (str(doc.get("id")) != product_id or owner.get("sku") != sku or not _owned_by(owner, source_key)
                or (family and str(variation.get("id")) != variation_id)):
            raise ValueError("WooCommerce readback does not match the requested SKU and source key")
        if created and owner.get("status") != ("private" if family else "draft"):
            raise ValueError("A newly created WooCommerce product or variation must remain unpublished")
        ccm = _erp_call(erp, ERP_SYNC_MAPPING, {
            "item_code": erp_res["erp_item_code"], "provider": provider, "site_key": site,
            "external_product_id": product_id, "external_variation_id": variation_id, "external_sku": sku,
            "ecommerce_id": req.get("ecommerce_id"), "sync_enabled": False, "sync_status": "Pending",
        })
        blank = {"public_title": erp_res["erp_public_title"], "short_description": "",
                 "full_description": "", "seo_title": "", "seo_description": ""}
        drift = (variation_drift(blank, erp.get_content(family["parent_sku"]), doc, variation) if family
                 else detect_editorial_drift(blank, doc))
        completion = {
            "verified": True,
            "erp_item_code": erp_res["erp_item_code"], "erp_content_name": erp_res["erp_content_name"],
            "erp_channel_mapping_name": ccm["name"], "erp_public_title": erp_res["erp_public_title"],
            "erp_publication_status": erp_res["erp_publication_status"],
            "erp_editorial_hash": erp_res.get("erp_editorial_hash"),
            "sku": sku, "external_product_id": product_id, "external_variation_id": variation_id or None,
            "woo_title": doc.get("name") or title, "woo_status": owner.get("status"),
            "woo_catalog_visibility": doc.get("catalog_visibility"),
            "woo_editorial_hash": drift["woo_editorial_hash"],
            "editorial_drift_status": drift["editorial_drift_status"],
            "source_key": source_key, "created": created, "reconciled": reconcile,
        }
        if erp_res["erp_item_code"] != erp_item_code:
            raise ValueError("ERPNext returned a different Item code")
    except Exception as exc:
        return _uncertain(mp, req, actor, f"WooCommerce product {woo_doc.get('id')} exists but verification or "
                                          f"ERPNext linking failed ({_describe(exc)}); reconcile again")
    _settle(mp, req, "complete_request", actor, result=completion,
            reason="Created or reconciled ERPNext canonical records and a WooCommerce draft")
    outcome = {"request_id": str(req["request_id"]), "status": "completed", "result": completion}
    warning = _record_creation_visibility(mp, req, doc, variation, actor)
    if warning:
        outcome["warning"] = warning
    return outcome


def execute_link_request(mp, erp, woo, req, *, actor="catalog-worker"):
    """Verify one claimed MP link_existing request against WooCommerce and ERPNext (MP 096).

    Reads the WooCommerce product (and variation) and the ERPNext Item; the
    entered SKU, IDs and Item code must match exactly. The source key lives on
    the parent or simple product, where stock publication checks it. It is
    written only when the operator confirmed that write and the product has
    none. ERPNext's channel mapping is created disabled when missing; an
    existing mapping's sync state is never changed. Nothing is created.
    """
    p = dict(req.get("payload") or {})
    sku = str(p.get("sku") or "").strip()
    product_id = str(p.get("external_product_id") or "").strip()
    variation_id = str(p.get("external_variation_id") or "").strip()
    erp_item_code = str(p.get("erp_item_code") or "").strip()
    expected_key = str(p.get("source_key") or "").strip()
    proposed_key = str(p.get("proposed_source_key") or "").strip()
    site = req.get("site_key") or "danks.store"
    provider = req.get("provider") or "woocommerce"
    if not (sku and product_id.isdigit() and erp_item_code and (not variation_id or variation_id.isdigit())):
        return _fail(mp, req, actor, "Link verification needs the SKU, numeric WooCommerce IDs and ERPNext Item code")

    def read():
        product = woo.get_product(product_id)
        variation = woo.get_variation(product_id, variation_id) if variation_id else None
        return product, variation

    try:
        product, variation = read()
        item = erp.get_item(erp_item_code)
    except Exception as exc:
        if _definite_rejection(exc):
            return _fail(mp, req, actor, f"Existing product not found or not readable ({_describe(exc)})")
        return _uncertain(mp, req, actor, f"Read failed ({_describe(exc)}); the worker will verify again")

    owner = variation if variation is not None else product
    problems = []
    if str(product.get("id")) != product_id:
        problems.append("WooCommerce product ID differs")
    if variation is not None and (str(variation.get("id")) != variation_id
                                  or str(variation.get("parent_id") or product_id) != product_id):
        problems.append("WooCommerce variation does not belong to the product")
    if variation is None and product.get("type") == "variable":
        problems.append("The WooCommerce product is variable; enter the variation ID")
    if str(owner.get("sku") or "").upper() != sku.upper():
        problems.append(f"WooCommerce SKU is {owner.get('sku')!r}, not {sku!r}")
    if not item or str(item.get("item_code") or item.get("name")) != erp_item_code:
        problems.append(f"ERPNext Item {erp_item_code} was not found")
    elif int(item.get("disabled") or 0):
        problems.append(f"ERPNext Item {erp_item_code} is disabled")
    # A variation is identified by its own key. A parent key from before families still identifies a
    # linked variation, unless a new key is being written for this one.
    parent_key = woo_meta_value_or_none(product, SOURCE_META)
    observed_key = woo_meta_value_or_none(variation, SOURCE_META) if variation is not None else parent_key
    if variation is not None and not observed_key and not family_parent(product):
        writable = bool(p.get("allow_source_key_write") and expected_key and expected_key != parent_key)
        observed_key = None if writable else parent_key
    if expected_key and observed_key and observed_key != expected_key:
        problems.append(f"WooCommerce source key is {observed_key!r}, not the mapping's {expected_key!r}")
    if problems:
        return _fail(mp, req, actor, "Link verification failed: " + "; ".join(problems) + ". Nothing was changed")

    source_key = observed_key or expected_key
    if not observed_key:
        if not (p.get("allow_source_key_write") and (expected_key or proposed_key)):
            return _fail(mp, req, actor, "The WooCommerce product has no RootedOps source key. Confirm the source-key "
                                         "write in Link Existing, then request verification again")
        source_key = expected_key or proposed_key
        try:
            if variation is None:
                woo.set_source_key(product_id, source_key)
            else:
                woo.set_source_key(product_id, source_key, variation_id=variation_id)
        except Exception as exc:
            if _definite_rejection(exc):
                return _fail(mp, req, actor, f"WooCommerce refused the source-key write ({_describe(exc)})")
            return _uncertain(mp, req, actor, f"Source-key write outcome unknown ({_describe(exc)}); verify again")
        try:
            product, variation = read()
        except Exception as exc:
            return _uncertain(mp, req, actor, f"Readback after the source-key write failed ({_describe(exc)})")
        if woo_meta_value_or_none(variation if variation is not None else product, SOURCE_META) != source_key:
            return _uncertain(mp, req, actor, "The source-key write did not read back; verify again")

    try:
        ccm = _erp_call(erp, ERP_SYNC_MAPPING, {
            "item_code": erp_item_code, "provider": provider, "site_key": site,
            "external_product_id": product_id, "external_variation_id": variation_id, "external_sku": owner.get("sku"),
            "ecommerce_id": req.get("ecommerce_id"),
        })
        content = erp.get_content(erp_item_code)
    except Exception as exc:
        if _definite_rejection(exc):
            return _fail(mp, req, actor, f"ERPNext refused the channel mapping ({_describe(exc)})")
        return _uncertain(mp, req, actor, f"ERPNext channel mapping outcome unknown ({_describe(exc)}); verify again")

    completion = {
        "verified": True, "sku": owner.get("sku"), "external_product_id": product_id,
        "external_variation_id": variation_id or None, "erp_item_code": erp_item_code,
        "erp_channel_mapping_name": ccm.get("name"), "source_key": source_key,
        "woo_title": owner.get("name") or product.get("name"), "woo_status": owner.get("status"),
        "woo_catalog_visibility": product.get("catalog_visibility"),
    }
    if content:
        completion.update(erp_content_name=content.get("name"), erp_public_title=content.get("public_title"),
                          erp_publication_status=content.get("publication_status"))
        drift = detect_editorial_drift({"public_title": content.get("public_title") or "",
                                        "short_description": content.get("short_description") or "",
                                        "full_description": content.get("full_description") or "",
                                        "seo_title": content.get("seo_title") or "",
                                        "seo_description": content.get("seo_description") or ""}, owner)
        if variation is not None and family_parent(product):
            try:
                drift = variation_drift(content, erp.get_content(product.get("sku")) or {}, product, variation)
            except Exception as exc:
                return _uncertain(mp, req, actor, f"Family parent content not readable ({_describe(exc)}); verify again")
        completion.update(woo_editorial_hash=drift["woo_editorial_hash"],
                          editorial_drift_status=drift["editorial_drift_status"])
    try:
        _settle(mp, req, "complete_request", actor, result=completion,
                reason="Verified existing ERPNext and WooCommerce identities")
    except Exception as exc:
        # MP refused the evidence (for example the source key belongs to another mapping).
        return _fail(mp, req, actor, f"MushroomProcess refused the verified identities ({_describe(exc)})")
    outcome = {"request_id": str(req["request_id"]), "status": "completed", "result": completion}
    warning = _record_creation_visibility(mp, req, product, variation, actor)
    if warning:
        outcome["warning"] = warning
    return outcome


PUBLICATION_KINDS = ("publish_product", "editorial_check")
SEO_KEYS = tuple(SEO)
# Fields a publication may write. Everything else WooCommerce owns (images,
# layout, categories) or another reviewed path owns (price, tax, stock).
PUBLICATION_WRITABLE = ("name", "description", "short_description", "status", "catalog_visibility")
PUBLICATION_UNCHANGED = tuple(f for f in PROTECTED if f not in ("status", "catalog_visibility"))


def _publication_settle(mp, req, action, actor, **fields):
    return _catalog_worker(mp, dict(action=action, request_id=str(req["request_id"]),
                                    claim_token=str(req["claim_token"]), actor=actor, **fields))


def _publication_fail(mp, req, actor, message, result=None):
    extra = {"result": result} if result else {}
    _publication_settle(mp, req, "fail_publication", actor, error=message[:500], **extra)
    return {"request_id": str(req["request_id"]), "status": "failed", "error": message[:500]}


def _publication_uncertain(mp, req, actor, message, result=None):
    extra = {"result": result} if result else {}
    _publication_settle(mp, req, "mark_publication_uncertain", actor, error=message[:500], **extra)
    return {"request_id": str(req["request_id"]), "status": "uncertain", "error": message[:500]}


def _money(value):
    try:
        amount = Decimal(str(value))
    except (TypeError, InvalidOperation):
        return None
    return amount.quantize(Decimal("0.01")) if amount.is_finite() and amount > 0 else None


def _editorial_target(content):
    return {
        "name": (content.get("public_title") or "").strip(),
        "description": content.get("full_description") or "",
        "short_description": content.get("short_description") or "",
        "_rootedops_seo_title": content.get("seo_title") or "",
        "_rootedops_seo_description": content.get("seo_description") or "",
    }


def publication_observation(req, content, product, variation, erp_price, parent_content=None):
    """Read-only comparison of ERPNext content and price with the Woo product.

    ``parent_content`` is the anchor content of a family parent; the variation then counts as published
    only when its parent is published too.
    """
    owner = variation if variation is not None else product
    woo_price = _money(owner.get("regular_price"))
    status = product.get("status") or ""
    if parent_content is not None:
        drift = variation_drift(content, parent_content, product, variation)
        status = (variation.get("status") or "") if status == "publish" else status
    else:
        drift = detect_editorial_drift(content, product)
    return {
        "external_product_id": str(product.get("id")), "sku": owner.get("sku") or "",
        "erp_publication_status": content.get("publication_status") or "Draft",
        "erp_public_title": content.get("public_title") or "",
        "erp_editorial_hash": drift["erp_editorial_hash"],
        "woo_title": product.get("name") or "", "woo_status": status,
        "woo_editorial_hash": drift["woo_editorial_hash"],
        # What was just compared; later stock readbacks are compared with it.
        "woo_fields": editorial_field_hashes(product, variation),
        "editorial_drift_status": drift["editorial_drift_status"],
        "editorial_drift_detail": drift["editorial_drift_detail"],
        "changed_fields": drift["changed_fields"],
        "normalized_fields": drift["normalized_fields"],
        "catalog_visibility": product.get("catalog_visibility"),
        "erp_price": format(erp_price, ".2f") if erp_price is not None else None,
        "woo_price": format(woo_price, ".2f") if woo_price is not None else None,
        "price_matches": erp_price is not None and erp_price == woo_price,
        "visibility_readback": {k: v for k, v in visibility_readback(req["ecommerce_id"], product, variation).items()
                                if k != "ecommerce_id"},
    }


def _content_approved(req, content):
    """Did the operator approve exactly this draft content (MP 105)?"""
    approved = req.get("approved_content") or {}
    if approved.get("editorial_hash"):
        return approved["editorial_hash"] == editorial_hash(
            content.get("public_title"), content.get("short_description"), content.get("full_description"),
            content.get("seo_title"), content.get("seo_description"))
    fields = approved.get("fields")
    # Entered on the page. ERPNext may store the same text with other markup.
    return (bool(fields) and (fields.get("title") or "").strip() == (content.get("public_title") or "").strip()
            and all((fields.get(k) or "").strip() == (content.get(k) or "").strip() for k in ("seo_title", "seo_description"))
            and all(compare_html(fields.get(k), content.get(k))[0] != "content" for k in RICH_TEXT_FIELDS))


def _family_content_unchanged(parent_content):
    """Is the draft anchor content still the family text the operator approved in MushroomProcess?"""
    try:
        approved = json.loads(parent_content.get("source_payload") or "{}").get("family_editorial_hash")
    except (ValueError, AttributeError):
        return False
    return bool(approved) and approved == editorial_hash(
        parent_content.get("public_title"), parent_content.get("short_description"),
        parent_content.get("full_description"), parent_content.get("seo_title"),
        parent_content.get("seo_description"))


# A variable parent's price and stock status are derived by WooCommerce from its variations.
PARENT_DERIVED = ("price", "stock_status")


def _publish_variation(mp, woo, req, actor, content, parent_content, product, variation, target, erp_price, intended):
    """Publish one family variation with its own content, and its parent with the family content.

    The variation is written first, so a parent never becomes public with nothing on sale.
    """
    product_id, variation_id = str(product["id"]), str(variation["id"])
    parent_target = _editorial_target(parent_content)

    def differs(stored, wanted):
        how = compare_html(wanted, stored or "")[0]
        return how == "content" or (how == "serialization" and not req.get("reconcile_only")
                                    and presentation_differs(wanted, stored or ""))

    child_body = {}
    if differs(variation.get("description"), target["description"]):
        child_body["description"] = target["description"]
    if variation.get("status") != "publish":
        child_body["status"] = "publish"
    body = {k: parent_target[k] for k in ("description", "short_description") if differs(product.get(k), parent_target[k])}
    if (product.get("name") or "") != parent_target["name"]:
        body["name"] = parent_target["name"]
    meta = [{"key": k, "value": parent_target[k]} for k in SEO_KEYS if (woo_meta_value(product, k) or "") != parent_target[k]]
    if meta:
        body["meta_data"] = meta
    if product.get("status") != "publish":
        body["status"] = "publish"
    if product.get("catalog_visibility") != intended:
        body["catalog_visibility"] = intended

    def unchanged(doc, parent):
        return {k: doc.get(k) for k in PUBLICATION_UNCHANGED
                if k != "description" and not (parent and k in PARENT_DERIVED)}

    before = (unchanged(variation, False), unchanged(product, True))
    try:
        if child_body:
            woo.update_variation_publication(product_id, variation_id, child_body)
        if body:
            woo.update_publication(product_id, body)
        variation = woo.get_variation(product_id, variation_id)
        product = woo.get_product(product_id)
    except Exception as exc:
        # One of the two writes may have applied; the request is reconciled by readback and repeated.
        return _publication_uncertain(mp, req, actor, f"WooCommerce variation publication outcome unknown "
                                                      f"({_describe(exc)}); the worker will read back and repeat")
    observed = publication_observation(req, content, product, variation, erp_price, parent_content)
    observed.update(woo_written=bool(body or child_body),
                    written_fields=sorted(f"variation {k}" for k in child_body) + sorted(set(body) - {"meta_data"}))
    after = (unchanged(variation, False), unchanged(product, True))
    if after != before:
        changed = sorted(k for b, a in zip(before, after) for k in b if b[k] != a[k])
        return _publication_fail(mp, req, actor, "WooCommerce changed fields this worker does not own during "
                                                 f"publication ({', '.join(changed)}); review the product in "
                                                 "WooCommerce before retrying", observed)
    if (observed["woo_status"] != "publish" or observed["catalog_visibility"] != intended
            or observed["editorial_drift_status"] != "in_sync" or not observed["price_matches"]):
        return _publication_uncertain(mp, req, actor, "Publication readback does not yet match (status "
                                                      f"{observed['woo_status']}, visibility "
                                                      f"{observed['catalog_visibility']}, content "
                                                      f"{observed['editorial_drift_status']} "
                                                      f"{', '.join(observed['changed_fields'])}); reconcile", observed)
    _publication_settle(mp, req, "complete_publication", actor, result=observed)
    return {"request_id": str(req["request_id"]), "status": "completed", "result": observed}


def execute_publication_request(mp, erp, woo, req, *, actor="catalog-worker", price_list="Standard Selling"):
    """Execute one claimed MP 098 publication or editorial-check request.

    ``editorial_check`` only reads ERPNext and WooCommerce and records what it
    observed. ``publish_product`` requires ERPNext Commercial Product Content
    marked Published and an ERPNext Item Price equal to the Woo regular price,
    then writes only the canonical title, descriptions, SEO metadata, status
    ``publish`` and the operator's declared catalog visibility. Price, tax,
    stock, images, categories and identity are never written, and the readback
    must show them unchanged. The write is idempotent (absolute values), so an
    uncertain request is reconciled by repeating the same checks and readback.
    Publication never activates the mapping or publishes stock.

    A request queued by Publish & Activate (MP 105) also carries what the
    operator approved. Draft ERPNext content is then set to Published, but only
    when it is exactly the approved content, and the price must be the approved one.
    """
    kind = req.get("request_kind")
    if kind not in PUBLICATION_KINDS:
        return _publication_fail(mp, req, actor, f"Unsupported publication request kind {kind!r}")
    item_code, sku = req.get("erp_item_code") or "", req.get("sku") or ""
    source_key, product_id = req.get("source_key") or "", str(req.get("target_product_id") or "")
    variation_id = req.get("target_variation_id") or None
    intended = req.get("intended_visibility")

    try:
        content = erp.get_content(item_code)
        prices = erp.get_item_prices(item_code, price_list)
        product = woo.get_product(product_id)
        variation = woo.get_variation(product_id, variation_id) if variation_id else None
        family = variation is not None and family_parent(product)
        parent_content = erp.get_content(product.get("sku")) if family else None
    except Exception as exc:
        if _definite_rejection(exc):
            return _publication_fail(mp, req, actor, f"Read refused ({_describe(exc)}); nothing was changed")
        return _publication_uncertain(mp, req, actor, f"Read failed ({_describe(exc)}); nothing was changed, "
                                                      "the worker will retry")
    if not content or content.get("item") != item_code or content.get("source_key") != source_key:
        return _publication_fail(mp, req, actor, f"ERPNext Commercial Product Content for {item_code} is missing or "
                                                 "has a different source key; nothing was changed")
    owner = variation if variation is not None else product
    if (str(product.get("id")) != product_id or owner.get("sku") != sku
            or sellable_source_key(product, variation) != source_key
            or (variation is None and product.get("type") != "simple")
            or (variation is not None and str(variation.get("id")) != str(variation_id))):
        return _publication_fail(mp, req, actor, "WooCommerce identity differs from the verified mapping "
                                                 "(ID, SKU, source key or product type); nothing was changed")
    rates = {_money(row.get("price_list_rate")) for row in prices or []}
    erp_price = rates.pop() if len(rates) == 1 else None
    if family and (not parent_content or product.get("type") != "variable"
                   or parent_content.get("source_key") != woo_meta_value_or_none(product, SOURCE_META)):
        return _publication_fail(mp, req, actor, "The product family parent or its ERPNext content differs from the "
                                                 "reviewed family; nothing was changed")
    observed = publication_observation(req, content, product, variation, erp_price, parent_content)

    if kind == "editorial_check":
        observed["woo_written"] = False
        _publication_settle(mp, req, "complete_publication", actor, result=observed)
        return {"request_id": str(req["request_id"]), "status": "completed", "result": observed}

    if variation is not None and not family:
        return _publication_fail(mp, req, actor, "Publish variations from their parent product in WooCommerce")
    approve = content.get("publication_status") == "Draft" and bool(req.get("approved_content"))
    if approve and not _content_approved(req, content):
        return _publication_fail(mp, req, actor, "The ERPNext content differs from the content that was approved; review "
                                                 "and approve it again. Nothing was changed", observed)
    if content.get("publication_status") != "Published" and not approve:
        return _publication_fail(mp, req, actor, f"ERPNext content is {content.get('publication_status') or 'Draft'}; "
                                                 "set Publication Status to Published in ERPNext after review, then "
                                                 "request publication again. Nothing was changed", observed)
    target = _editorial_target(content)
    if not target["name"]:
        return _publication_fail(mp, req, actor, "ERPNext public title is empty; nothing was changed", observed)
    if not observed["price_matches"]:
        reason = ("no single ERPNext selling price" if erp_price is None
                  else f"ERPNext Item Price {observed['erp_price']}")
        return _publication_fail(mp, req, actor, f"Price review failed: {reason} ({price_list}) does not match the "
                                                 f"WooCommerce regular price {observed['woo_price']}. Correct the "
                                                 "price, then request publication again. Nothing was changed",
                                 observed)
    if req.get("approved_price") is not None and _money(req["approved_price"]) != erp_price:
        return _publication_fail(mp, req, actor, f"The price is {observed['erp_price']}, not the approved "
                                                 f"{req['approved_price']}; approve this price or correct it. "
                                                 "Nothing was changed", observed)
    if intended not in CATALOG_VISIBILITIES:
        return _publication_fail(mp, req, actor, "Declare the intended storefront visibility first")
    if family:
        parent_target = _editorial_target(parent_content)
        approve_parent = parent_content.get("publication_status") == "Draft" and _family_content_unchanged(parent_content)
        if parent_content.get("publication_status") != "Published" and not approve_parent:
            return _publication_fail(mp, req, actor, f"Set the family parent content {product.get('sku')} to Published "
                                                     "in ERPNext after review; it differs from the approved family "
                                                     "text. Nothing was changed", observed)
        if not parent_target["name"]:
            return _publication_fail(mp, req, actor, "The family parent title is empty; nothing was changed", observed)
        if approve_parent:
            try:
                erp.publish_content(product.get("sku"), parent_content.get("modified"))
                parent_content = erp.get_content(product.get("sku"))
            except Exception as exc:
                if _definite_rejection(exc):
                    return _publication_fail(mp, req, actor, f"ERPNext refused to publish the family content "
                                                             f"({_describe(exc)}); WooCommerce is unchanged")
                return _publication_uncertain(mp, req, actor, f"Family content outcome unknown ({_describe(exc)}); "
                                                              "the worker will read back and repeat")
            if not parent_content or parent_content.get("publication_status") != "Published" \
                    or _editorial_target(parent_content) != parent_target:
                return _publication_fail(mp, req, actor, "The family content changed while it was being published; "
                                                         "review it. WooCommerce is unchanged")
    if approve:
        try:
            erp.publish_content(item_code, content.get("modified"))
            content = erp.get_content(item_code)
        except Exception as exc:
            if _definite_rejection(exc):
                return _publication_fail(mp, req, actor, f"ERPNext refused to publish the approved content "
                                                         f"({_describe(exc)}); WooCommerce is unchanged")
            return _publication_uncertain(mp, req, actor, f"ERPNext content outcome unknown ({_describe(exc)}); "
                                                          "the worker will read back and repeat")
        if not content or content.get("publication_status") != "Published" or _editorial_target(content) != target:
            return _publication_fail(mp, req, actor, "ERPNext content changed while it was being published; review it "
                                                     "and approve it again. WooCommerce is unchanged")

    # Write a description only when it would change something: other content, or (once, on the
    # operator's request) other styling. WordPress always stores its own form of the markup.
    def outdated(field):
        stored = product.get(field) or ""
        how = compare_html(target[field], stored)[0]
        return how == "content" or (how == "serialization" and not req.get("reconcile_only")
                                    and presentation_differs(target[field], stored))
    if family:
        return _publish_variation(mp, woo, req, actor, content, parent_content, product, variation, target,
                                  erp_price, intended)
    body = {k: target[k] for k in ("description", "short_description") if outdated(k)}
    if (product.get("name") or "") != target["name"]:
        body["name"] = target["name"]
    meta = [{"key": k, "value": target[k]} for k in SEO_KEYS
            if (woo_meta_value(product, k) or "") != target[k]]
    if meta:
        body["meta_data"] = meta
    if product.get("status") != "publish":
        body["status"] = "publish"
    if product.get("catalog_visibility") != intended:
        body["catalog_visibility"] = intended
    before = {k: product.get(k) for k in PUBLICATION_UNCHANGED}
    if body:
        try:
            woo.update_publication(product_id, body)
        except Exception as exc:
            if _definite_rejection(exc) and not isinstance(exc, ValueError):
                return _publication_fail(mp, req, actor, f"WooCommerce refused the publication ({_describe(exc)}); "
                                                         "nothing was changed")
            return _publication_uncertain(mp, req, actor, f"WooCommerce publication outcome unknown "
                                                          f"({_describe(exc)}); the worker will read back and repeat")
        try:
            product = woo.get_product(product_id)
        except Exception as exc:
            return _publication_uncertain(mp, req, actor, f"Readback after publication failed ({_describe(exc)}); "
                                                          "the worker will reconcile")
    after = {k: product.get(k) for k in PUBLICATION_UNCHANGED}
    observed = publication_observation(req, content, product, None, erp_price)
    observed.update(woo_written=bool(body), written_fields=sorted(set(body) - {"meta_data"}) +
                    sorted(m["key"] for m in body.get("meta_data", [])))
    if after != before:
        changed = sorted(k for k in before if before[k] != after[k])
        return _publication_fail(mp, req, actor, "WooCommerce changed fields this worker does not own during "
                                                 f"publication ({', '.join(changed)}); review the product in "
                                                 "WooCommerce before retrying", observed)
    stored = [k for k in observed["changed_fields"] if k in RICH_TEXT_FIELDS]
    if stored and body and {"full_description": "description"}.get(stored[0], stored[0]) in body:
        # WooCommerce accepted the text and stored other content. Writing it again gives the same result.
        return _publication_fail(mp, req, actor, "WooCommerce stored different content than ERPNext sent. "
                                                 f"{observed['editorial_drift_detail']}. Status is "
                                                 f"{observed['woo_status']}, visibility {observed['catalog_visibility']}. "
                                                 "Correct the ERPNext content, then publish again", observed)
    if (observed["woo_status"] != "publish" or observed["catalog_visibility"] != intended
            or observed["editorial_drift_status"] != "in_sync" or not observed["price_matches"]):
        return _publication_uncertain(mp, req, actor, "Publication readback does not yet match (status "
                                                      f"{observed['woo_status']}, visibility "
                                                      f"{observed['catalog_visibility']}, content "
                                                      f"{observed['editorial_drift_status']} "
                                                      f"{', '.join(observed['changed_fields'])}); reconcile", observed)
    _publication_settle(mp, req, "complete_publication", actor, result=observed)
    return {"request_id": str(req["request_id"]), "status": "completed", "result": observed}


EXECUTORS = {"create_new_product": execute_new_product_request, "link_existing": execute_link_request}


def _dispatch(mp, erp, woo, req, actor):
    kind = req.get("request_kind")
    if kind not in EXECUTORS:
        return _fail(mp, req, actor, f"Unsupported catalog request kind {kind!r}")
    return EXECUTORS[kind](mp, erp, woo, req, actor=actor)


def _summary(req, mode, outcome=None):
    row = {"request_id": str(req["request_id"]), "ecommerce_id": req.get("ecommerce_id"),
           "request_kind": req.get("request_kind"), "mode": mode, "attempt": req.get("attempt")}
    if outcome is not None:
        row.update({k: outcome[k] for k in ("status", "error", "warning") if outcome.get(k)})
    return row


MAX_ITEM_GROUPS = 500


def refresh_item_groups(mp, erp, *, site, provider="woocommerce", actor="catalog-request-worker"):
    """Record ERPNext's leaf Item Groups for the product-creation dropdown.

    Reads ERPNext only (GET); the snapshot is appended to MushroomProcess, where
    Appsmith reads it without ERP credentials. A missing, empty or possibly
    truncated list is refused so the previous snapshot stays in use.
    """
    rows = erp.list_leaf_item_groups(limit=MAX_ITEM_GROUPS + 1)
    if not isinstance(rows, list) or not rows:
        raise ValueError("ERPNext returned no leaf Item Groups; the previous snapshot is kept")
    if len(rows) > MAX_ITEM_GROUPS:
        raise ValueError(f"ERPNext returned more than {MAX_ITEM_GROUPS} leaf Item Groups; refusing a possibly truncated list")
    groups = []
    for row in rows:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ValueError("ERPNext returned an Item Group without a name")
        if row.get("is_group") not in (None, 0, False, "0"):
            raise ValueError(f"ERPNext returned group Item Group {name!r} for a leaf query")
        parent = row.get("parent_item_group")
        groups.append({"name": name.strip(), "parent": parent.strip() if isinstance(parent, str) and parent.strip() else None})
    result = _catalog_worker(mp, {"action": "record_item_groups", "provider": provider, "site_key": site,
                                  "actor": actor, "item_groups": groups})
    return {"snapshot_id": result.get("snapshot_id"), "group_count": result.get("group_count"),
            "groups": sorted(g["name"] for g in groups)}


def preview_catalog_requests(mp, *, site, provider="woocommerce", limit=10, stale_minutes=15):
    """List the work a live run would take, without keeping any change.

    The worker RPC exposes no read-only listing, so recovery and claims run in
    one transaction that is always rolled back.
    """
    peek = {"would_recover": 0, "pending": [], "reconcile": [], "publication": []}
    with mp.connect() as db:
        try:
            def call(body):
                raw = db.execute("SELECT public.mp_catalog_worker(%s::jsonb)", (json.dumps(body),)).fetchone()[0]
                return json.loads(raw) if isinstance(raw, str) else raw
            base = {"provider": provider, "site_key": site, "actor": "catalog-request-preview"}
            peek["would_recover"] = call(dict(base, action="recover_stale", stale_minutes=stale_minutes)).get("recovered", 0)
            for mode, key in (("pending", "pending"), ("reconcile", "reconcile")):
                while len(peek["pending"]) + len(peek["reconcile"]) < limit:
                    req = call(dict(base, action="claim_request", mode=mode))
                    if not req:
                        break
                    peek[key].append(_summary(req, mode))
            peek["would_recover"] += call(dict(base, action="recover_publication",
                                               stale_minutes=stale_minutes)).get("recovered", 0)
            for mode in ("pending", "reconcile"):
                while len(peek["publication"]) < limit:
                    req = call(dict(base, action="claim_publication", mode=mode))
                    if not req:
                        break
                    peek["publication"].append(_summary(req, mode))
        finally:
            db.rollback()
    return peek


def process_catalog_requests(mp, erp, woo, *, site, provider="woocommerce", limit=5, stale_minutes=15,
                             actor="catalog-request-worker"):
    """Recover stale claims, then process pending and reconcile-only requests.

    Creation and link requests (MP 096) run first, then publication and
    editorial-check requests (MP 098); ``limit`` bounds the total.
    """
    recovered = _catalog_worker(mp, {"action": "recover_stale", "provider": provider, "site_key": site,
                                     "actor": actor, "stale_minutes": stale_minutes}).get("recovered", 0)
    processed = []
    for mode in ("pending", "reconcile"):
        while len(processed) < limit:
            req = _catalog_worker(mp, {"action": "claim_request", "mode": mode, "provider": provider,
                                       "site_key": site, "actor": actor})
            if not req:
                break
            try:
                outcome = _dispatch(mp, erp, woo, req, actor)
            except Exception as exc:  # MP itself failed: the claim recovers as uncertain later
                outcome = {"status": "error", "error": f"MushroomProcess call failed ({_describe(exc)}); "
                                                      "the claim is recovered as uncertain after the stale interval"}
            processed.append(_summary(req, mode, outcome))
    recovered += _catalog_worker(mp, {"action": "recover_publication", "provider": provider, "site_key": site,
                                      "actor": actor, "stale_minutes": stale_minutes}).get("recovered", 0)
    for mode in ("pending", "reconcile"):
        while len(processed) < limit:
            req = _catalog_worker(mp, {"action": "claim_publication", "mode": mode, "provider": provider,
                                       "site_key": site, "actor": actor})
            if not req:
                break
            try:
                outcome = execute_publication_request(mp, erp, woo, req, actor=actor)
            except Exception as exc:  # MP itself failed: the claim recovers as uncertain later
                outcome = {"status": "error", "error": f"MushroomProcess call failed ({_describe(exc)}); "
                                                      "the claim is recovered as uncertain after the stale interval"}
            processed.append(_summary(req, mode, outcome))
    return {"recovered": recovered, "processed": processed}


def _classification_evidence(erp, item_code):
    evidence = erp.get_classification(item_code)
    if not isinstance(evidence, dict) or evidence.get("item") != item_code:
        raise ValueError("ERPNext returned another Item's classification")
    return {"item": item_code, "current": evidence.get("current"), "scheduled": evidence.get("scheduled")}


def process_classifications(mp, erp, *, site, provider="woocommerce", limit=5, stale_minutes=15,
                            actor="catalog-request-worker"):
    """Record operators' tax classifications in ERPNext and read classifications back (MP 105).

    ERPNext decides: it checks that the operator may review, applies its review rules and keeps the
    history. The result recorded in MushroomProcess is always a separate read after the write.
    Repeating a request is safe because an unchanged classification creates no new review.
    """
    base = {"provider": provider, "site_key": site, "actor": actor}
    processed = []
    while len(processed) < limit:
        try:
            req = _catalog_worker(mp, dict(base, action="claim_classification", stale_minutes=stale_minutes))
        except Exception as exc:
            if "Unsupported mp_catalog_worker action" in str(exc):  # MushroomProcess without migration 105
                return {"processed": [], "reads": 0}
            raise
        if not req.get("request_id"):
            break
        settle, answer, evidence = {"status": "completed"}, {}, None
        try:
            answer = erp.record_classification(
                item=req["erp_item_code"], category=req["category"], operator=req["requested_by"],
                request_id=str(req["request_id"]), mapping=str(req["ecommerce_id"]),
                expected_prior=req.get("expected_review") or "")
            evidence = _classification_evidence(erp, req["erp_item_code"])
            shown = [(evidence[k] or {}).get("category") for k in ("current", "scheduled")]
            if answer.get("status") not in ("recorded", "unchanged"):
                settle = {"status": "failed", "error": answer.get("message") or "ERPNext refused the classification"}
            elif req["category"] not in shown:
                settle = {"status": "uncertain", "error": "ERPNext does not show the saved classification yet"}
        except Exception as exc:
            # A refusal of the write is final. Any other failure is repeated; that cannot record twice.
            final = not answer and _definite_rejection(exc)
            settle = {"status": "failed" if final else "uncertain",
                      "error": f"ERPNext {'refused the classification' if final else 'did not confirm the classification'} "
                               f"({_describe(exc)})"}
        if evidence:
            settle["result"] = evidence
        _catalog_worker(mp, dict(base, action="settle_classification", request_id=str(req["request_id"]),
                                 claim_token=str(req["claim_token"]), outcome=answer.get("status"), **settle))
        row = {"request_id": str(req["request_id"]), "ecommerce_id": req["ecommerce_id"],
               "request_kind": "tax_classification", "status": settle["status"]}
        processed.append(dict(row, error=settle["error"]) if "error" in settle else row)
    reads = 0
    for row in _catalog_worker(mp, dict(base, action="classification_reads")).get("reads") or []:
        try:
            packet = {"result": _classification_evidence(erp, row["erp_item_code"])}
        except Exception as exc:
            packet = {"error": _describe(exc)}
        _catalog_worker(mp, dict(base, action="record_classification", ecommerce_id=row["ecommerce_id"],
                                 erp_item_code=row["erp_item_code"], **packet))
        reads += 1
    return {"processed": processed, "reads": reads}


def refresh_tax_options(mp, erp, *, site, provider="woocommerce", actor="catalog-request-worker"):
    """Record the classifications ERPNext offers, for the page's dropdown."""
    options = erp.list_tax_classifications()
    if not isinstance(options, list) or not options:
        raise ValueError("ERPNext returned no tax classifications; the previous list is kept")
    _catalog_worker(mp, {"action": "record_tax_options", "provider": provider, "site_key": site, "actor": actor,
                         "options": [{"value": o["value"], "label": o["label"]} for o in options]})
    return len(options)


def refresh_storefront_categories(mp, woo, *, site, provider="woocommerce", actor="catalog-request-worker"):
    """Record WooCommerce's product categories for the page's dropdown when they are due (MP 106; read-only on Woo)."""
    base = {"provider": provider, "site_key": site, "actor": actor}
    try:
        if not _catalog_worker(mp, dict(base, action="claim_storefront_categories")).get("due"):
            return None
    except Exception as exc:
        if "Unsupported mp_catalog_worker action" in str(exc):  # MushroomProcess without migration 106
            return None
        raise
    rows = {int(r["id"]): r for r in woo.list_categories()}
    if not rows:
        raise ValueError("WooCommerce returned no product categories; the previous list is kept")

    def path(row):
        names, seen = [], set()
        while row and int(row["id"]) not in seen:
            seen.add(int(row["id"]))
            names.insert(0, html.unescape(str(row["name"])).strip())
            row = rows.get(int(row.get("parent") or 0))
        return " > ".join(names)

    _catalog_worker(mp, dict(base, action="record_storefront_categories", categories=[
        {"id": i, "name": html.unescape(str(r["name"])).strip(), "path": path(r)} for i, r in rows.items()]))
    return len(rows)


def advance_publish_authorizations(mp, *, site, provider="woocommerce", actor="catalog-request-worker"):
    """Let MushroomProcess queue the next step of every open Publish & Activate authorization (MP 105).

    The operator already authorized each one; this supplies no input and makes no decision. A
    MushroomProcess without migration 105 has none.
    """
    base = {"provider": provider, "site_key": site, "actor": actor}
    try:
        ids = _catalog_worker(mp, dict(base, action="open_publish_authorizations")).get("authorizations") or []
    except Exception as exc:
        if "Unsupported mp_catalog_worker action" in str(exc):
            return []
        raise
    return [_catalog_worker(mp, dict(base, action="advance_publish_authorization", authorization_id=i)) for i in ids]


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
        if item.get("woo_fields"):
            rows[-1]["woo_fields"] = item["woo_fields"]
    if expected:
        raise ValueError("Incomplete Woo stock readback")
    if rows and stock_interface(mp):
        stock_call(mp, "confirm_stock", site, revision=str(snapshot["revision"]), results=rows)
    elif rows:
        with mp.connect() as db:
            db.execute("SELECT public.mp_catalog_worker(%s::jsonb)", (json.dumps(dict(
                action="record_sync_readback", provider="woocommerce", site_key=site, actor=actor,
                revision=str(snapshot["revision"]), results=rows)),))
