"""Provider-neutral recurring authoritative ERPNext commercial catalog publication (#86).

Ownership boundaries:
- ERPNext owns shared product title, short/full description, shared SEO metadata,
  commercial identifiers (SKU/GTIN/barcode), base price, and explicit channel overrides.
- MushroomProcess owns physical inventory, operational availability, reservations, and fulfillment.
- WordPress/WooCommerce owns primary public media assets and storefront presentation.

Reuses PR #223 offline comparison semantics and PR #227/#146 reviewed dynamic mapping lifecycle.
Never modifies WordPress imagery, physical inventory, reservations, order history,
non-sellable/draft visibility, or unrelated merchandising configuration.
"""
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from catalog_mapping import detect_editorial_drift, editorial_hash
from editorial_html import compare_html
from editorial_projection import SEO, _meta

SIMPLE_EDITORIAL_FIELDS = {
    "name": "public_title",
    "short_description": "short_description",
    "description": "full_description",
    **SEO,
}
VARIATION_EDITORIAL_FIELDS = {
    "description": "full_description",
}
GTIN_META_KEY = "_rootedops_gtin"

# Strictly protected WooCommerce fields: editorial/price publication must NEVER mutate these.
PROTECTED_WOO_FIELDS = (
    "id",
    "type",
    "status",
    "catalog_visibility",
    "manage_stock",
    "stock_quantity",
    "stock_status",
    "backorders",
    "images",
    "categories",
    "attributes",
    "variations",
    "tax_status",
    "tax_class",
    "virtual",
    "downloadable",
)


def canonical_digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _parse_iso_utc(raw):
    """Parse ERPNext/WooCommerce timestamps into aware UTC datetimes, or None if blank/unparseable."""
    text = str(raw or "").strip()
    if not text:
        return None
    norm = text.replace(" ", "T")
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_price(value):
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        dec = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"Invalid commercial price value: {value!r}")
    if not dec.is_finite() or dec <= 0:
        raise ValueError(f"Commercial price must be strictly positive: {value!r}")
    return format(dec.quantize(Decimal("0.01")), ".2f")


def _extract_erp_price(record, override, currency="USD", price_list="Standard Selling"):
    """Resolve authoritative base price with explicit channel price_override precedence."""
    if override and str(override.get("price_override") or "").strip():
        raw_ov = str(override["price_override"]).strip()
        try:
            if Decimal(raw_ov) > 0:
                return _format_price(raw_ov), "override"
        except InvalidOperation:
            raise ValueError(f"Invalid channel price_override: {raw_ov!r}")
    prices = [
        p for p in (record.get("prices") or [])
        if (not currency or (p.get("currency") or currency) == currency)
        and (not price_list or (p.get("price_list") or price_list) == price_list)
    ]
    if not prices:
        return "", "missing"
    if len(prices) > 1:
        rates = {str(p.get("item_price_rate", p.get("price_list_rate", ""))) for p in prices}
        if len(rates) > 1:
            raise ValueError(f"Ambiguous ERP Item Price records for {record['item']['item_code']}")
    raw = prices[0].get("item_price_rate", prices[0].get("price_list_rate", ""))
    return _format_price(raw), "shared"


def _extract_erp_gtin(record):
    item = record.get("item") or {}
    if (item.get("gtin") or "").strip():
        return (item.get("gtin") or "").strip()
    for row in item.get("barcodes") or []:
        if (row.get("barcode") or "").strip():
            return (row.get("barcode") or "").strip()
    return ""


def _extract_woo_gtin(product):
    guid = (product.get("global_unique_id") or "").strip()
    if guid:
        return guid
    meta = _meta(product, GTIN_META_KEY)
    return ((meta or {}).get("value") or "").strip()


def _fields_equal(field, expected, actual, *, is_variation=False):
    exp = expected or ""
    act = actual or ""
    if exp == act:
        return True
    if is_variation and field == "description":
        # WC_REST_Product_Variations_Controller applies wc_format_content() (<p>...\n)
        # even under context=edit; treat exact <p>-wrapped equivalent as matching.
        exp_s = exp.strip()
        act_s = act.strip()
        if act_s == exp_s or act_s == f"<p>{exp_s}</p>":
            return True
    # WordPress stores its own form of the markup; only a difference in content counts.
    return field in ("description", "short_description") and compare_html(exp, act)[0] != "content"


def _woo_target_key(product_id, variation_id=""):
    pid = str(product_id or "").strip()
    vid = str(variation_id or "").strip()
    return f"{pid}:{vid}" if vid else f"{pid}:"


def _index_woo_products(products):
    destinations = {}
    for product in products:
        pid = str(product["id"])
        parent_id = product.get("parent_id")
        key = (str(parent_id), pid) if parent_id else (pid, "")
        if key in destinations:
            raise ValueError(f"Duplicate Woo snapshot identity {key}")
        destinations[key] = product
    return destinations


def _snapshot_protected(product):
    return {k: deepcopy(product.get(k)) for k in PROTECTED_WOO_FIELDS}


