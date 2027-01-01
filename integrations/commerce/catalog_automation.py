"""Automatic runs of the reviewed catalog request executors (MushroomProcess 099).

n8n schedules each run through an authenticated catalog endpoint
(``scripts/commerce_catalog_endpoint.py``); this module is what a run does. It
adds no business rule: every request it executes was authorized by an operator
in MushroomProcess, and the existing executors keep their revision, identity,
publication and visibility fences. MushroomProcess stays the durable ledger.
Each run records its start, outcome, a sanitized error and the n8n correlation
ID there, so the operator page can tell whether automatic processing is
running.

Two components with separate credentials:

* ``catalog_requests`` creates and links products, publishes reviewed drafts,
  runs editorial checks and applies visibility changes (ERPNext and
  WooCommerce write credentials). It also continues Publish & Activate
  authorizations (MP 105): MushroomProcess queues their next step before each
  pass, so one run usually takes a product from its draft to activation.
  It also records tax classifications an operator chose and reads them back.
* ``catalog_metadata`` refreshes ERPNext leaf Item Groups and the tax
  classifications ERPNext offers when an operator asked
  for it or the snapshot is older than ``max_age_hours`` (a read-only ERPNext
  credential; no WooCommerce credential).

Remote shutdown stays with stock publication readback and tax readiness with the
reviewed catalog tax reconciler; neither is claimed here.
"""
import json
import re

from catalog_mapping import (_catalog_worker, advance_publish_authorizations, process_catalog_requests,
                             process_classifications, process_visibility_requests, refresh_item_groups,
                             refresh_storefront_categories, refresh_tax_options)

COMPONENTS = ("catalog_requests", "catalog_metadata")
UNSETTLED = ("failed", "uncertain", "error")
# Creation, content check, classification (read, save), publication, activation: one pass each, and a last look.
MAX_PASSES = 7
BACKOFF_ERROR = ("The last Item Group refresh failed; it is retried automatically 30 minutes after that "
                 "attempt (see the failed n8n execution before this one)")
_CORRELATION = re.compile(r"^[A-Za-z0-9._:/-]{1,120}$")
_SECRETS = re.compile(r"(?i)(password|passwd|secret|token|authorization|apikey|api_key)\s*[=:]\s*\S+")


def sanitize_error(exc):
    """Short operator-safe description of an exception: no credentials or payloads."""
    code = getattr(exc, "code", None)
    head = f"HTTP {code}" if isinstance(code, int) else type(exc).__name__
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    text = _SECRETS.sub(lambda m: m.group(1) + "=[redacted]", text)
    text = re.sub(r"postgres(ql)?://\S+", "[database]", text)
    return (f"{head}: {text}" if text and text != head else head)[:300]


def correlation(value):
    value = (value or "").strip()
    return value if _CORRELATION.match(value) else None


def _record(mp, component, phase, *, site, processor, interval_seconds, correlation_id=None,
            outcome=None, error=None, summary=None):
    payload = {"action": "record_automation_run", "component": component, "phase": phase,
               "provider": "woocommerce", "site_key": site, "actor": processor,
               "interval_seconds": interval_seconds}
    if correlation_id:
        payload["correlation_id"] = correlation_id
    if outcome:
        payload["outcome"] = outcome
    if error:
        payload["error"] = error
    if summary is not None:
        payload["summary"] = summary
    return _catalog_worker(mp, payload)


def run_catalog_requests(mp, erp, woo, *, site, limit=5, stale_minutes=15, interval_seconds=60,
                         correlation_id=None, processor="n8n/catalog-requests"):
    """One automatic run: creation, link, publication and editorial-check requests, then visibility.

    ``limit`` bounds the requests of each kind in one run. Returns a summary whose status is
    ``idle`` (nothing to do), ``ok`` (all settled) or ``attention`` (a request
    failed or is uncertain; MushroomProcess shows it on the page).
    """
    _record(mp, "catalog_requests", "started", site=site, processor=processor,
            interval_seconds=interval_seconds, correlation_id=correlation_id)
    try:
        catalog, classified = {"processed": [], "recovered": 0}, []
        for _ in range(MAX_PASSES):
            published = advance_publish_authorizations(mp, site=site, actor=processor)
            done = process_catalog_requests(mp, erp, woo, site=site, limit=limit - len(catalog["processed"]),
                                            stale_minutes=stale_minutes, actor=processor)
            tax = process_classifications(mp, erp, site=site, limit=limit, stale_minutes=stale_minutes, actor=processor)
            classified += tax["processed"]
            catalog["processed"] += done["processed"]
            catalog["recovered"] += done["recovered"]
            if not published or not (done["processed"] or tax["processed"] or tax["reads"]) or len(catalog["processed"]) >= limit:
                break
        visibility = process_visibility_requests(mp, woo, site=site, limit=limit, stale_minutes=stale_minutes,
                                                 actor=processor)
    except Exception as exc:
        error = sanitize_error(exc)
        try:
            _record(mp, "catalog_requests", "finished", site=site, processor=processor,
                    interval_seconds=interval_seconds, correlation_id=correlation_id, outcome="error", error=error)
        except Exception:
            pass  # MushroomProcess itself is unavailable; n8n records the failed execution.
        return {"status": "error", "error": error, "component": "catalog_requests"}
    # The dropdown's category list. The requests above are settled, so a failed read is only a warning.
    categories_error = None
    try:
        refresh_storefront_categories(mp, woo, site=site, actor=processor)
    except Exception as exc:
        categories_error = "WooCommerce categories were not refreshed: " + sanitize_error(exc)
    processed = catalog["processed"] + classified + visibility["processed"]
    unsettled = [row for row in processed if row.get("status") in UNSETTLED]
    status = "idle" if not processed and not (catalog["recovered"] or visibility["recovered"]) else (
        "attention" if unsettled else "ok")
    counts = {"processed": len(processed), "unsettled": len(unsettled),
              "recovered": catalog["recovered"] + visibility["recovered"]}
    _record(mp, "catalog_requests", "finished", site=site, processor=processor, interval_seconds=interval_seconds,
            correlation_id=correlation_id, outcome="attention" if unsettled else "ok",
            summary=dict(counts, request_ids=[row["request_id"] for row in processed][:25],
                         **({"warning": categories_error} if categories_error else {})))
    return {**({"warning": categories_error} if categories_error else {}), "status": status, "component": "catalog_requests", "processed": processed,
            "unsettled": counts["unsettled"], "recovered": counts["recovered"]}


