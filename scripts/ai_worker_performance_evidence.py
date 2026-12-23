#!/usr/bin/env python3
"""Evidence-ingestion contract for historical worker performance (validation only; no scoring, no network).

A worker is never classified from one result. Records say what was done, by which model on which harness, and
whether the outcome was verified independently or only reported by the worker. Metrics that were not measured are
the string ``"unknown"``; they are never defaulted, averaged in, or inferred. Recovery events (handoff, resume,
reassignment, interruption) are first-class because they change what a result means.

``classify`` therefore returns ``insufficient_evidence`` unless a (task type, model, harness) cell holds enough
verified records, and it never mixes cells. Findings live in GitHub issues meanwhile: ``evidence_ref`` points at
the issue or at a digested private file; no private payload is stored in the record.
"""

import datetime as dt
import json
import re
import sys

KIND = "rootedops.worker_performance_record"
SCHEMA_VERSION = 1
MIN_VERIFIED = 5
TASK_TYPES = {"code_change", "code_review", "test_authoring", "documentation", "investigation", "refactor",
              "operations", "architecture", "requirements", "planning", "orchestration", "other"}
SOURCES = {"verified": "result checked by tests, review or an operator independent of the worker",
           "worker_reported": "result stated by the worker; not evidence of correctness"}
OUTCOMES = {"success", "partial", "failure", "abandoned", "unknown"}
RECOVERY_EVENTS = {"resume", "handoff_in", "handoff_out", "reassigned", "interrupted", "quota_stop", "recovered",
                   "approval_blocked"}
METRICS = ("duration_seconds", "tokens_total", "review_findings", "rework_cycles", "tests_passed_first_run")
REF = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+(?:#[\w-]+)?|sha256:[0-9a-f]{64}")
RECORD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{5,127}")


def validate_record(record):
    """Return a list of problems (empty = valid)."""
    p = []
    if not isinstance(record, dict) or record.get("kind") != KIND or record.get("schema_version") != SCHEMA_VERSION:
        return [{"code": "record_invalid", "detail": f"kind {KIND} schema {SCHEMA_VERSION} required"}]

    def bad(code, detail, **f):
        p.append({"code": code, "detail": detail, **f})

    if not RECORD_ID.fullmatch(str(record.get("record_id", ""))):
        bad("record_id_invalid", "a stable record_id (6-128 safe characters) is required")
    w = record.get("worker") or {}
    for key in ("worker_id", "harness", "model", "provider"):
        if not (isinstance(w.get(key), str) and w[key] and w[key] != "unknown"):
            bad("worker_field_missing", f"worker.{key} must be an exact known value, not a guess", field=key)
    if record.get("task_type") not in TASK_TYPES:
        bad("task_type_invalid", "task_type must be one of the defined types", allowed=sorted(TASK_TYPES))
    src = record.get("result_source")
    if src not in SOURCES:
        bad("result_source_invalid", "state whether the result was verified or worker_reported",
            allowed=sorted(SOURCES))
    elif src == "verified" and not (isinstance(record.get("verifier"), str) and record["verifier"]
                                   and record["verifier"] != w.get("worker_id")):
        bad("verifier_missing", "a verified result names a verifier other than the worker itself")
    if record.get("outcome") not in OUTCOMES:
        bad("outcome_invalid", "outcome must be success, partial, failure, abandoned or unknown")
    metrics = record.get("metrics")
    if not isinstance(metrics, dict) or set(metrics) != set(METRICS):
        bad("metrics_incomplete", "every metric is present; use \"unknown\" for what was not measured",
            required=list(METRICS))
    else:
        for k, v in metrics.items():
            if v != "unknown" and not (isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0):
                bad("metric_invalid", "a metric is a non-negative number or \"unknown\"", metric=k)
    events = record.get("recovery_events")
    if not isinstance(events, list) or any(e not in RECOVERY_EVENTS for e in events):
        bad("recovery_events_invalid", "recovery_events is a list drawn from the defined events (empty if none)",
            allowed=sorted(RECOVERY_EVENTS))
    if not (isinstance(record.get("evidence_ref"), str) and REF.fullmatch(record["evidence_ref"])):
        bad("evidence_ref_invalid", "evidence_ref is a GitHub issue/PR URL or a sha256 digest of a private file")
    try:
        when = dt.datetime.fromisoformat(str(record.get("observed_at")).replace("Z", "+00:00"))
        if when.tzinfo is None:
            raise ValueError
    except ValueError:
        bad("observed_at_invalid", "observed_at needs an ISO-8601 time with a zone")
    if "secret" in json.dumps(record).lower() or "api_key" in json.dumps(record).lower():
        bad("sensitive_content", "records carry no credentials or private payloads")
    return p


def cell_key(record):
    w = record["worker"]
    return (record["task_type"], w["model"], w["harness"])


def classify(records, *, task_type, model, harness, minimum=MIN_VERIFIED):
    """Summarize one (task type, model, harness) cell; never extrapolates across cells."""
    valid = [r for r in records if not validate_record(r)]
    cell = [r for r in valid if cell_key(r) == (task_type, model, harness)]
    verified = [r for r in cell if r["result_source"] == "verified" and r["outcome"] != "unknown"]
    out = {"cell": {"task_type": task_type, "model": model, "harness": harness}, "records": len(cell),
           "verified_records": len(verified), "worker_reported_records": len(cell) - len(verified),
           "excluded_invalid": len(records) - len(valid), "minimum_verified": minimum}
    if len(verified) < minimum:
        return dict(out, classification="insufficient_evidence",
                    reason=f"{len(verified)} verified result(s); at least {minimum} required in this exact cell")
    wins = sum(1 for r in verified if r["outcome"] == "success")
    recovered = sum(1 for r in verified if r["recovery_events"])
    known = [r["metrics"]["duration_seconds"] for r in verified if r["metrics"]["duration_seconds"] != "unknown"]
    return dict(out, classification="observed", success_rate=round(wins / len(verified), 3),
                verified_with_recovery_events=recovered, duration_seconds_known_count=len(known),
                note="descriptive only; it neither qualifies nor disqualifies a worker")


def main(argv=None):
    data = json.load(sys.stdin if not argv else open(argv[0]))
    records = data if isinstance(data, list) else [data]
    report = [{"record_id": r.get("record_id") if isinstance(r, dict) else None, "problems": validate_record(r)}
              for r in records]
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if not any(x["problems"] for x in report) else 5


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