@contextmanager
def editorial_lock(lock_path):
    """Advisory file lock isolated from the stock publisher lock."""
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class PublicationLedger:
    """Durable SQLite receipt and checkpoint store for revision-aware retries & restart recovery."""

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS publication_receipts (
                    provider TEXT NOT NULL,
                    site_key TEXT NOT NULL,
                    target_key TEXT NOT NULL,
                    erp_item_code TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0,
                    target_digest TEXT NOT NULL,
                    erp_modified TEXT NOT NULL DEFAULT '',
                    woo_modified TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    last_error TEXT NOT NULL DEFAULT '',
                    changed_fields TEXT NOT NULL DEFAULT '[]',
                    verified_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (provider, site_key, target_key)
                );
                CREATE TABLE IF NOT EXISTS publication_runs (
                    run_id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    site_key TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary_json TEXT NOT NULL DEFAULT '{}'
                );
            """)

    def get_receipt(self, provider, site_key, target_key):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM publication_receipts WHERE provider=? AND site_key=? AND target_key=?",
                (provider, site_key, target_key),
            ).fetchone()
            return dict(row) if row else None

    def all_receipts(self, provider, site_key):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM publication_receipts WHERE provider=? AND site_key=?",
                (provider, site_key),
            ).fetchall()
            return {r["target_key"]: dict(r) for r in rows}

    def record_receipt(
        self,
        *,
        provider,
        site_key,
        target_key,
        erp_item_code,
        target_digest,
        erp_modified,
        woo_modified,
        status,
        changed_fields=(),
        last_error="",
        verified=False,
    ):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            prev = conn.execute(
                "SELECT revision FROM publication_receipts WHERE provider=? AND site_key=? AND target_key=?",
                (provider, site_key, target_key),
            ).fetchone()
            rev = (int(prev["revision"]) + 1) if prev else 1
            conn.execute(
                """INSERT INTO publication_receipts
                   (provider, site_key, target_key, erp_item_code, revision, target_digest,
                    erp_modified, woo_modified, status, last_error, changed_fields, verified_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(provider, site_key, target_key) DO UPDATE SET
                     erp_item_code=excluded.erp_item_code,
                     revision=excluded.revision,
                     target_digest=excluded.target_digest,
                     erp_modified=excluded.erp_modified,
                     woo_modified=excluded.woo_modified,
                     status=excluded.status,
                     last_error=excluded.last_error,
                     changed_fields=excluded.changed_fields,
                     verified_at=CASE WHEN excluded.verified_at<>'' THEN excluded.verified_at ELSE publication_receipts.verified_at END,
                     updated_at=excluded.updated_at""",
                (
                    provider, site_key, target_key, erp_item_code, rev, target_digest,
                    str(erp_modified or ""), str(woo_modified or ""), status,
                    str(last_error or "")[:500], json.dumps(sorted(changed_fields)),
                    now if verified else "", now,
                ),
            )
            return rev

    def record_run(self, run_id, provider, site_key, mode, status, summary, started_at):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO publication_runs(run_id, provider, site_key, started_at, finished_at, mode, status, summary_json)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(run_id) DO UPDATE SET
                     finished_at=excluded.finished_at, status=excluded.status, summary_json=excluded.summary_json""",
                (run_id, provider, site_key, started_at, now, mode, status, json.dumps(summary, sort_keys=True)),
            )


def _resolve_target_fields(record, mapping, override, *, is_variation, price_list="Standard Selling", currency="USD"):
    """Compute authoritative target field values and basis ('shared'|'override') for one mapped destination."""
    content = record.get("content") or {}
    field_map = VARIATION_EDITORIAL_FIELDS if is_variation else SIMPLE_EDITORIAL_FIELDS
    targets = {}
    basis = {}
    for dest_field, erp_field in field_map.items():
        ov_key = "title" if erp_field == "public_title" else erp_field
        ov_val = (override or {}).get(ov_key)
        if ov_val is not None and str(ov_val).strip() != "":
            targets[dest_field] = ov_val
            basis[dest_field] = "override"
        else:
            targets[dest_field] = content.get(erp_field) or ""
            basis[dest_field] = "shared"

    price_str, price_basis = _extract_erp_price(record, override, currency=currency, price_list=price_list)
    targets["regular_price"] = price_str
    basis["regular_price"] = price_basis

    gtin = _extract_erp_gtin(record)
    if gtin:
        targets[GTIN_META_KEY] = gtin
        basis[GTIN_META_KEY] = "shared"

    sku = (mapping.get("external_sku") or "").strip()
    return targets, basis, sku


def _read_woo_comparable(product, *, is_variation):
    field_map = VARIATION_EDITORIAL_FIELDS if is_variation else SIMPLE_EDITORIAL_FIELDS
    actual = {}
    for dest_field in field_map:
        if dest_field in SEO:
            actual[dest_field] = ((_meta(product, dest_field) or {}).get("value") or "")
        else:
            actual[dest_field] = product.get(dest_field) or ""
    raw_price = str(product.get("regular_price") or "").strip()
    if raw_price:
        try:
            actual["regular_price"] = format(Decimal(raw_price).quantize(Decimal("0.01")), ".2f")
        except InvalidOperation:
            actual["regular_price"] = raw_price
    else:
        actual["regular_price"] = ""
    actual[GTIN_META_KEY] = _extract_woo_gtin(product)
    return actual