def run_metadata_refresh(mp, erp, *, site, max_age_hours=12, stale_minutes=15, interval_seconds=300,
                         correlation_id=None, processor="n8n/catalog-metadata"):
    """Refresh ERPNext leaf Item Groups when requested or older than ``max_age_hours`` (read-only on ERPNext)."""
    _record(mp, "catalog_metadata", "started", site=site, processor=processor,
            interval_seconds=interval_seconds, correlation_id=correlation_id)
    claim = None
    try:
        claim = _catalog_worker(mp, {"action": "claim_metadata_refresh", "provider": "woocommerce", "site_key": site,
                                     "actor": processor, "max_age_hours": max_age_hours,
                                     "stale_minutes": stale_minutes})
        options, options_error = None, None
        if claim.get("tax_options_due", False):
            # Item Groups stay usable when only the classifications cannot be read (for example with an
            # older ERPNext app); the run then reports the reason.
            try:
                options = refresh_tax_options(mp, erp, site=site, actor=processor)
            except Exception as exc:
                options_error = "Tax classifications were not refreshed: " + sanitize_error(exc)
        if not claim.get("due"):
            backoff = bool(claim.get("backoff"))
            # A backoff run must not report the component healthy: the last refresh failed and
            # Item Groups stay stale until a retry succeeds, so the page keeps showing "failing".
            _record(mp, "catalog_metadata", "finished", site=site, processor=processor,
                    interval_seconds=interval_seconds, correlation_id=correlation_id,
                    outcome="error" if backoff else "attention" if options_error else "ok",
                    error=BACKOFF_ERROR if backoff else None,
                    summary=dict({"refreshed": False, "backoff": backoff, "tax_classifications": options},
                                 **({"warning": options_error} if options_error else {})))
            # "backoff": the last refresh failed and its bounded retry is not due yet.
            return {"status": "backoff" if claim.get("backoff") else "idle", "component": "catalog_metadata",
                    "refreshed": False, "backoff": bool(claim.get("backoff")), "tax_classifications": options,
                    "warning": options_error,
                    "observed_at": claim.get("observed_at")}
        result = refresh_item_groups(mp, erp, site=site, actor=processor)
        _catalog_worker(mp, {"action": "complete_metadata_refresh", "request_id": claim["request_id"],
                             "claim_token": claim["claim_token"], "snapshot_id": result["snapshot_id"]})
    except Exception as exc:
        error = sanitize_error(exc)
        try:
            if claim and claim.get("due"):
                _catalog_worker(mp, {"action": "fail_metadata_refresh", "request_id": claim["request_id"],
                                     "claim_token": claim["claim_token"], "error": error})
            _record(mp, "catalog_metadata", "finished", site=site, processor=processor,
                    interval_seconds=interval_seconds, correlation_id=correlation_id, outcome="error", error=error)
        except Exception:
            pass  # MushroomProcess itself is unavailable; n8n records the failed execution.
        return {"status": "error", "error": error, "component": "catalog_metadata"}
    summary = {"refreshed": True, "trigger": claim.get("trigger"), "group_count": result["group_count"],
               "snapshot_id": result["snapshot_id"], "tax_classifications": options}
    if options_error:
        summary["warning"] = options_error
    _record(mp, "catalog_metadata", "finished", site=site, processor=processor, interval_seconds=interval_seconds,
            correlation_id=correlation_id, outcome="attention" if options_error else "ok", summary=summary)
    return dict(summary, status="ok", component="catalog_metadata", request_id=str(claim["request_id"]))


def to_json(value):
    return json.dumps(value, sort_keys=True, default=str)
