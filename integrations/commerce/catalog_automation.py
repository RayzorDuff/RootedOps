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
  WooCommerce write credentials).
* ``catalog_metadata`` refreshes ERPNext leaf Item Groups when an operator asked
  for it or the snapshot is older than ``max_age_hours`` (a read-only ERPNext
  credential; no WooCommerce credential).

Remote shutdown stays with stock publication readback and tax readiness with the
reviewed catalog tax reconciler; neither is claimed here.
"""
import json
import re

from catalog_mapping import (_catalog_worker, process_catalog_requests, process_visibility_requests,
                             refresh_item_groups)

COMPONENTS = ("catalog_requests", "catalog_metadata")
UNSETTLED = ("failed", "uncertain", "error")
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

    ``limit`` bounds each of the two passes. Returns a summary whose status is
    ``idle`` (nothing to do), ``ok`` (all settled) or ``attention`` (a request
    failed or is uncertain; MushroomProcess shows it on the page).
    """
    _record(mp, "catalog_requests", "started", site=site, processor=processor,
            interval_seconds=interval_seconds, correlation_id=correlation_id)
    try:
        catalog = process_catalog_requests(mp, erp, woo, site=site, limit=limit, stale_minutes=stale_minutes,
                                           actor=processor)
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
    processed = catalog["processed"] + visibility["processed"]
    unsettled = [row for row in processed if row.get("status") in UNSETTLED]
    status = "idle" if not processed and not (catalog["recovered"] or visibility["recovered"]) else (
        "attention" if unsettled else "ok")
    counts = {"processed": len(processed), "unsettled": len(unsettled),
              "recovered": catalog["recovered"] + visibility["recovered"]}
    _record(mp, "catalog_requests", "finished", site=site, processor=processor, interval_seconds=interval_seconds,
            correlation_id=correlation_id, outcome="attention" if unsettled else "ok",
            summary=dict(counts, request_ids=[row["request_id"] for row in processed][:25]))
    return {"status": status, "component": "catalog_requests", "processed": processed,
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
        if not claim.get("due"):
            backoff = bool(claim.get("backoff"))
            # A backoff run must not report the component healthy: the last refresh failed and
            # Item Groups stay stale until a retry succeeds, so the page keeps showing "failing".
            _record(mp, "catalog_metadata", "finished", site=site, processor=processor,
                    interval_seconds=interval_seconds, correlation_id=correlation_id,
                    outcome="error" if backoff else "ok",
                    error=BACKOFF_ERROR if backoff else None,
                    summary={"refreshed": False, "backoff": backoff})
            # "backoff": the last refresh failed and its bounded retry is not due yet.
            return {"status": "backoff" if claim.get("backoff") else "idle", "component": "catalog_metadata",
                    "refreshed": False, "backoff": bool(claim.get("backoff")),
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
               "snapshot_id": result["snapshot_id"]}
    _record(mp, "catalog_metadata", "finished", site=site, processor=processor, interval_seconds=interval_seconds,
            correlation_id=correlation_id, outcome="ok", summary=summary)
    return dict(summary, status="ok", component="catalog_metadata", request_id=str(claim["request_id"]))


def to_json(value):
    return json.dumps(value, sort_keys=True, default=str)