def reconcile_catalog(
    erp_catalog,
    woo_products,
    *,
    site_key="danks.store",
    provider="woocommerce",
    reviewed_cohort=None,
    receipts=None,
    resolutions=None,
    price_list="Standard Selling",
    currency="USD",
    allow_draft_content=False,
):
    """Complete field-level comparison and eligibility classification between ERPNext and WooCommerce.

    Safety invariants:
    - Never overwrites non-empty WooCommerce content with blank ERPNext values (emits backfill candidate).
    - Preserves valid newer WooCommerce content when woo.date_modified_gmt > erp.modified unless explicitly resolved.
    - Refuses stale or unapproved ERPNext records unless explicitly permitted in isolated staging.
    - Respects reviewed dynamic cohort eligibility when provided (disabled/unreviewed mappings are never written).
    """
    t0 = time.perf_counter()
    destinations = _index_woo_products(woo_products)
    receipts = receipts or {}
    resolutions = resolutions or {}

    active_woo_ids = None
    disabled_woo_ids = set()
    if reviewed_cohort is not None:
        active_woo_ids = {str(m["woo_id"]) for m in (reviewed_cohort.get("active_mappings") or [])}
        disabled_woo_ids = {
            str(m["woo_id"]) for m in (reviewed_cohort.get("disable_pending_mappings") or [])
        } | {
            str(m["woo_id"]) for m in (reviewed_cohort.get("order_mappings") or [])
            if not m.get("enabled", False)
        }

    records = []
    mapped_keys = set()
    seen_items = set()
    backfill_entries = []

    for record in erp_catalog:
        code = record["item"]["item_code"]
        if code in seen_items:
            raise ValueError(f"Duplicate ERP Item snapshot {code}")
        seen_items.add(code)
        content = record.get("content") or {}
        if content and content.get("item") != code:
            raise ValueError(f"ERP content identity mismatch for {code}")

        mappings = [
            m for m in (record.get("mappings") or [])
            if (m.get("provider") or "").strip().lower() == provider and (m.get("site_key") or "").strip() == site_key
        ]
        overrides = [
            ov for ov in (content.get("channel_overrides") or [])
            if (ov.get("provider") or "").strip().lower() == provider and (ov.get("site_key") or "").strip() == site_key
        ]
        if len(overrides) > 1:
            raise ValueError(f"Ambiguous {provider} content override for {code}")
        override = overrides[0] if overrides else {}

        if not mappings:
            records.append({"erp_item": code, "status": "unmapped_erp"})
            continue

        for mapping in mappings:
            ext_prod = str(mapping["external_product_id"])
            ext_var = str(mapping.get("external_variation_id") or "")
            key = (ext_prod, ext_var)
            if mapping["item"] != code or key in mapped_keys:
                raise ValueError(f"Ambiguous ERP mapping for channel identity {key}")
            mapped_keys.add(key)

            tkey = _woo_target_key(ext_prod, ext_var)
            effective_woo_id = ext_var or ext_prod
            is_variation = bool(ext_var)
            product = destinations.get(key)
            prev_receipt = receipts.get(tkey)

            row = {
                "erp_item": code,
                "woo_product": ext_prod,
                "woo_variation": ext_var,
                "target_key": tkey,
                "is_variation": is_variation,
                "sync_enabled": bool(mapping.get("sync_enabled")),
                "publication_status": content.get("publication_status") or "",
                "source_key": content.get("source_key") or "",
                "erp_modified": str(content.get("modified") or ""),
                "ecommerce_id": mapping.get("mushroomprocess_ecommerce_id") or "",
            }

            if product is None:
                row["status"] = "missing_woo"
                records.append(row)
                continue

            row["woo_status"] = product.get("status") or ""
            row["woo_modified"] = str(product.get("date_modified_gmt") or "")
            row["sku_matches_mapping"] = bool(mapping.get("external_sku")) and (
                (product.get("sku") or "") == mapping["external_sku"]
            )

            # Check mapping eligibility
            if active_woo_ids is not None:
                if effective_woo_id in disabled_woo_ids:
                    row["status"] = "disabled_mapping"
                    records.append(row)
                    continue
                if effective_woo_id not in active_woo_ids:
                    row["status"] = "ineligible_unreviewed"
                    records.append(row)
                    continue
                reviewed = next(m for m in reviewed_cohort["active_mappings"]
                                if str(m["woo_id"]) == effective_woo_id)
                if (str(reviewed["product_id"]) != ext_prod or reviewed["sku"] != mapping.get("external_sku")
                        or reviewed["erp_item_code"] != code or reviewed["source_key"] != row["source_key"]
                        or str(reviewed["ecommerce_id"]) != str(row["ecommerce_id"])
                        or bool(reviewed.get("parent_woo_id")) != is_variation):
                    row["status"] = "mapping_identity_review"
                    records.append(row)
                    continue
                if product.get("status") != "publish" or product.get("purchasable") is False:
                    row["status"] = "ineligible_woo_status"
                    records.append(row)
                    continue
            if mapping.get("sync_enabled") not in (1, True):
                row["status"] = "ineligible_sync_disabled"
                records.append(row)
                continue

            if not content or not (content.get("public_title") or "").strip():
                row["status"] = "missing_erp_content"
                records.append(row)
                continue

            if not allow_draft_content and content.get("publication_status") != "Published":
                row["status"] = "unapproved_erp_status"
                records.append(row)
                continue

            if not row["sku_matches_mapping"]:
                row["status"] = "sku_mismatch_review"
                records.append(row)
                continue

            targets, basis, _sku = _resolve_target_fields(
                record, mapping, override, is_variation=is_variation,
                price_list=price_list, currency=currency,
            )
            actual = _read_woo_comparable(product, is_variation=is_variation)

            erp_dt = _parse_iso_utc(content.get("modified"))
            woo_dt = _parse_iso_utc(product.get("date_modified_gmt"))
            prev_erp_dt = _parse_iso_utc((prev_receipt or {}).get("erp_modified"))
            prev_woo_dt = _parse_iso_utc((prev_receipt or {}).get("woo_modified"))

            # Refuse stale ERP record older than last verified publication receipt
            if erp_dt and prev_erp_dt and erp_dt < prev_erp_dt:
                row["status"] = "stale_erp_refused"
                row["reason"] = f"ERP modified {row['erp_modified']} precedes last verified {prev_receipt['erp_modified']}"
                records.append(row)
                continue

            woo_newer_than_erp = bool(
                woo_dt and erp_dt and woo_dt > erp_dt
                and (prev_woo_dt is None or woo_dt > prev_woo_dt)
            )
            item_resolutions = resolutions.get(code) or resolutions.get(tkey) or {}

            differences = {}
            publishable_changes = {}
            backfill_fields = {}
            conflicts = {}

            for field, erp_val in targets.items():
                woo_val = actual.get(field, "")
                if _fields_equal(field, erp_val, woo_val, is_variation=is_variation):
                    continue
                diff_entry = {
                    "erp": erp_val,
                    "woo": woo_val,
                    "basis": basis.get(field, "shared"),
                }
                differences[field] = diff_entry

                # Rule 1: Never overwrite non-empty Woo content with blank ERP value -> backfill candidate!
                if not str(erp_val or "").strip() and str(woo_val or "").strip():
                    diff_entry["disposition"] = "erp_missing_backfill_candidate"
                    erp_backfill_field = (
                        VARIATION_EDITORIAL_FIELDS.get(field) if is_variation
                        else SIMPLE_EDITORIAL_FIELDS.get(field)
                    )
                    if erp_backfill_field and basis.get(field) == "shared":
                        backfill_fields[erp_backfill_field] = woo_val
                    else:
                        conflicts[field] = "blank_erp_nonempty_woo"
                    continue

                # Rule 2: Preserve valid newer WooCommerce content unless explicitly resolved!
                resolution = item_resolutions.get(field)
                if woo_newer_than_erp and resolution != "use_erp":
                    if resolution == "backfill_erp":
                        erp_backfill_field = (
                            VARIATION_EDITORIAL_FIELDS.get(field) if is_variation
                            else SIMPLE_EDITORIAL_FIELDS.get(field)
                        )
                        if erp_backfill_field:
                            backfill_fields[erp_backfill_field] = woo_val
                        diff_entry["disposition"] = "resolved_backfill_erp"
                    else:
                        diff_entry["disposition"] = "conflict_newer_woo"
                        conflicts[field] = "woo_modified_newer_than_erp"
                    continue

                diff_entry["disposition"] = "publish_erp"
                publishable_changes[field] = erp_val

            if backfill_fields:
                backfill_entries.append({
                    "item_code": code,
                    "fields": backfill_fields,
                    "allow_overwrite": any(
                        bool((content.get(f) or "").strip()) for f in backfill_fields
                    ),
                    "expected_before": {f: (content.get(f) or "") for f in backfill_fields},
                })

            row["differences"] = differences
            row["publishable_changes"] = publishable_changes
            row["backfill_fields"] = backfill_fields
            row["conflicts"] = conflicts
            row["target_digest"] = canonical_digest({
                "provider": provider,
                "site_key": site_key,
                "target_key": tkey,
                "erp_item": code,
                "targets": targets,
            })
            row["protected_snapshot"] = _snapshot_protected(product)

            if conflicts:
                row["status"] = "conflict_review"
            elif backfill_fields and not publishable_changes:
                row["status"] = "backfill_required"
            elif publishable_changes:
                if (
                    prev_receipt
                    and prev_receipt.get("status") == "verified"
                    and prev_receipt.get("target_digest") == row["target_digest"]
                ):
                    row["status"] = "drift_detected"
                else:
                    row["status"] = "publish_ready"
            else:
                row["status"] = "match"

            records.append(row)

    for key in sorted(destinations.keys() - mapped_keys):
        records.append({"woo_product": key[0], "woo_variation": key[1], "status": "unmapped_woo"})

    elapsed = round(time.perf_counter() - t0, 6)
    counts = dict(Counter(r["status"] for r in records))
    backfill_plan = build_backfill_plan(backfill_entries)
    return {
        "schema_version": 1,
        "provider": provider,
        "site_key": site_key,
        "erp_items": len(seen_items),
        "woo_records": len(destinations),
        "elapsed_seconds": elapsed,
        "counts": counts,
        "backfill_plan": backfill_plan,
        "records": records,
    }


