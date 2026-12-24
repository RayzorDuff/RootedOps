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
        self.assertEqual(watchdog.assess(samples(20, 60, pages_per_s=9000))[1], "paging_without_progress")
        self.assertTrue(watchdog.assess(samples(20, 60, pages_per_s=9000, progress=lambda i: i))[0])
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
        first = rows[:2 * len(campaign_tool.FIRST_TASKS)]
        self.assertEqual({r[1] for r in first}, set(campaign_tool.FIRST_TASKS))
        self.assertEqual(len(rows), 2 * 2 * len(campaign_tool.all_tasks()))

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


if __name__ == "__main__":
    unittest.main()
