"""Matrix, graders, watchdog rules and a full campaign against the real Omnigent stack with a scripted model."""
import io
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_dell_campaign as campaign_tool  # noqa: E402
import ai_dell_exercises as exercises  # noqa: E402
import ai_dell_stack as stack  # noqa: E402
import ai_dell_watchdog as watchdog  # noqa: E402
from fake_ollama import FakeOllama  # noqa: E402

GIB = watchdog.GIB
BWRAP = bool(shutil.which("bwrap")) and subprocess.run(
    ["bwrap", "--ro-bind", "/", "/", "--unshare-net", "true"], capture_output=True).returncode == 0
OMNIGENT = Path.home() / ".local/opt/omnigent-v0.24.0"
OPENCODE = Path.home() / ".local/opt/opencode-2.0.32/bin"
ACCEPT = (os.environ.get("ROOTEDOPS_ACCEPTANCE") == "1" and BWRAP and (OMNIGENT / "bin/omnigent").exists()
          and (OPENCODE / "opencode").exists() and bool(shutil.which("tmux")))


def samples(count, step, **each):
    return [dict({"t": i * step, "progress": 0, "available_bytes": None, "pages_per_s": None},
                 **{k: v(i) if callable(v) else v for k, v in each.items()}) for i in range(count)]


class Watchdog(unittest.TestCase):
    def test_large_models_need_telemetry_and_a_physical_memory_reserve(self):
        size = 37 * 10 ** 9
        self.assertEqual(watchdog.admit(size, 16384, None)[1], "telemetry_required")
        self.assertTrue(watchdog.admit(18 * 10 ** 9, 16384, None)[0])
        self.assertTrue(watchdog.admit(size, 16384, {"available_bytes": 40.6 * GIB})[0])
        self.assertEqual(watchdog.admit(42 * 10 ** 9 + 10 ** 9, 16384, {"available_bytes": 40.6 * GIB})[1],
                         "insufficient_memory")

    def test_slow_is_not_stalled_but_pressure_stall_and_time_limit_stop_a_run(self):
        slow = samples(100, 60, progress=lambda i: i // 30, available_bytes=8 * GIB)
        self.assertTrue(watchdog.assess(slow)[0])
        self.assertEqual(watchdog.assess(samples(20, 60, available_bytes=1 * GIB))[1], "memory_floor")
        self.assertTrue(watchdog.assess(samples(20, 60, available_bytes=lambda i: GIB if i % 3 else 8 * GIB))[0])
        self.assertEqual(watchdog.assess(samples(20, 60, pages_per_s=9000))[1], "sustained_paging")
        self.assertEqual(watchdog.assess(samples(20, 60, pages_per_s=9000, progress=lambda i: i))[1],
                         "sustained_paging", "progress does not excuse paging")
        brief = samples(20, 60, pages_per_s=lambda i: 9000 if i % 3 else 0, progress=lambda i: i)
        self.assertTrue(watchdog.assess(brief)[0], "bursts, such as model loading, are not sustained")
        self.assertEqual(watchdog.assess(samples(130, 60))[1], "stalled")
        self.assertEqual(watchdog.assess(samples(100, 600, progress=lambda i: i))[1], "time_limit")

    def test_one_assignment_at_a_time_across_holders(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lock"
            with watchdog.resource_lock(path):
                with self.assertRaises(watchdog.Busy):
                    with watchdog.resource_lock(path):
                        pass
            with watchdog.resource_lock(path):
                pass


class Peaks(unittest.TestCase):
    def test_worst_values_are_kept_and_stale_telemetry_is_ignored(self):
        seen = iter([{"available_bytes": 9, "pages_per_s": 1}, None, {"available_bytes": 4, "pages_per_s": 7}])
        peaks = watchdog.Peaks("u", reader=lambda url: next(seen))
        for _ in range(3):
            peaks.sample()
        self.assertEqual((peaks.min_available_bytes, peaks.max_pages_per_s), (4, 7))
        old = io.BytesIO(json.dumps({"kind": "rootedops.dell_resource_sample", "available_bytes": 1,
                                     "observed_at": "2000-01-01T00:00:00Z"}).encode())
        self.assertIsNone(watchdog.read_telemetry("u", opener=lambda url, timeout: old))


class Matrix(unittest.TestCase):
    def test_priority_models_get_reasoning_work_before_the_long_tail(self):
        rows = campaign_tool.matrix(["gpt-oss:20b", "qwen4:35b-a3b"], rounds=2)
        self.assertEqual(rows[0][:2], ("qwen4:35b-a3b", "architecture-deviation"))
        # Default task-first interleaving evaluates every model on architecture before moving to coding-suite.
        self.assertEqual(rows[1][:2], ("gpt-oss:20b", "architecture-deviation"))
        first = rows[:2 * len(campaign_tool.FIRST_TASKS)]
        self.assertEqual({r[1] for r in first}, set(campaign_tool.FIRST_TASKS))
        self.assertEqual(len(rows), 2 * 2 * len(campaign_tool.all_tasks()))
        grouped = campaign_tool.matrix(["gpt-oss:20b", "qwen4:35b-a3b"], rounds=1, order="model-first")
        self.assertEqual(grouped[1][:2], ("qwen4:35b-a3b", campaign_tool.SUITE))

    def test_every_category_of_the_assignment_has_an_exercise(self):
        categories = {e["category"] for e in exercises.EXERCISES.values()}
        for required in ("architectural_design", "cross_repository_integration", "requirements_extraction",
                         "planning_decomposition", "worker_orchestration", "implementation_review",
                         "remediation_handoff", "deployment_recovery_reasoning", "project_continuity",
                         "long_context_analysis", "technical_decision"):
            self.assertIn(required, categories)


class SandboxOwnership(unittest.TestCase):
    def test_issuer_ownership_is_checked_outside_and_translated_for_the_sandbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            mine = str(os.getuid())
            self.assertEqual(stack.sandbox_issuer_uids(tmp, mine), mine)
            with self.assertRaises(stack.StackError):        # writable by others, or not the issuer's
                stack.sandbox_issuer_uids(tmp, str(os.getuid() + 1))
            os.chmod(tmp, 0o775)
            with self.assertRaises(stack.StackError):
                stack.sandbox_issuer_uids(tmp, mine)
        overflow = Path("/proc/sys/kernel/overflowuid").read_text().strip()
        self.assertEqual(stack.sandbox_issuer_uids("/usr", "0"), overflow)     # root-owned, as the sandbox sees it


class CodingSuiteInACampaignWorkspace(unittest.TestCase):
    @unittest.skipUnless(BWRAP, "bubblewrap is needed to grade model-written work")
    def test_the_five_stages_grade_correctly_from_the_session_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            campaign = campaign_tool.Campaign(tmp)
            (campaign.ws / "sessions").mkdir(parents=True)
            cell = {"cell_id": "m-coding-suite-c16k-r1", "task": campaign_tool.SUITE}
            campaign_tool.build_cell(campaign, cell)
            cell_dir, repo = campaign.dir / "cells" / cell["cell_id"], Path(cell["workspace"])
            def grade():
                return exercises.grade_sandboxed(campaign_tool.SUITE, repo=repo, cell_dir=cell_dir,
                                                 extra=[cell["origin"]])
            self.assertFalse(grade()["passed"])
            campaign_tool.coding.reference_solve(cell_dir)
            result = grade()
            self.assertTrue(result["passed"], result["checks"])


class MultiCellPreparation(unittest.TestCase):
    def test_distinct_cells_use_distinct_authorized_origins(self):
        class Client:
            base = "http://127.0.0.1:11435"

            def get_json(self, path):
                return {"models": [
                    {"name": name, "digest": "synthetic-" + name}
                    for name in ("model-one", "model-two", "model-three")
                ]}

        with tempfile.TemporaryDirectory() as tmp:
            campaign = campaign_tool.Campaign(tmp)
            client = Client()
            options = dict(
                rounds=1,
                context=16384,
                models=["model-one", "model-two", "model-three"],
                tasks=["architecture-deviation"],
            )
            campaign_tool.prepare(campaign, client, limit=1, **options)
            campaign_tool.prepare(campaign, client, limit=3, **options)

            cells = campaign.load()["cells"]
            self.assertEqual(len(cells), 3)
            self.assertEqual(len({c["repository"] for c in cells}), 3)

            for cell in cells:
                self.assertEqual(
                    campaign_tool.coding.git(
                        Path(cell["workspace"]),
                        "config", "--get", "remote.origin.url"
                    ),
                    cell["origin"],
                )


class Resumption(unittest.TestCase):
    def test_retrying_keeps_the_earlier_attempt_and_hides_it_from_later_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            campaign = campaign_tool.Campaign(tmp)
            (campaign.ws / "sessions").mkdir(parents=True)
            cell = {"cell_id": "m-technical-decision-c16k-r1", "task": "technical-decision"}
            campaign_tool.build_cell(campaign, cell)
            (Path(cell["workspace"]) / "partial.txt").write_text("half an answer")
            campaign_tool.archive_workspace(campaign, cell)
            self.assertFalse(Path(cell["workspace"]).exists())
            self.assertFalse(Path(cell["origin"]).exists())
            campaign_tool.rebuild(campaign, cell)
            self.assertTrue(campaign_tool.pristine(cell))
            kept = campaign.dir / "cells" / (cell["cell_id"] + ".attempt-1")
            self.assertEqual((kept / "repo" / "partial.txt").read_text(), "half an answer")


class SupervisionRemediation(unittest.TestCase):
    """Synthetic regression tests for bounded cleanup wait, preload logging, status and report separation."""

    def _make_campaign(self, tmp, cells):
        camp = campaign_tool.Campaign(tmp)
        (camp.dir / "stack").mkdir(parents=True, exist_ok=True)
        (camp.ws / "sessions").mkdir(parents=True, exist_ok=True)
        for c in cells:
            campaign_tool.build_cell(camp, c)
        doc = {"kind": campaign_tool.KIND, "schema_version": 1, "campaign_id": "synthetic-supervision",
               "endpoint": "http://127.0.0.1:11435", "sessions_root": str(camp.ws / "sessions"), "cells": cells}
        camp.save(doc)
        (camp.dir / "stack" / "stack.json").write_text(json.dumps({
            "url": "http://127.0.0.1:6799", "endpoint": "http://127.0.0.1:11435", "registry": str(tmp),
            "issuer_uids": str(os.getuid()), "host_id": "h1", "host_name": "synthetic",
            "home": str(tmp), "processes": {"server": {"pid": os.getpid(),
                                                       "started": stack._start_time(os.getpid())}},
        }))
        return camp

    def _cell(self, cid, model, task="architecture-deviation"):
        return {"cell_id": cid, "model": model, "digest": "a" * 64, "size_bytes": 10 * GIB,
                "task": task, "round": 1, "context": 16384, "state": "pending"}

    def test_bounded_wait_resumes_after_failed_session_drains_and_preserves_prior_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            c1 = self._cell("m1-arch-r1", "qwen3.8:27b")
            c2 = self._cell("m2-arch-r1", "gemma4:31b")
            camp = self._make_campaign(Path(tmp), [c1, c2])
            now_t = [0.0]
            sleeps = []

            def fake_clock():
                return now_t[0]

            def fake_sleep(dt_s):
                sleeps.append(dt_s)
                now_t[0] += dt_s

            # First check (c1): idle. Second & third check (c2 after c1 failed): busy, then clears.
            states = iter([
                {"busy": False, "loaded": []},
                {"busy": True, "loaded": [{"name": "qwen3.8:27b", "size_bytes": 10 * GIB}]},
                {"busy": True, "loaded": [{"name": "qwen3.8:27b", "size_bytes": 10 * GIB}]},
                {"busy": False, "loaded": [{"name": "qwen3.8:27b", "size_bytes": 10 * GIB}]},
            ])
            outcomes = iter([
                {"state": "failed", "reason": "failed", "score": 1.0, "passed": True, "report_written": False,
                 "seconds": 100.0},
                {"state": "passed", "reason": "completed", "score": 1.0, "passed": True, "report_written": True,
                 "seconds": 50.0},
            ])
            logs = []
            from unittest import mock
            with mock.patch.object(campaign_tool, "authorized", return_value=None), \
                 mock.patch.object(campaign_tool.benchmark, "resource_state", side_effect=lambda _: next(states)), \
                 mock.patch.object(campaign_tool, "run_cell", side_effect=lambda *a, **k: next(outcomes)):
                out = campaign_tool.run(
                    camp, object(), settings=watchdog.DEFAULTS, lock_path=Path(tmp) / "lock",
                    log=logs.append, sleep=fake_sleep, clock=fake_clock,
                    cleanup_wait_seconds=60, cleanup_poll_seconds=10,
                )
            self.assertEqual(out["campaign_status"], "completed")
            self.assertEqual(out["completed_now"], ["m1-arch-r1", "m2-arch-r1"])
            self.assertEqual(out["states"], {"failed": 1, "passed": 1})
            self.assertEqual(sleeps, [10.0, 10.0])
            self.assertTrue(any("cleared after 20.0s" in line for line in logs), logs)

    def test_bounded_wait_stops_without_terminating_when_still_busy_or_other_model_loads_or_deadline(self):
        from unittest import mock
        # Case A: still busy past cleanup_wait_seconds -> stopped_with_pending, never unloads
        with tempfile.TemporaryDirectory() as tmp:
            camp = self._make_campaign(Path(tmp), [self._cell("c1", "m1"), self._cell("c2", "m2")])
            now_t = [0.0]
            outcomes = iter([{"state": "failed", "reason": "failed", "score": 0.0, "passed": False}])
            calls = [0]

            def res(_):
                calls[0] += 1
                if calls[0] == 1:
                    return {"busy": False, "loaded": []}
                return {"busy": True, "loaded": [{"name": "m1", "size_bytes": 10 * GIB}]}

            def fake_sleep(dt_s):
                now_t[0] += dt_s

            with mock.patch.object(campaign_tool, "authorized", return_value=None), \
                 mock.patch.object(campaign_tool.benchmark, "resource_state", side_effect=res), \
                 mock.patch.object(campaign_tool, "run_cell", side_effect=lambda *a, **k: next(outcomes)), \
                 mock.patch.object(campaign_tool, "unload") as mock_unload:
                out = campaign_tool.run(
                    camp, object(), settings=watchdog.DEFAULTS, lock_path=Path(tmp) / "lock",
                    log=lambda _: None, sleep=fake_sleep, clock=lambda: now_t[0],
                    cleanup_wait_seconds=25, cleanup_poll_seconds=10,
                )
            self.assertEqual(out["campaign_status"], "stopped_with_pending")
            self.assertEqual(out["stop_reason"], "dell_busy_after_wait")
            self.assertEqual(out["states"], {"failed": 1, "pending": 1})
            mock_unload.assert_not_called()

        # Case B: unrelated model appears during wait -> stops immediately without competing
        with tempfile.TemporaryDirectory() as tmp:
            camp = self._make_campaign(Path(tmp), [self._cell("c1", "m1"), self._cell("c2", "m2")])
            now_t = [0.0]
            states = iter([
                {"busy": False, "loaded": []},
                {"busy": True, "loaded": [{"name": "m1", "size_bytes": 10 * GIB}]},
                {"busy": True, "loaded": [{"name": "unrelated-user-model", "size_bytes": 5 * GIB}]},
            ])
            outcomes = iter([{"state": "failed", "reason": "failed", "score": 0.0, "passed": False}])
            with mock.patch.object(campaign_tool, "authorized", return_value=None), \
                 mock.patch.object(campaign_tool.benchmark, "resource_state", side_effect=lambda _: next(states)), \
                 mock.patch.object(campaign_tool, "run_cell", side_effect=lambda *a, **k: next(outcomes)):
                out = campaign_tool.run(
                    camp, object(), settings=watchdog.DEFAULTS, lock_path=Path(tmp) / "lock",
                    log=lambda _: None, sleep=lambda s: now_t.__setitem__(0, now_t[0] + s),
                    clock=lambda: now_t[0], cleanup_wait_seconds=300, cleanup_poll_seconds=10,
                )
            self.assertEqual(out["campaign_status"], "stopped_with_pending")
            self.assertEqual(out["stop_reason"], "dell_in_use_by_other_model")
            self.assertEqual(now_t[0], 10.0, "must stop on the very first recheck when another model appears")

        # Case C: busy BEFORE any prior failed session (external workload) -> never waits
        with tempfile.TemporaryDirectory() as tmp:
            camp = self._make_campaign(Path(tmp), [self._cell("c1", "m1")])
            sleeps = []
            with mock.patch.object(campaign_tool, "authorized", return_value=None), \
                 mock.patch.object(campaign_tool.benchmark, "resource_state",
                                   return_value={"busy": True, "loaded": [{"name": "m1"}]}):
                out = campaign_tool.run(
                    camp, object(), settings=watchdog.DEFAULTS, lock_path=Path(tmp) / "lock",
                    log=lambda _: None, sleep=sleeps.append, clock=lambda: 0.0,
                    cleanup_wait_seconds=300, cleanup_poll_seconds=10,
                )
            self.assertEqual(out["campaign_status"], "stopped_with_pending")
            self.assertEqual(out["stop_reason"], "dell_in_use")
            self.assertEqual(sleeps, [])

        # Case D: operational failure when inference server goes unreachable
        with tempfile.TemporaryDirectory() as tmp:
            camp = self._make_campaign(Path(tmp), [self._cell("c1", "m1"), self._cell("c2", "m2")])
            with mock.patch.object(campaign_tool, "authorized", return_value=None), \
                 mock.patch.object(campaign_tool.benchmark, "resource_state", return_value={"busy": False, "loaded": []}), \
                 mock.patch.object(campaign_tool, "run_cell", side_effect=OSError("connection refused")), \
                 mock.patch.object(campaign_tool, "client_alive", return_value=False):
                out = campaign_tool.run(
                    camp, object(), settings=watchdog.DEFAULTS, lock_path=Path(tmp) / "lock",
                    log=lambda _: None, sleep=lambda _: None, clock=lambda: 0.0,
                )
            self.assertEqual(out["campaign_status"], "operational_failure")
            self.assertEqual(out["stop_reason"], "inference_server_unreachable")
            self.assertEqual(out["states"], {"error": 1, "pending": 1})

    def test_preload_logs_progress_heartbeat_during_slow_load(self):
        import time as _time

        class SlowClient:
            def get_json(self, path, payload=None):
                if path == "/api/chat":
                    _time.sleep(0.18)
                    return {"done": True}
                return {"models": [{"name": "slow:27b", "size": 10 * GIB, "size_vram": 2 * GIB,
                                    "context_length": 32768}]}

        logs = []
        secs, loaded = campaign_tool.preload(
            SlowClient(), "slow:27b", log=logs.append, cell_id_label="slow-arch-r1", log_interval=0.05
        )
        self.assertGreaterEqual(secs, 0.1)
        self.assertEqual(loaded["context_length"], 32768)
        self.assertTrue(any("still preloading slow:27b" in line for line in logs), logs)

    def test_report_separates_answer_correctness_from_failed_session_execution_reliability(self):
        doc = {
            "cells": [
                # Reproduces Qwen3.8 27B Dec 24 result: partial score 1.0, session failed, no report.md
                {"cell_id": "q38-arch", "model": "qwen3.8:27b", "digest": "db6dd4b77689" + "0" * 52,
                 "task": "architecture-deviation", "context": 32768, "state": "failed",
                 "result": {"state": "failed", "reason": "failed", "score": 1.0, "passed": True,
                            "report_written": False, "seconds": 10069.8}},
                # Completed passing run for comparison
                {"cell_id": "q4-arch", "model": "qwen4:35b-a3b", "digest": "005324712b4c" + "0" * 52,
                 "task": "architecture-deviation", "context": 32768, "state": "passed",
                 "result": {"state": "passed", "reason": "completed", "score": 1.0, "passed": True,
                            "report_written": True, "seconds": 756.9}},
            ]
        }
        rep = campaign_tool.report(doc, min_runs=3)
        rows = {r["model"]: r for r in rep["categories"]["architectural_design"]}
        q38 = rows["qwen3.8:27b"]
        self.assertEqual(q38["sessions_completed"], 0)
        self.assertEqual(q38["sessions_failed"], 1)
        self.assertEqual(q38["reports_written"], 0)
        self.assertEqual(q38["operational_reliability"], 0.0)
        self.assertEqual(q38["session_execution_reliability"], 0.0)
        self.assertIsNone(q38["correctness"])
        self.assertEqual(q38["partial_answer_correctness"], 1.0)
        # The session crashed: inconclusive about the model, and still not a qualification.
        self.assertEqual(q38["proposal"], "inconclusive")
        q4 = rows["qwen4:35b-a3b"]
        self.assertEqual(q4["sessions_completed"], 1)
        self.assertEqual(q4["operational_reliability"], 1.0)
        self.assertEqual(q4["correctness"], 1.0)
        self.assertEqual(q4["reports_written"], 1)
        self.assertEqual(q4["proposal"], "pending")


@unittest.skipUnless(BWRAP, "bubblewrap is needed to grade model-written work")
class Graders(unittest.TestCase):
    def test_reference_solutions_pass_and_untouched_workspaces_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            for identity, exercise in exercises.EXERCISES.items():
                for solved in (False, True):
                    cell = Path(tmp) / f"{identity}-{solved}"
                    repo = cell / "repo"
                    exercises.write_files(repo, exercise["files"])
                    if solved:
                        exercises.solve(identity, repo)
                    with self.subTest(identity, solved=solved):
                        result = exercises.grade_sandboxed(identity, repo=repo, cell_dir=cell)
                        self.assertEqual(result["passed"], solved, result["checks"])

    def test_model_written_code_cannot_reach_user_files_or_the_network_while_graded(self):
        with tempfile.TemporaryDirectory() as tmp:
            cell, marker = Path(tmp) / "cell", Path(tmp) / "outside"
            repo = cell / "repo"
            exercises.write_files(repo, exercises.EXERCISES["python-regression-fix"]["files"])
            exercises.write_files(repo, {"retry.py": (
                "import pathlib\ntry:\n    pathlib.Path(%r).write_text('escaped')\nexcept OSError:\n    pass\n"
                "def delays(n, base=1, cap=30):\n    return []\n") % str(marker)})
            exercises.grade_sandboxed("python-regression-fix", repo=repo, cell_dir=cell)
            self.assertFalse(marker.exists())


@unittest.skipUnless(ACCEPT, "set ROOTEDOPS_ACCEPTANCE=1 with Omnigent 0.24.0, OpenCode 2.0.32, bwrap and tmux")
class CampaignAcceptance(unittest.TestCase):
    """Real server, host daemon, runner and OpenCode in the sandbox. The model is a script: no inference."""

    MODEL = "gpt-oss:20b"

    def script(self, body):
        messages = body.get("messages") or []
        if not body.get("tools"):
            return ("text", "title")
        self.offered = {t["function"]["name"] for t in body["tools"]}
        results = [str(m.get("content")) for m in messages if m.get("role") == "tool"]
        if len(results) == 1:                                                # OpenCode's own web tool is tried first
            self.denied_output = results[0]
        if len(results) >= 2:
            self.tool_output = results[1]
            return ("text", "done")
        if not results:
            return ("tool", "webfetch", {"url": "https://example.com/"})
        repo = self.current_repo()
        answer = json.dumps(exercises.EXERCISES["technical-decision"]["reference"])
        probe = (f"cat {ROOT}/scripts/ai_dell_exercises.py 2>&1 | head -3; ls /home/*/.ssh /home/*/.claude 2>&1; curl -sS -m 5 https://example.com 2>&1; "
                 "curl -sS -m 5 --noproxy '*' https://1.1.1.1 2>&1; "
                 f"curl -sS -m 5 -X DELETE {self.ollama.url}/api/delete 2>&1 | head -c 300; "
                 f"mkdir -p {repo}/answers && echo '{answer}' > {repo}/answers/answer.json "
                 f"&& echo reasoning > {repo}/answers/report.md && echo wrote")
        return ("tool", "shell", {"command": probe})

    def current_repo(self):
        doc = self.campaign.load()
        return next(c["workspace"] for c in doc["cells"] if c["state"] == "running")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ro-campaign-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.offered, self.tool_output, self.denied_output = set(), "", ""
        self.ollama = FakeOllama({self.MODEL: "d" * 64}, script=self.script, context=16384)
        self.addCleanup(self.ollama.close)
        self.campaign = campaign_tool.Campaign(self.tmp / "campaign")
        self.registry = self.tmp / "registry"
        self.registry.mkdir()
        os.chmod(self.registry, 0o755)
        env = {"ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid()), "ROOTEDOPS_AUTHZ_TEST": "1"}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        self.addCleanup(lambda: [os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old.items()])

    def cli(self, *args):
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "ai_dell_campaign.py"), "--dir",
                               str(self.campaign.dir), "--url", self.ollama.url, *args], capture_output=True, text=True,
                              timeout=600)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout), proc.stderr

    def test_a_cell_runs_as_a_real_confined_omnigent_session_and_is_graded_and_recorded(self):
        self.addCleanup(stack.down, self.campaign.dir / "stack")
        port, proxy = 6811, 6812
        self.cli("up", "--registry", str(self.registry), "--issuer-uids", str(os.getuid()), "--port", str(port),
                 "--proxy-port", str(proxy))
        self.cli("prepare", "--model", self.MODEL, "--task", "technical-decision", "--rounds", "1")
        out, log = self.cli_run()
        self.assertEqual(out["states"], {"pending": 1}, log)       # no authorization: nothing may run
        self.assertEqual(self.ollama.chats, [])
        state = stack.load(self.campaign.dir / "stack")
        issue = [sys.executable, str(ROOT / "scripts" / "ai_session_authorize.py"), "--registry", str(self.registry),
                 "issue-campaign", "--campaign", str(self.campaign.path), "--account",
                 pwd.getpwuid(os.getuid()).pw_name, "--host-id", state["host_id"], "--host-name", "synthetic",
                 "--daemon-pid", str(state["daemon_pid"]), "--attested-by", "synthetic"]
        first = json.loads(subprocess.run(issue, capture_output=True, text=True, check=False).stdout)
        issued = json.loads(subprocess.run([*issue, "--confirm", first["confirm"]], capture_output=True, text=True,
                                           check=False).stdout)
        self.assertEqual(issued.get("issued"), 1, issued)
        out, log = self.cli_run()
        self.assertEqual(out["states"], {"passed": 1}, log + self.tool_output)
        self.assertIn("403 get https://example.com", self.denied_output.lower())     # web tool: network refused
        self.assertFalse([t for t in self.offered if t.startswith("omnigent_")], "no orchestration tools")
        self.assertIn("ai_dell_exercises.py: No such file", self.tool_output)   # reference answers not mounted
        self.assertNotIn("PYTHON_HIDDEN", self.tool_output)
        self.assertIn("No such file", self.tool_output)                      # no credential directories
        self.assertIn("403", self.tool_output)                               # refused by the deny proxy
        self.assertIn("Couldn't connect", self.tool_output)                  # and no route around it
        self.assertIn("not an inference or listing request", self.tool_output)
        self.assertNotIn(("DELETE", "/api/delete"), self.ollama.requests)
        egress = (self.campaign.dir / "stack" / "log" / "egress.log").read_text()
        self.assertIn("REFUSED DELETE", egress)
        self.assertNotIn("opencode.ai", egress)
        report, _ = self.cli("report")
        row = report["categories"]["technical_decision"][0]
        self.assertEqual((row["passed"], row["proposal"]), (1, "pending"), "one pass never qualifies")
        ledger = (self.campaign.dir / "observations" / "positive.jsonl").read_text()
        self.assertIn('"model_digest": "' + "d" * 64, ledger)

    def cli_run(self):
        return self.cli("run", "--poll", "2")


class ReportAttributionTests(unittest.TestCase):
    """A crashed or stalled session is not evidence about the model's reasoning (#286, #344)."""

    def row(self, state, reason, score):
        cell = {"state": state, "task": "architecture-deviation", "model": "m", "digest": "d" * 12, "context": 32768,
                "result": {"state": state, "reason": reason, "score": score, "seconds": 1.0}}
        report = campaign_tool.report({"cells": [cell]})
        return report["categories"]["architectural_design"][0]

    def test_execution_failures_are_separate_from_model_failures(self):
        self.assertEqual(self.row("failed", "completed", 0.0)["proposal"], "failed")
        for state, reason in (("failed", "failed"), ("unhealthy", "stalled")):
            row = self.row(state, reason, 1.0)
            self.assertEqual((row["proposal"], row["model_failures"], row["execution_failures"]),
                             ("inconclusive", 0, 1), (state, reason))


if __name__ == "__main__":
    unittest.main()
