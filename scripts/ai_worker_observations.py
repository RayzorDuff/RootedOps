#!/usr/bin/env python3
"""Immediate, append-only retention and historical ingestion of individual worker observations.

``ai_worker_performance_evidence`` defines what a trustworthy performance record is and refuses to classify a
worker from too little evidence. This module makes sure the evidence is *kept* meanwhile:

* Every observation is retained the moment it is made, however few exist and however the cell would classify.
* Positive (``success``) and negative (``failure``, ``abandoned``) outcomes live in separate ledgers so neither can
  quietly dilute the other; ``partial`` and ``unknown`` outcomes and records that are valid but incomplete are kept
  in their own ledgers. Nothing is dropped, averaged, or rewritten.
* Ledgers are hash-chained and append-only. Re-ingesting an identical record is a no-op; a different record that
  reuses an identifier is refused and logged as a conflict, never overwritten.
* A record that fails the contract (unknown model, missing metric, no evidence reference) is still kept, in the
  ``incomplete`` ledger with its problems, and is never classified. Metrics that were not measured stay the string
  ``"unknown"``; nothing is inferred or defaulted.
* A worker's own completion report is never evidence of correctness: ``result_source`` is ``worker_reported`` unless
  a named verifier other than the worker supplied the check. Record bodies that look like credentials are refused
  and not stored.

Historical sources (ChatGPT, Mac-AI, GitHub, Omnigent) arrive through one intake document, ``rootedops.worker_
observation_intake``; ``adapt_omnigent_attempt`` maps an orchestrator attempt summary onto it. No network is used.
"""

import contextlib
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

_HERE = Path(__file__).resolve().parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


perf = sys.modules.get("ai_worker_performance_evidence") or _load("ai_worker_performance_evidence")

INTAKE_KIND = "rootedops.worker_observation_intake"
LEDGER_KIND = "rootedops.worker_observation_ledger_entry"
SCHEMA_VERSION = 1
SOURCE_SYSTEMS = ("chatgpt", "mac-ai", "github", "omnigent", "operator")
LEDGERS = ("positive", "negative", "other", "incomplete")
POSITIVE, NEGATIVE = {"success"}, {"failure", "abandoned"}
GENESIS = "0" * 64


class ObservationError(Exception):
    def __init__(self, code, detail, **facts):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.facts = code, detail, facts


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def ledger_for(record, problems):
    if problems:
        return "incomplete"
    outcome = record.get("outcome")
    return "positive" if outcome in POSITIVE else "negative" if outcome in NEGATIVE else "other"


