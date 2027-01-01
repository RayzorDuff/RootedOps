import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ai_worker_observations as obs  # noqa: E402
import ai_worker_performance_evidence as perf  # noqa: E402

REF = "https://github.com/RayzorDuff/RootedOps/issues/299#issuecomment-1"
WORKER = {"worker_id": "ai-dank/opencode-native/big-pickle", "harness": "opencode-native",
          "model": "opencode/big-pickle", "provider": "opencode"}


def record(rid="obs-000001", outcome="success", source="worker_reported", verifier=None, **over):
    r = {"kind": perf.KIND, "schema_version": 1, "record_id": rid, "worker": dict(WORKER),
         "task_type": "code_change", "result_source": source, "outcome": outcome,
         "metrics": {k: "unknown" for k in perf.METRICS}, "recovery_events": [], "evidence_ref": REF,
         "observed_at": "2026-12-21T12:00:00Z"}
    if verifier:
        r["verifier"] = verifier
    r.update(over)
    return r


def intake(**over):
    d = {"kind": obs.INTAKE_KIND, "schema_version": 1, "source_system": "chatgpt", "source_ref": "chat-export:abc",
         "worker": dict(WORKER), "task_type": "code_change", "outcome": "success", "evidence_ref": REF,
         "observed_at": "2026-12-21T12:00:00Z"}
    d.update(over)
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="obs-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = obs.Store(self.tmp / "store")


class RetentionTests(Base):
    def test_a_single_observation_is_kept_immediately_even_though_it_cannot_classify(self):
        res = self.store.retain(record())
        self.assertEqual((res["status"], res["ledger"], res["classifiable"]), ("retained", "positive", False))
        summary = self.store.summary()
        cell = next(iter(summary["cells"].values()))
        self.assertEqual(cell["classification"]["classification"], "insufficient_evidence")
        self.assertEqual(summary["ledger_counts"]["positive"], 1)
        self.assertEqual(summary["chain_problems"], [])

    def test_positive_negative_and_other_outcomes_are_kept_in_separate_ledgers(self):
        for n, outcome in enumerate(("success", "failure", "abandoned", "partial", "unknown", "success")):
            self.store.retain(record(f"obs-00000{n}", outcome))
        counts = self.store.summary()["ledger_counts"]
        self.assertEqual((counts["positive"], counts["negative"], counts["other"], counts["incomplete"]), (2, 2, 2, 0))
        for name in ("positive", "negative", "other"):
            outcomes = {e["record"]["outcome"] for e in self.store.entries(name)}
            self.assertTrue(outcomes <= {"positive": {"success"}, "negative": {"failure", "abandoned"},
                                         "other": {"partial", "unknown"}}[name])

    def test_invalid_records_are_kept_as_incomplete_with_their_problems_and_never_classified(self):
        bad = record("obs-bad001", worker={**WORKER, "model": "unknown"}, evidence_ref="memory of a chat")
        res = self.store.retain(bad)
        self.assertEqual((res["status"], res["ledger"]), ("retained", "incomplete"))
        self.assertIn("worker_field_missing", res["contract_problems"])
        self.assertIn("evidence_ref_invalid", res["contract_problems"])
        self.assertEqual(self.store.summary()["cells"], {})
        self.assertEqual(self.store.retain({"kind": "other"})["ledger"], "incomplete")

    def test_five_verified_successes_classify_but_worker_reports_do_not_count(self):
        for n in range(5):
            self.store.retain(record(f"rep-00000{n}"))
        cell = next(iter(self.store.summary()["cells"].values()))
        self.assertEqual((cell["verified"], cell["worker_reported"]), (0, 5))
        self.assertEqual(cell["classification"]["classification"], "insufficient_evidence")
        for n in range(5):
            self.store.retain(record(f"ver-00000{n}", source="verified", verifier="operator:ray"))
        cell = next(iter(self.store.summary()["cells"].values()))
        self.assertEqual(cell["classification"]["classification"], "observed")
        self.assertEqual(cell["classification"]["verified_records"], 5)

    def test_a_worker_cannot_verify_itself(self):
        res = self.store.retain(record("self-0001", source="verified", verifier=WORKER["worker_id"]))
        self.assertEqual(res["ledger"], "incomplete")
        self.assertIn("verifier_missing", res["contract_problems"])

    def test_duplicates_are_idempotent_and_conflicting_reuse_is_refused_and_logged(self):
        self.assertEqual(self.store.retain(record())["status"], "retained")
        self.assertEqual(self.store.retain(record())["status"], "duplicate")
        res = self.store.retain(record(outcome="failure"))
        self.assertEqual(res["status"], "conflict")
        self.assertEqual(self.store.summary()["ledger_counts"]["negative"], 0)   # the original is untouched
        self.assertEqual(self.store.summary()["conflicts"], 1)
        self.assertEqual(self.store.entries("conflicts")[0]["rejected"]["outcome"], "failure")

    def test_credential_like_content_is_refused_and_not_stored(self):
        res = self.store.retain(record("leak-0001", evidence_ref=REF, note="Authorization: Bearer abc"))
        self.assertEqual((res["status"], res["reason"]), ("refused", "sensitive_content"))
        self.assertFalse(list(self.store.path.glob("*.jsonl")))

    def test_ledgers_are_private_append_only_and_tamper_evident(self):
        for n in range(3):
            self.store.retain(record(f"obs-00001{n}"))
        f = self.store.path / "positive.jsonl"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o700)
        self.assertEqual(self.store.verify(), [])
        lines = f.read_text().splitlines()
        tampered = json.loads(lines[1])
        tampered["record"]["outcome"] = "failure"
        f.write_text("\n".join([lines[0], json.dumps(tampered), lines[2]]) + "\n")
        self.assertEqual(self.store.verify()[0]["seq"], 1)
        f.write_text("\n".join([lines[0], lines[2]]) + "\n")                       # a deleted entry
        self.assertTrue(self.store.verify())