def build_backfill_plan(entries):
    """Build a deterministic, digest-locked ERP backfill plan compatible with apply_reviewed_backfill."""
    ordered = sorted(entries, key=lambda e: e["item_code"])
    return {
        "count": len(ordered),
        "approve_digest": canonical_digest({"entries": ordered}) if ordered else "",
        "entries": ordered,
    }


def _build_woo_update_payload(woo_product, changes, *, is_variation):
    """Construct a minimal WooCommerce REST update payload containing ONLY changed authoritative fields."""
    payload = {"id": int(woo_product["id"])}
    meta_updates = []
    for key, value in changes.items():
        if key in ("name", "description", "short_description", "regular_price"):
            payload[key] = value
        elif key in SEO or key == GTIN_META_KEY:
            old = _meta(woo_product, key)
            entry = {"key": key, "value": value}
            if old and old.get("id") is not None:
                entry["id"] = old["id"]
            meta_updates.append(entry)
            if key == GTIN_META_KEY:
                payload["global_unique_id"] = value
    if meta_updates:
        payload["meta_data"] = meta_updates
    # Guard: assert zero protected keys ever enter payload!
    leaked = set(payload) & (set(PROTECTED_WOO_FIELDS) - {"id"})
    if leaked:
        raise ValueError(f"Refusing write touching protected WooCommerce fields: {sorted(leaked)}")
    return payload


