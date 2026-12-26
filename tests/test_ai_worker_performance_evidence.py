import copy
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ai_worker_performance_evidence",
                                              ROOT / "scripts" / "ai_worker_performance_evidence.py")
pe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pe)


def record(n=1, **over):
    r = {"kind": pe.KIND, "schema_version": 1, "record_id": f"rec-{n:04d}-abc",
         "worker": {"worker_id": "oc/groq-oss20", "harness": "opencode-native", "model": "groq/openai/gpt-oss-20b",
                    "provider": "groq"},
         "task_type": "code_change", "result_source": "verified", "verifier": "operator:review", "outcome": "success",
         "metrics": {k: "unknown" for k in pe.METRICS}, "recovery_events": [],
         "evidence_ref": "https://github.com/RayzorDuff/RootedOps/issues/299#issuecomment-1",
         "observed_at": "2026-12-21T10:00:00Z"}
    r.update(over)
    return r


class RecordTests(unittest.TestCase):
    def codes(self, r):
        return [p["code"] for p in pe.validate_record(r)]

    def test_a_complete_record_with_unknown_metrics_is_valid(self):
        self.assertEqual(pe.validate_record(record()), [])

    def test_guesses_and_gaps_are_rejected(self):
        r = record()
        r["worker"]["model"] = "unknown"
        self.assertIn("worker_field_missing", self.codes(r))
        self.assertIn("task_type_invalid", self.codes(record(task_type="vibes")))
        self.assertIn("result_source_invalid", self.codes(record(result_source=None)))
        self.assertIn("verifier_missing", self.codes(record(verifier="oc/groq-oss20")))  # self-verification
        self.assertIn("outcome_invalid", self.codes(record(outcome="great")))
        short = record()
        del short["metrics"]["tokens_total"]
        self.assertIn("metrics_incomplete", self.codes(short))
        self.assertIn("metric_invalid", self.codes(record(metrics={**record()["metrics"], "rework_cycles": -1})))
        self.assertIn("recovery_events_invalid", self.codes(record(recovery_events=["vibes"])))
        self.assertIn("evidence_ref_invalid", self.codes(record(evidence_ref="trust me")))
        self.assertIn("observed_at_invalid", self.codes(record(observed_at="yesterday")))
        self.assertIn("sensitive_content", self.codes(record(note="api_key=abc")))

    def test_worker_reported_results_need_no_verifier_but_never_count(self):
        r = record(result_source="worker_reported", verifier=None)
        self.assertEqual(pe.validate_record(r), [])


class ClassificationTests(unittest.TestCase):
    cell = dict(task_type="code_change", model="groq/openai/gpt-oss-20b", harness="opencode-native")

    def test_one_result_never_classifies_a_worker(self):
        out = pe.classify([record(1)], **self.cell)
        self.assertEqual(out["classification"], "insufficient_evidence")

    def test_worker_reported_and_unknown_outcomes_do_not_reach_the_minimum(self):
        recs = [record(i, result_source="worker_reported", verifier=None) for i in range(1, 8)]
        recs += [record(20 + i, outcome="unknown") for i in range(5)]
        out = pe.classify(recs, **self.cell)
        self.assertEqual((out["classification"], out["verified_records"]), ("insufficient_evidence", 0))
        self.assertEqual(out["worker_reported_records"], 12)

    def test_cells_are_not_mixed_and_invalid_records_are_excluded(self):
        other_task = [record(i, task_type="documentation") for i in range(10, 20)]
        other_model = []
        for i in range(30, 40):
            r = record(i)
            r["worker"] = dict(r["worker"], model="groq/openai/gpt-oss-120b")
            other_model.append(r)
        junk = [record(50, outcome="great")]
        verified = [record(i) for i in range(1, 6)]
        out = pe.classify(verified + other_task + other_model + junk, **self.cell)
        self.assertEqual((out["classification"], out["verified_records"], out["excluded_invalid"]),
                         ("observed", 5, 1))
        self.assertEqual(out["success_rate"], 1.0)
        self.assertIn("neither qualifies nor disqualifies", out["note"])

    def test_recovery_events_are_reported_not_hidden(self):
        recs = [record(i) for i in range(1, 6)]
        recs[0] = record(1, recovery_events=["handoff_in", "resume"], outcome="partial")
        out = pe.classify(recs, **self.cell)
        self.assertEqual(out["verified_with_recovery_events"], 1)
        self.assertAlmostEqual(out["success_rate"], 0.8)


if __name__ == "__main__":
    unittest.main()