class IngestionTests(Base):
    def test_historical_intake_leaves_unmeasured_things_unknown(self):
        res = obs.ingest(self.store, [intake()])
        self.assertEqual(res[0]["status"], "retained")
        rec = self.store.entries(res[0]["ledger"])[0]
        self.assertEqual(rec["record"]["metrics"], {k: "unknown" for k in perf.METRICS})
        self.assertEqual(rec["record"]["result_source"], "worker_reported")
        self.assertEqual(rec["provenance"]["source_system"], "chatgpt")

    def test_unknown_identity_is_kept_but_quarantined_not_guessed(self):
        res = obs.ingest(self.store, [intake(worker={"harness": "codex"}, source_system="mac-ai",
                                              source_ref="mac-ai:note-7")])
        self.assertEqual(res[0]["ledger"], "incomplete")
        stored = self.store.entries("incomplete")[0]["record"]
        self.assertEqual(stored["worker"]["model"], "unknown")
        self.assertEqual(stored["worker"]["harness"], "codex")

    def test_a_claim_of_verification_needs_an_independent_named_verifier_and_method(self):
        claimed = intake(source_ref="a", claimed_result_source="verified")
        own = intake(source_ref="b", verification={"verifier": WORKER["worker_id"], "method": "tests"})
        nomethod = intake(source_ref="c", verification={"verifier": "operator:ray"})
        good = intake(source_ref="d", verification={"verifier": "operator:ray", "method": "reviewed diff and ran tests"})
        results = obs.ingest(self.store, [claimed, own, nomethod, good])
        sources = [self.store.find(r["record_id"])[1]["record"]["result_source"] for r in results]
        self.assertEqual(sources, ["worker_reported", "worker_reported", "worker_reported", "verified"])

    def test_bad_intake_is_rejected_individually_and_does_not_stop_the_batch(self):
        res = obs.ingest(self.store, [intake(source_system="telegram"), {"kind": "x"}, intake(source_ref="ok")])
        self.assertEqual([r["status"] for r in res], ["rejected", "rejected", "retained"])
        self.assertEqual(res[0]["reason"], "source_system_invalid")
        self.assertEqual(res[1]["reason"], "intake_invalid")

    def test_reingesting_the_same_history_adds_nothing(self):
        batch = [intake(source_ref=f"s{n}") for n in range(4)]
        first = obs.ingest(self.store, batch)
        second = obs.ingest(self.store, batch)
        self.assertEqual({r["status"] for r in first}, {"retained"})
        self.assertEqual({r["status"] for r in second}, {"duplicate"})
        self.assertEqual(sum(self.store.summary()["ledger_counts"].values()), 4)

    def test_omnigent_attempts_map_state_and_duration_but_the_completion_is_worker_reported(self):
        base = {"task_id": "t1", "attempt_id": "a1", "worker": dict(WORKER), "task_type": "code_change",
                "started_at": "2026-12-21T10:00:00Z", "finished_at": "2026-12-21T10:12:30Z", "evidence_ref": REF}
        items = [dict(base, state="completed"), dict(base, attempt_id="a2", state="failed"),
                 dict(base, attempt_id="a3", state="interrupted", recovery_events=["interrupted", "resume"]),
                 dict(base, attempt_id="a4", state="completed", started_at="nonsense",
                      verification={"verifier": "operator:ray", "method": "ran the acceptance tests"}),
                 dict(base, attempt_id="a5", state="strange")]
        res = obs.ingest(self.store, items, adapter=obs.adapt_omnigent_attempt)
        self.assertEqual([r["ledger"] for r in res], ["positive", "negative", "other", "positive", "other"])
        first = self.store.entries("positive")[0]["record"]
        self.assertEqual(first["metrics"]["duration_seconds"], 750)
        self.assertEqual(first["result_source"], "worker_reported")
        verified = self.store.entries("positive")[1]["record"]
        self.assertEqual((verified["result_source"], verified["metrics"]["duration_seconds"]),
                         ("verified", "unknown"))
        self.assertEqual(self.store.entries("other")[0]["record"]["recovery_events"], ["interrupted", "resume"])

    def test_cli_observe_ingest_verify_and_summary(self):
        script = str(ROOT / "scripts" / "ai_worker_observations.py")
        store = str(self.tmp / "cli-store")
        rec = self.tmp / "r.json"
        rec.write_text(json.dumps(record()))
        hist = self.tmp / "h.json"
        hist.write_text(json.dumps([intake(source_ref="h1"), intake(source_ref="h2", outcome="failure")]))

        def run(*a):
            return subprocess.run([sys.executable, script, "--store", store, *a], capture_output=True, text=True)

        self.assertEqual(run("observe", str(rec)).returncode, 0)
        self.assertEqual(run("observe", str(rec)).returncode, 0)                     # duplicate is fine
        self.assertEqual(run("ingest", str(hist)).returncode, 0)
        self.assertEqual(run("verify").returncode, 0)
        out = json.loads(run("summary").stdout)
        self.assertEqual((out["ledger_counts"]["positive"], out["ledger_counts"]["negative"]), (2, 1))
        rec.write_text(json.dumps(record(outcome="failure")))
        self.assertEqual(run("observe", str(rec)).returncode, 5)                     # conflict is refused


if __name__ == "__main__":
    unittest.main()