class CatalogChannelAdapter:
    """Provider-neutral channel adapter contract supporting WooCommerce and future channels (e.g., Goodie Bag)."""

    provider = "abstract"

    def capabilities(self):
        raise NotImplementedError

    def fetch_destinations(self, keys):
        raise NotImplementedError

    def apply_batch(self, updates):
        raise NotImplementedError


class WooCommerceCatalogAdapter(CatalogChannelAdapter):
    """WooCommerce REST v3 adapter with chunked batch writes and exact readback verification."""

    provider = "woocommerce"

    def __init__(self, shop_origin, authorization, *, request, batch_size=25):
        self.shop_origin = shop_origin.rstrip("/")
        self.authorization = authorization
        self.request = request
        self.batch_size = max(1, min(int(batch_size or 25), 100))
        self.api_calls = 0

    def capabilities(self):
        return {
            "provider": "woocommerce",
            "supports_batch": True,
            "max_batch_size": 100,
            "supports_variations": True,
            "supports_seo_meta": True,
            "supports_price_override": True,
            "supports_gtin": True,
            "protects_media_and_stock": True,
        }

    def _call(self, path, method="GET", body=None):
        self.api_calls += 1
        return self.request(self.shop_origin + path, self.authorization, method, body)

    def fetch_destinations(self, keys):
        """Fetch destination simple/parent products and variations by explicit IDs."""
        simple_ids = sorted({int(pid) for pid, vid in keys if not vid})
        var_by_parent = {}
        for pid, vid in keys:
            if vid:
                var_by_parent.setdefault(int(pid), set()).add(int(vid))

        results = []
        for i in range(0, len(simple_ids), self.batch_size):
            chunk = simple_ids[i:i + self.batch_size]
            include = ",".join(str(x) for x in chunk)
            rows = self._call(f"/wp-json/wc/v3/products?include={include}&per_page={len(chunk)}&status=any&context=edit")
            results.extend(rows or [])

        for parent_id, vids in sorted(var_by_parent.items()):
            vid_list = sorted(vids)
            for i in range(0, len(vid_list), self.batch_size):
                chunk = vid_list[i:i + self.batch_size]
                include = ",".join(str(x) for x in chunk)
                rows = self._call(
                    f"/wp-json/wc/v3/products/{parent_id}/variations?include={include}&per_page={len(chunk)}&status=any&context=edit"
                )
                for r in (rows or []):
                    r.setdefault("parent_id", parent_id)
                results.extend(rows or [])
        return results

    def apply_batch(self, updates):
        """Apply chunked batch updates grouped cleanly into simple products vs per-parent variations."""
        simple_updates = [u for u in updates if not u["is_variation"]]
        var_groups = {}
        for u in updates:
            if u["is_variation"]:
                var_groups.setdefault(str(u["woo_product"]), []).append(u)

        outcomes = {}
        for i in range(0, len(simple_updates), self.batch_size):
            chunk = simple_updates[i:i + self.batch_size]
            resp = self._call(
                "/wp-json/wc/v3/products/batch",
                "POST",
                {"update": [u["payload"] for u in chunk]},
            )
            by_id = {int(r["id"]): r for r in (resp or {}).get("update", []) if r.get("id")}
            for u in chunk:
                pid = int(u["woo_product"])
                doc = by_id.get(pid)
                if not doc or doc.get("error"):
                    outcomes[u["target_key"]] = {"ok": False, "error": str((doc or {}).get("error") or "Missing batch response")}
                else:
                    outcomes[u["target_key"]] = {"ok": True, "doc": doc}

        for parent_id, group in sorted(var_groups.items()):
            for i in range(0, len(group), self.batch_size):
                chunk = group[i:i + self.batch_size]
                resp = self._call(
                    f"/wp-json/wc/v3/products/{parent_id}/variations/batch",
                    "POST",
                    {"update": [u["payload"] for u in chunk]},
                )
                by_id = {int(r["id"]): r for r in (resp or {}).get("update", []) if r.get("id")}
                for u in chunk:
                    vid = int(u["woo_variation"])
                    doc = by_id.get(vid)
                    if not doc or doc.get("error"):
                        outcomes[u["target_key"]] = {"ok": False, "error": str((doc or {}).get("error") or "Missing variation batch response")}
                    else:
                        doc.setdefault("parent_id", int(parent_id))
                        outcomes[u["target_key"]] = {"ok": True, "doc": doc}

        return outcomes


ADAPTERS = {
    "woocommerce": WooCommerceCatalogAdapter,
}