class Store:
    """A private directory holding one hash-chained JSON-lines ledger per class of observation."""

    def __init__(self, path):
        self.path = Path(path)

    def _file(self, name):
        return self.path / f"{name}.jsonl"

    @contextlib.contextmanager
    def locked(self):
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.path, 0o700)
        with open(self.path / ".lock", "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def entries(self, name):
        f = self._file(name)
        if not f.exists():
            return []
        return [json.loads(line) for line in f.read_text().splitlines() if line.strip()]

    def verify(self):
        """Re-walk every chain. Returns problems (empty = intact)."""
        problems = []
        for name in (*LEDGERS, "conflicts"):
            prev = GENESIS
            for n, entry in enumerate(self.entries(name)):
                body = {k: v for k, v in entry.items() if k != "entry_digest"}
                if entry.get("prev") != prev or entry.get("entry_digest") != _digest(body) or entry.get("seq") != n:
                    problems.append({"ledger": name, "seq": n, "problem": "chain broken or entry altered"})
                    break
                prev = entry["entry_digest"]
        return problems

    def _append(self, name, payload):
        rows = self.entries(name)
        entry = {"kind": LEDGER_KIND, "schema_version": SCHEMA_VERSION, "ledger": name, "seq": len(rows),
                 "prev": rows[-1]["entry_digest"] if rows else GENESIS, "recorded_at": _now(), **payload}
        entry["entry_digest"] = _digest(entry)
        fd = os.open(self._file(name), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (json.dumps(entry, sort_keys=True) + "\n").encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        return entry

    def find(self, record_id):
        for name in LEDGERS:
            for entry in self.entries(name):
                if entry["record"].get("record_id") == record_id:
                    return name, entry
        return None, None

    def retain(self, record, *, provenance=None):
        """Keep one observation now. Returns ``{"status": retained|duplicate|conflict|refused, ...}``."""
        if not isinstance(record, dict):
            raise ObservationError("record_invalid", "an observation is a JSON object")
        text = json.dumps(record).lower()
        if any(marker in text for marker in ("secret", "api_key", "apikey", "password", "bearer ", "authorization")):
            return {"status": "refused", "reason": "sensitive_content",
                    "detail": "the record looks like it carries credentials or private payloads; nothing was stored"}
        record = dict(record)
        problems = perf.validate_record(record) if record.get("kind") == perf.KIND else \
            [{"code": "record_invalid", "detail": f"kind {perf.KIND} required"}]
        # A completion report by the worker itself can never count as verified.
        if record.get("result_source") == "verified" and record.get("verifier") == (record.get("worker") or {}).get("worker_id"):
            problems = [p for p in problems if p.get("code") != "verifier_missing"] + \
                [{"code": "verifier_missing", "detail": "a worker cannot verify its own result"}]
        record_id = str(record.get("record_id", ""))
        with self.locked():
            found, existing = self.find(record_id) if record_id else (None, None)
            if existing is not None:
                if _digest(existing["record"]) == _digest(record):
                    return {"status": "duplicate", "ledger": found, "record_id": record_id, "seq": existing["seq"]}
                self._append("conflicts", {"record_id": record_id, "kept_ledger": found, "kept_seq": existing["seq"],
                                           "kept_digest": _digest(existing["record"]), "rejected": record})
                return {"status": "conflict", "record_id": record_id,
                        "detail": "an observation with this record_id is already retained and differs; kept as is"}
            name = ledger_for(record, problems)
            payload = {"record": record, "record_digest": _digest(record), "provenance": provenance or {},
                       "contract_problems": problems}
            entry = self._append(name, payload)
        return {"status": "retained", "ledger": name, "record_id": record_id or None, "seq": entry["seq"],
                "classifiable": name != "incomplete" and record.get("result_source") == "verified",
                "contract_problems": [p["code"] for p in problems]}

    def records(self, ledgers=("positive", "negative", "other")):
        return [e["record"] for name in ledgers for e in self.entries(name)]

    def summary(self, *, minimum=perf.MIN_VERIFIED):
        counts = {name: len(self.entries(name)) for name in LEDGERS}
        cells = {}
        for name in ("positive", "negative", "other"):
            for e in self.entries(name):
                r = e["record"]
                key = "|".join(perf.cell_key(r))
                cell = cells.setdefault(key, {"task_type": r["task_type"], "model": r["worker"]["model"],
                                              "harness": r["worker"]["harness"], "positive": 0, "negative": 0,
                                              "other": 0, "verified": 0, "worker_reported": 0})
                cell[name] += 1
                cell["verified" if r["result_source"] == "verified" else "worker_reported"] += 1
        records = self.records()
        for key, cell in cells.items():
            cell["classification"] = perf.classify(records, task_type=cell["task_type"], model=cell["model"],
                                                   harness=cell["harness"], minimum=minimum)
        return {"ledger_counts": counts, "conflicts": len(self.entries("conflicts")), "cells": cells,
                "chain_problems": self.verify(),
                "note": "retention is unconditional; classification needs enough independently verified records "
                        "in one exact cell and is descriptive only"}


def _unknown_metrics(metrics):
    out = {k: "unknown" for k in perf.METRICS}
    for k, v in (metrics or {}).items():
        if k in out:
            out[k] = v
    return out


def from_intake(intake):
    """Map one intake document to ``(record, provenance)``. Missing facts stay missing; nothing is guessed."""
    if not isinstance(intake, dict) or intake.get("kind") != INTAKE_KIND or intake.get("schema_version") != SCHEMA_VERSION:
        raise ObservationError("intake_invalid", f"kind {INTAKE_KIND} schema {SCHEMA_VERSION} required")
    system = intake.get("source_system")
    if system not in SOURCE_SYSTEMS:
        raise ObservationError("source_system_invalid", "source_system must be one of the known systems",
                               allowed=list(SOURCE_SYSTEMS))
    source_ref = intake.get("source_ref")
    if not (isinstance(source_ref, str) and source_ref):
        raise ObservationError("source_ref_missing", "say where the evidence came from (URL, file digest or id)")
    worker = {k: (intake.get("worker") or {}).get(k, "unknown") for k in ("worker_id", "harness", "model", "provider")}
    verification = intake.get("verification")
    verified = bool(isinstance(verification, dict) and verification.get("verifier")
                    and verification.get("verifier") != worker["worker_id"] and verification.get("method"))
    record = {"kind": perf.KIND, "schema_version": perf.SCHEMA_VERSION,
              "record_id": intake.get("record_id") or f"{system}:{_digest([system, source_ref])[:20]}",
              "worker": worker, "task_type": intake.get("task_type") or "other",
              "result_source": "verified" if verified else "worker_reported",
              "outcome": intake.get("outcome") or "unknown", "metrics": _unknown_metrics(intake.get("metrics")),
              "recovery_events": list(intake.get("recovery_events") or []),
              "evidence_ref": intake.get("evidence_ref") or "", "observed_at": intake.get("observed_at") or ""}
    if verified:
        record["verifier"] = verification["verifier"]
    provenance = {"source_system": system, "source_ref": source_ref, "ingest_method": "intake",
                  "claimed_result_source": intake.get("claimed_result_source"),
                  "verification_method": verification.get("method") if verified else None,
                  "note": intake.get("note")}
    return record, provenance


def adapt_omnigent_attempt(summary):
    """Intake document from an orchestrator attempt summary.

    ``summary`` keys: task_id, attempt_id, worker {worker_id, harness, model, provider}, state, task_type, started_at,
    finished_at, evidence_ref, recovery_events, and optional verification {verifier, method}. The completion state is
    the worker's claim: without ``verification`` the observation is ``worker_reported``.
    """
    state = summary.get("state")
    outcome = {"completed": "success", "verified": "success", "failed": "failure", "abandoned": "abandoned",
               "interrupted": "partial", "cancelled": "abandoned"}.get(state, "unknown")
    duration = "unknown"
    try:
        start = dt.datetime.fromisoformat(str(summary.get("started_at")).replace("Z", "+00:00"))
        end = dt.datetime.fromisoformat(str(summary.get("finished_at")).replace("Z", "+00:00"))
        if end >= start:
            duration = int((end - start).total_seconds())
    except ValueError:
        pass
    return {"kind": INTAKE_KIND, "schema_version": SCHEMA_VERSION, "source_system": "omnigent",
            "source_ref": f"omnigent:{summary.get('task_id')}:{summary.get('attempt_id')}",
            "worker": summary.get("worker") or {}, "task_type": summary.get("task_type") or "other",
            "outcome": outcome, "metrics": {"duration_seconds": duration},
            "recovery_events": summary.get("recovery_events") or [], "evidence_ref": summary.get("evidence_ref") or "",
            "observed_at": summary.get("finished_at") or "", "claimed_result_source": "worker_reported",
            "verification": summary.get("verification"), "note": f"orchestrator attempt state {state!r}"}


def ingest(store, intakes, *, adapter=None):
    """Retain every intake document; a failure on one never stops the rest. Returns per-item results."""
    results = []
    for n, item in enumerate(intakes):
        try:
            record, provenance = from_intake(adapter(item) if adapter else item)
            result = store.retain(record, provenance=provenance)
        except ObservationError as exc:
            result = {"status": "rejected", "reason": exc.code, "detail": exc.detail}
        results.append({"index": n, **result})
    return results


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--store", required=True, help="private directory for the ledgers (outside Git)")
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("observe", help="retain one performance record immediately (JSON file or - for stdin)")
    o.add_argument("file")
    i = sub.add_parser("ingest", help="retain historical evidence from intake documents (JSON list or object)")
    i.add_argument("file")
    i.add_argument("--omnigent-attempts", action="store_true", help="the input is orchestrator attempt summaries")
    sub.add_parser("verify")
    sub.add_parser("summary")
    args = p.parse_args(argv)
    store = Store(args.store)

    def load(name):
        return json.load(sys.stdin if name == "-" else open(name))

    if args.cmd == "observe":
        out = store.retain(load(args.file), provenance={"source_system": "operator", "ingest_method": "observe"})
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0 if out["status"] in ("retained", "duplicate") else 5
    if args.cmd == "ingest":
        data = load(args.file)
        items = data if isinstance(data, list) else [data]
        out = ingest(store, items, adapter=adapt_omnigent_attempt if args.omnigent_attempts else None)
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0 if all(r["status"] in ("retained", "duplicate") for r in out) else 5
    if args.cmd == "verify":
        problems = store.verify()
        print(json.dumps({"ok": not problems, "problems": problems}, indent=2))
        return 0 if not problems else 1
    print(json.dumps(store.summary(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
