"""#216 reconciliation keeps sessions, executions, assignments, credentials and admissions apart. Synthetic."""

import copy
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("reconcile_under_test", ROOT / "scripts/agentworks_reconcile.py")
rec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rec)


def assignment(name, state="active", session="default"):
    return {"id": name, "account": "ai-rooted", "state": state, "workspace": f"/w/{name}",
            "session_id": f"conv_{name}" if session == "default" else session, "expires_at": "2027-01-02T00:00:00Z"}


def report(*running, complete=True, admissions=()):
    return {"observation": {"processes": {"complete": complete, "executions": [
        {"account": "ai-rooted", "session_id": f"conv_{n}", "workspace": f"/w/{n}/Repo", "codex_key": None}
        for n in running]}}, "admissions": list(admissions), "telemetry_problems": []}


def codes(result, name=None):
    rows = result["findings"] if name is None else next(r for r in result["assignments"]
                                                        if r["assignment"] == name)["findings"]
    return sorted(f["code"] for f in rows)


class ReconcileTests(unittest.TestCase):
    def test_open_assignments_are_not_running_workers(self):
        listing = [assignment(f"a{i}") for i in range(15)]
        result = rec.reconcile(listing, [], report("a0"), {}, {"drained": True, "active": []})
        self.assertEqual((result["summary"]["open_assignments"], result["summary"]["open_assignments_executing"]),
                         (15, 1))
        self.assertEqual(codes(result, "a1"), ["idle_or_stopped"])
        self.assertEqual(result["summary"]["findings"]["conflict"], 0)
        self.assertIn("drained_store_with_executions", codes(result))

    def test_each_mismatch_is_named(self):
        listing = [assignment("gone"), assignment("stored"), assignment("new", session=None),
                   assignment("done", "revoked"), assignment("quiet", "expired"),
                   assignment("x", session="conv_same"), assignment("y", session="conv_same")]
        running = report("done", "manual", admissions=[{"id": "ghost", "state": "reserved"}])
        result = rec.reconcile(listing, [{"assignment": "done"}], running,
                               {"conv_gone": "not_found", "conv_stored": "archived"})
        self.assertEqual(codes(result, "gone"), ["session_gone_access_open"])
        self.assertEqual(codes(result, "stored"), ["archived_access_open", "idle_or_stopped"])
        self.assertEqual(codes(result, "new"), ["unbound"])
        self.assertEqual(codes(result, "done"), ["credential_outlives_assignment", "execution_outlives_access"])
        self.assertEqual(codes(result), ["admission_without_assignment", "session_bound_twice",
                                         "unattributed_execution"])
        self.assertNotIn("quiet", [r["assignment"] for r in result["assignments"]])

    def test_incomplete_evidence_is_unknown_and_inputs_are_not_changed(self):
        listing = [assignment("a")]
        before = copy.deepcopy(listing)
        for running in (report(complete=False), None):
            result = rec.reconcile(listing, [], running, None)
            self.assertEqual((result["assignments"][0]["execution"], result["assignments"][0]["native_session"]),
                             ("unknown", "unknown"))
            self.assertEqual(codes(result, "a"), ["execution_unknown"])
        self.assertEqual(listing, before)
        self.assertEqual(rec.reconcile(listing, [], None, None), rec.reconcile(listing, [], None, None))

    def test_only_a_404_means_not_found(self):
        class Stop(Exception):
            pass

        class API:
            def get(self, path):
                if "gone" in path:
                    raise Stop("GET x: HTTP 404; no fallback")
                if "denied" in path:
                    raise Stop("GET x: HTTP 401")
                return {"archived": "old" in path}

        self.assertEqual(rec.session_states(API(), ["gone", "denied", "old", "live"], Stop),
                         {"gone": "not_found", "old": "archived", "live": "present"})


if __name__ == "__main__":
    unittest.main()