def publish_catalog(
    erp_catalog,
    woo_products,
    *,
    adapter=None,
    ledger=None,
    site_key="danks.store",
    provider="woocommerce",
    reviewed_cohort=None,
    resolutions=None,
    apply=False,
    allow_draft_content=False,
    price_list="Standard Selling",
    currency="USD",
    mp_worker=None,
    erp_receipt_hook=None,
    lock_path=None,
    run_id=None,
):
    """Execute recurring authoritative commercial catalog publication with readback & recovery.

    Default `apply=False` performs a complete read-only reconciliation & health report.
    When `apply=True`:
    - Writes ONLY reviewed, eligible, non-conflicting publishable deltas via `adapter.apply_batch`.
    - Performs explicit post-write destination readback via `adapter.fetch_destinations`.
    - Verifies BOTH projected fields AND untouched protected fields (images, stock, status, etc.).
    - Persists durable receipts in `ledger` (enabling revision-aware retries and resume after partial failure).
    - Optionally reports readback & editorial drift status to MushroomProcess (`mp_catalog_worker`).
    """
    started_at = datetime.now(timezone.utc).isoformat()
    t0 = time.perf_counter()
    run_id = run_id or f"pub-{int(time.time())}-{canonical_digest({'s': site_key, 't': started_at})[:8]}"

    def _run(reviewed_cohort):
        existing_receipts = ledger.all_receipts(provider, site_key) if ledger else {}
        plan = reconcile_catalog(
            erp_catalog,
            woo_products,
            site_key=site_key,
            provider=provider,
            reviewed_cohort=reviewed_cohort,
            receipts=existing_receipts,
            resolutions=resolutions,
            price_list=price_list,
            currency=currency,
            allow_draft_content=allow_draft_content,
        )
        destinations = _index_woo_products(woo_products)

        to_write = []
        skipped_idempotent = 0
        healed_receipts = 0
        for row in plan["records"]:
            if row["status"] in ("publish_ready", "drift_detected"):
                tkey = row["target_key"]
                key = (row["woo_product"], row["woo_variation"])
                woo_doc = destinations[key]
                payload = _build_woo_update_payload(
                    woo_doc, row["publishable_changes"], is_variation=row["is_variation"]
                )
                to_write.append({
                    "row": row,
                    "target_key": tkey,
                    "woo_product": row["woo_product"],
                    "woo_variation": row["woo_variation"],
                    "is_variation": row["is_variation"],
                    "payload": payload,
                })
            elif row["status"] == "match":
                skipped_idempotent += 1
                tkey = row["target_key"]
                prev = existing_receipts.get(tkey)
                if apply and ledger and prev and prev.get("status") in ("error", "uncertain", "readback_mismatch"):
                    # Destination already matches authoritative ERP state after an uncertain/partial crash;
                    # heal the durable receipt to verified without issuing a redundant write.
                    ledger.record_receipt(
                        provider=provider, site_key=site_key, target_key=tkey,
                        erp_item_code=row["erp_item"], target_digest=row["target_digest"],
                        erp_modified=row["erp_modified"], woo_modified=row["woo_modified"],
                        status="verified", changed_fields=[], last_error="", verified=True,
                    )
                    healed_receipts += 1

        written_ok = []
        errors = []
        mp_readback_rows = []
        calls_before = getattr(adapter, "api_calls", 0) if adapter else 0

        if apply and to_write:
            if adapter is None:
                raise ValueError("Channel adapter is required when apply=True")
            # Group cleanly into simple-product chunks and per-parent variation chunks so a
            # transport failure on one batch never taints another already-completed batch.
            chunk_size = getattr(adapter, "batch_size", 25)
            simple_items = [u for u in to_write if not u["is_variation"]]
            var_groups = {}
            for u in to_write:
                if u["is_variation"]:
                    var_groups.setdefault(str(u["woo_product"]), []).append(u)
            chunks = [simple_items[i:i + chunk_size] for i in range(0, len(simple_items), chunk_size)]
            for _parent_id, group in sorted(var_groups.items()):
                chunks.extend(group[i:i + chunk_size] for i in range(0, len(group), chunk_size))

            for chunk in chunks:
                if reviewed_cohort is not None:
                    keys = {(u["woo_product"], u["woo_variation"]) for u in chunk}
                    parents = {(pid, "") for pid, vid in keys if vid}
                    current = _index_woo_products(adapter.fetch_destinations(keys | parents))
                    for key in keys | parents:
                        now = current.get(key, {})
                        if now.get("status") != "publish" or now.get("purchasable") is False:
                            raise ValueError("Non-sellable Woo target or parent")
                        if key in keys:
                            old = destinations[key]
                            variation = bool(key[1])
                            if (_snapshot_protected(now) != _snapshot_protected(old)
                                    or now.get("sku") != old.get("sku")
                                    or now.get("date_modified_gmt") != old.get("date_modified_gmt")
                                    or _read_woo_comparable(now, is_variation=variation)
                                    != _read_woo_comparable(old, is_variation=variation)):
                                raise ValueError("Woo changed since review")
                try:
                    batch_outcomes = adapter.apply_batch(chunk)
                except Exception as exc:
                    for item in chunk:
                        row = item["row"]
                        err_msg = f"Batch write exception ({type(exc).__name__}): {exc}"
                        errors.append({"target_key": item["target_key"], "erp_item": row["erp_item"], "error": err_msg})
                        if ledger:
                            ledger.record_receipt(
                                provider=provider, site_key=site_key, target_key=item["target_key"],
                                erp_item_code=row["erp_item"], target_digest=row["target_digest"],
                                erp_modified=row["erp_modified"], woo_modified=row["woo_modified"],
                                status="error", changed_fields=list(row["publishable_changes"]),
                                last_error=err_msg, verified=False,
                            )
                    # Stop further chunks after transport failure so caller can recover cleanly on restart
                    break

                # Exact destination readback for every succeeded item in this chunk
                succeeded_keys = [
                    (item["woo_product"], item["woo_variation"])
                    for item in chunk if (batch_outcomes.get(item["target_key"]) or {}).get("ok")
                ]
                readback_docs = _index_woo_products(adapter.fetch_destinations(succeeded_keys)) if succeeded_keys else {}

                for item in chunk:
                    row = item["row"]
                    tkey = item["target_key"]
                    out = batch_outcomes.get(tkey) or {"ok": False, "error": "No batch outcome"}
                    if not out.get("ok"):
                        err_msg = out.get("error") or "Unknown destination write error"
                        errors.append({"target_key": tkey, "erp_item": row["erp_item"], "error": err_msg})
                        if ledger:
                            ledger.record_receipt(
                                provider=provider, site_key=site_key, target_key=tkey,
                                erp_item_code=row["erp_item"], target_digest=row["target_digest"],
                                erp_modified=row["erp_modified"], woo_modified=row["woo_modified"],
                                status="error", changed_fields=list(row["publishable_changes"]),
                                last_error=err_msg, verified=False,
                            )
                        continue

                    after_doc = readback_docs.get((row["woo_product"], row["woo_variation"]))
                    if after_doc is None:
                        err_msg = "Post-write destination readback missing"
                        errors.append({"target_key": tkey, "erp_item": row["erp_item"], "error": err_msg})
                        if ledger:
                            ledger.record_receipt(
                                provider=provider, site_key=site_key, target_key=tkey,
                                erp_item_code=row["erp_item"], target_digest=row["target_digest"],
                                erp_modified=row["erp_modified"], woo_modified=row["woo_modified"],
                                status="uncertain", changed_fields=list(row["publishable_changes"]),
                                last_error=err_msg, verified=False,
                            )
                        continue

                    # Verify protected fields remained 100% untouched (images, stock, status, tax, etc.)
                    protected_drift = [
                        k for k, before_val in row["protected_snapshot"].items()
                        if after_doc.get(k) != before_val
                    ]
                    # Verify every projected field matches destination readback
                    actual_after = _read_woo_comparable(after_doc, is_variation=row["is_variation"])
                    field_mismatches = [
                        k for k, expected_val in row["publishable_changes"].items()
                        if not _fields_equal(k, expected_val, actual_after.get(k), is_variation=row["is_variation"])
                    ]
                    if protected_drift or field_mismatches:
                        err_msg = (
                            f"Readback verification failed (protected_drift={protected_drift}, "
                            f"field_mismatches={field_mismatches})"
                        )
                        errors.append({"target_key": tkey, "erp_item": row["erp_item"], "error": err_msg})
                        if ledger:
                            ledger.record_receipt(
                                provider=provider, site_key=site_key, target_key=tkey,
                                erp_item_code=row["erp_item"], target_digest=row["target_digest"],
                                erp_modified=row["erp_modified"], woo_modified=str(after_doc.get("date_modified_gmt") or ""),
                                status="readback_mismatch", changed_fields=list(row["publishable_changes"]),
                                last_error=err_msg, verified=False,
                            )
                        continue

                    rev = 1
                    if ledger:
                        rev = ledger.record_receipt(
                            provider=provider, site_key=site_key, target_key=tkey,
                            erp_item_code=row["erp_item"], target_digest=row["target_digest"],
                            erp_modified=row["erp_modified"], woo_modified=str(after_doc.get("date_modified_gmt") or ""),
                            status="verified", changed_fields=list(row["publishable_changes"]),
                            last_error="", verified=True,
                        )
                    written_ok.append({
                        "target_key": tkey,
                        "erp_item": row["erp_item"],
                        "revision": rev,
                        "changed_fields": sorted(row["publishable_changes"]),
                    })
                    if erp_receipt_hook:
                        erp_receipt_hook({
                            "idempotency_key": f"{run_id}:{tkey}:rev{rev}",
                            "provider": provider,
                            "site_key": site_key,
                            "external_product_id": row["woo_product"],
                            "external_variation_id": row["woo_variation"],
                            "sync_status": "Synced",
                            "last_error": "",
                        })
                    if row.get("ecommerce_id"):
                        ehash = editorial_hash(
                            actual_after.get("name", ""),
                            actual_after.get("short_description", ""),
                            actual_after.get("description", ""),
                            actual_after.get("_rootedops_seo_title", ""),
                            actual_after.get("_rootedops_seo_description", ""),
                        )
                        sent = {**actual_after, **row["publishable_changes"]}
                        mp_readback_rows.append({
                            "ecommerce_id": int(row["ecommerce_id"]),
                            "woo_title": after_doc.get("name") or "",
                            "woo_status": after_doc.get("status") or "",
                            "woo_editorial_hash": ehash,
                            "erp_editorial_hash": editorial_hash(
                                sent.get("name", ""), sent.get("short_description", ""), sent.get("description", ""),
                                sent.get("_rootedops_seo_title", ""), sent.get("_rootedops_seo_description", "")),
                            "editorial_drift_status": "in_sync",
                            "editorial_drift_detail": "",
                        })

        # Also report detected drift/conflicts to MushroomProcess read-only status columns when connected
        if apply and mp_worker is not None:
            revisions = {int(m["ecommerce_id"]): m["revision"] for m in reviewed_cohort["active_mappings"]}
            for row in plan["records"]:
                if row.get("ecommerce_id") and row["status"] in ("drift_detected", "conflict_review", "backfill_required"):
                    mp_readback_rows.append({
                        "ecommerce_id": int(row["ecommerce_id"]),
                        "editorial_drift_status": "drift_detected" if row["status"] != "backfill_required" else "pending_projection",
                        "editorial_drift_detail": f"{row['status']}: {sorted((row.get('differences') or {}).keys())}",
                    })
            if mp_readback_rows:
                for receipt in mp_readback_rows:
                    receipt["mapping_revision"] = revisions[receipt["ecommerce_id"]]
                with mp_worker.connect() as db:
                    db.execute(
                        "SELECT public.mp_catalog_worker(%s::jsonb)",
                        (json.dumps({
                            "action": "record_sync_readback",
                            "actor": "catalog-publisher", "provider": provider, "site_key": site_key,
                            "results": mp_readback_rows,
                        }),),
                    )
                    db.commit()

        api_calls = (getattr(adapter, "api_calls", 0) - calls_before) if adapter else 0
        elapsed = round(time.perf_counter() - t0, 6)
        health = build_health_report(
            plan=plan,
            apply=apply,
            written_count=len(written_ok),
            skipped_idempotent=skipped_idempotent,
            errors=errors,
            api_calls=api_calls,
            elapsed_seconds=elapsed,
            ledger=ledger,
            provider=provider,
            site_key=site_key,
        )
        if ledger:
            ledger.record_run(
                run_id, provider, site_key, "apply" if apply else "dry_run",
                health["health_status"], health, started_at,
            )
        return {
            "schema_version": 1,
            "run_id": run_id,
            "apply": apply,
            "provider": provider,
            "site_key": site_key,
            "written": written_ok,
            "errors": errors,
            "backfill_plan": plan["backfill_plan"],
            "health": health,
            "reconciliation_counts": plan["counts"],
            "records": plan["records"],
        }

    def guarded():
        live = isinstance(adapter, WooCommerceCatalogAdapter) and adapter.shop_origin == "https://dankmushrooms.net"
        if apply and (live or mp_worker is not None):
            if (not mp_worker or not ledger or allow_draft_content or site_key != "danks.store"
                    or provider != "woocommerce"):
                raise ValueError("Reviewed MP worker and live receipt ledger required")
            from catalog_mapping import publication_guard, load_reviewed_cohort
            with publication_guard(mp_worker):
                current = load_reviewed_cohort(mp_worker, {"catalog_mode": "dynamic_reviewed"}, site=site_key)
                if reviewed_cohort and reviewed_cohort["cohort_revision"] != current["cohort_revision"]:
                    raise ValueError("Catalog changed since review")
                return _run(current)
        return _run(reviewed_cohort)

    if lock_path:
        with editorial_lock(lock_path):
            return guarded()
    return guarded()


def build_health_report(
    *,
    plan,
    apply,
    written_count,
    skipped_idempotent,
    errors,
    api_calls,
    elapsed_seconds,
    ledger=None,
    provider="woocommerce",
    site_key="danks.store",
):
    counts = plan["counts"]
    retry_backlog = 0
    if ledger:
        retry_backlog = sum(
            1 for r in ledger.all_receipts(provider, site_key).values()
            if r["status"] in ("error", "uncertain", "readback_mismatch")
        )
    conflicts = counts.get("conflict_review", 0) + counts.get("sku_mismatch_review", 0) + counts.get("stale_erp_refused", 0)
    drift = counts.get("drift_detected", 0)
    backfill = counts.get("backfill_required", 0)
    processed = written_count + skipped_idempotent
    throughput = round(processed / elapsed_seconds, 2) if elapsed_seconds > 0 else 0.0

    alerts = []
    if errors:
        alerts.append(f"{len(errors)} publication write/readback error(s) require retry or inspection")
    if retry_backlog:
        alerts.append(f"{retry_backlog} item(s) remain in durable retry backlog")
    if conflicts:
        alerts.append(f"{conflicts} record(s) require explicit conflict/SKU/staleness resolution")
    if backfill:
        alerts.append(f"{backfill} record(s) need reviewed ERP backfill before blank fields are skipped")
    if drift and not apply:
        alerts.append(f"{drift} previously verified record(s) show destination drift")

    status = "unhealthy" if errors else ("degraded" if (conflicts or retry_backlog or drift) else "healthy")
    return {
        "health_status": status,
        "apply": apply,
        "erp_items": plan["erp_items"],
        "woo_records": plan["woo_records"],
        "written": written_count,
        "idempotent_noop": skipped_idempotent,
        "publish_ready": counts.get("publish_ready", 0),
        "drift_detected": drift,
        "backfill_required": backfill,
        "conflicts": conflicts,
        "errors": len(errors),
        "retry_backlog": retry_backlog,
        "api_requests": api_calls,
        "elapsed_seconds": elapsed_seconds,
        "reconcile_seconds": plan["elapsed_seconds"],
        "throughput_items_per_sec": throughput,
        "alerts": alerts,
    }
