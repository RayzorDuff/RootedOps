import copy
import datetime as dt
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("adapter", ROOT / "scripts" / "ai_worker_omnigent_adapter.py")
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)

INSTALLED = Path.home() / ".local" / "opt" / "omnigent-v0.24.0" / "lib" / "python3.12" / "site-packages" / "omnigent"
REPO = "RayzorDuff/RootedOps"
NOW = dt.datetime(2026, 12, 18, 20, 0, tzinfo=dt.timezone.utc)
SHA = "1" * 40


def discovered(**prereq):
    """Synthetic read-only discovery responses (GET /v1/hosts/{id}, /v1/harnesses, model-options)."""
    host = {"host_id": "e" * 32, "name": "ai-rooted", "status": "online",
            "configured_harnesses": {"codex-native": True, "antigravity-native": True, "opencode-native": "needs-auth"}}
    harnesses = [
        {"id": "codex-native", "capabilities": {"elicitation": "jsonrpc", "resume": "warm_reattach",
                                                 "fork_history": "rebuild"}},
        {"id": "antigravity-native", "capabilities": {"elicitation": "none", "resume": "warm_reattach",
                                                       "fork_history": "none"}},
        {"id": "opencode-native", "capabilities": {"elicitation": "sse_permission", "resume": "warm_reattach",
                                                    "fork_history": "preamble"}},
    ]
    models = {"codex-native": {"models": None, "error": "catalog unavailable"},
              "antigravity-native": {"models": [{"id": "gemini-high"}, {"id": "gemini-low"}], "error": None},
              "opencode-native": {"models": ["opencode/free"], "error": None}}
    agents = {"codex-native": "agent_codex_native", "antigravity-native": "agent_agy_native",
              "opencode-native": "agent_opencode"}
    return adapter.capabilities_from_discovery(version="0.24.0", host=host, harnesses=harnesses,
                                               model_options=models, agents=agents, prerequisites=prereq,
                                               discovered_at=NOW.isoformat())


def worker(harness="antigravity-native", model="gemini-high"):
    return {"worker_id": "rooted/agy", "harness": harness, "model": model, "host_name": "ai-rooted",
            "linux_account": "ai-rooted", "omnigent_host_id": "e" * 32, "provider": "antigravity",
            "context_window": 128000}


TASK = {"task_id": "task-abc", "repository": REPO, "task_branch": "feature/216-x", "source_revision": SHA}
ATTEMPT = {"attempt_id": "task-abc-a1", "dispatch_key": "k" * 32, "number": 1}
RECEIPT = {"workspace_id": "ws-" + "a" * 16, "path": "/home/ai-rooted/omnigent-workspaces/x", "branch": "feature/216-x",
           "linux_account": "ai-rooted", "omnigent_host_name": "ai-rooted", "repository": REPO}


def build(**kw):
    args = dict(task=TASK, attempt=ATTEMPT, worker=worker(), workspace_receipt=RECEIPT, capabilities=discovered(),
                now=NOW, accept_first_turn_model_check=True)
    args.update(kw)
    return adapter.build_launch_request(**args)


def codes(exc):
    return [r["code"] for r in exc.facts["reasons"]]


class DiscoveryTests(unittest.TestCase):
    def test_capabilities_are_discovered_not_assumed(self):
        caps = discovered()
        agy = adapter.describe_support(caps, "antigravity-native")
        codex = adapter.describe_support(caps, "codex-native")
        opencode = adapter.describe_support(caps, "opencode-native")
        self.assertFalse(agy["approval_observable"])       # elicitation NONE
        self.assertTrue(codex["approval_observable"])
        self.assertFalse(codex["model_override"])          # catalog error -> unverifiable
        self.assertEqual(agy["permission_modes"], ["default"])  # skip is never offered
        self.assertEqual(opencode["permission_modes"], [])
        self.assertFalse(opencode["ready"])
        self.assertFalse(agy["conversation_history_on_fork"])

    def test_unknown_version_or_harness_refused(self):
        caps = discovered()
        caps["omnigent_version"] = "0.25.0"
        with self.assertRaises(adapter.AdapterError) as ctx:
            adapter.describe_support(caps, "codex-native")
        self.assertEqual(ctx.exception.code, "omnigent_version_unsupported")
        with self.assertRaises(adapter.AdapterError) as ctx:
            adapter.describe_support(discovered(), "claude-native")
        self.assertEqual(ctx.exception.code, "harness_not_configured")


class LaunchRequestTests(unittest.TestCase):
    def test_valid_request_shape(self):
        body = build(permission_mode="default")
        self.assertEqual(body["agent_id"], "agent_agy_native")
        self.assertNotIn("harness_override", body)
        self.assertEqual((body["host_type"], body["host_id"]), ("external", "e" * 32))
        self.assertEqual(body["model_override"], "gemini-high")
        self.assertEqual(body["workspace"], RECEIPT["path"])
        self.assertEqual(body["git"], {"branch_name": "feature/216-x", "existing_worktree": True,
                                       "existing_branch": False})
        self.assertEqual(body["labels"][adapter.LABEL_DISPATCH], "k" * 32)
        self.assertEqual(body["labels"][adapter.LABEL_WORKSPACE], RECEIPT["workspace_id"])
        self.assertNotIn("initial_items", body)  # no prompt until the model is verified
        self.assertEqual(body["labels"][adapter.LABEL_ASSURANCE], "launch_flag")
        self.assertEqual(body["labels"][adapter.LABEL_CONTEXT], "128000")
        self.assertTrue(adapter.validate_launch_request(body, discovered(), "antigravity-native"))

    def test_approval_skipping_and_unsupported_modes_refused(self):
        for harness, model, mode, code in (
                ("antigravity-native", "gemini-high", "skip", "permission_mode_refused"),
                ("codex-native", "gpt-x", "full-access", "permission_mode_refused"),
                ("codex-native", "gpt-x", "bypass", "permission_mode_refused"),
                ("antigravity-native", "gemini-high", "auto", "permission_mode_unsupported")):
            with self.assertRaises(adapter.AdapterError, msg=mode) as ctx:
                build(worker=worker(harness, model), permission_mode=mode)
            self.assertIn(code, codes(ctx.exception))

    def test_exact_model_must_be_in_discovered_catalog(self):
        caps = discovered()
        caps["harnesses"]["codex-native"]["model_catalog"] = ["gpt-x"]
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(worker=worker("codex-native", "gpt-y"), capabilities=caps)
        self.assertIn("model_not_offered", codes(ctx.exception))
        self.assertEqual(build(worker=worker("codex-native", "gpt-x"), capabilities=caps)["model_override"], "gpt-x")
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(worker=worker("codex-native", "gpt-x"))
        self.assertIn("model_catalog_unavailable", codes(ctx.exception))
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(worker=worker(model="bad model"))
        self.assertIn("model_invalid", codes(ctx.exception))
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(worker=worker(model=None))
        self.assertIn("model_unspecified", codes(ctx.exception))

    def test_capabilities_must_be_fresh(self):
        for when in (NOW - dt.timedelta(minutes=16), NOW + dt.timedelta(minutes=5)):
            with self.assertRaises(adapter.AdapterError) as ctx:
                build(capabilities=dict(discovered(), discovered_at=when.isoformat()))
            self.assertIn("capabilities_unfresh", codes(ctx.exception))
        stale = discovered()
        del stale["discovered_at"]
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(capabilities=stale)
        self.assertIn("capabilities_unfresh", codes(ctx.exception))

    def test_host_account_and_workspace_receipt_checked(self):
        for change, code in (({"omnigent_host_id": "d" * 32}, "host_mismatch"),
                             ({"omnigent_host_id": None}, "host_id_missing"),
                             ({"linux_account": None}, "execution_account_missing")):
            w = worker()
            w.update(change)
            with self.assertRaises(adapter.AdapterError, msg=change) as ctx:
                build(worker=w)
            self.assertIn(code, codes(ctx.exception))
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(workspace_receipt=None)
        self.assertIn("workspace_receipt_missing", codes(ctx.exception))
        for change in ({"linux_account": "ai-dank"}, {"branch": "other"}, {"path": "~/ws"}):
            receipt = dict(RECEIPT, **change)
            with self.assertRaises(adapter.AdapterError, msg=change):
                build(workspace_receipt=receipt)
        offline = discovered()
        offline["host_online"] = False
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(capabilities=offline)
        self.assertIn("host_offline", codes(ctx.exception))

    def test_unready_harness_or_missing_agent_binding(self):
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(worker=worker("opencode-native", "opencode/free"))
        self.assertIn("harness_not_ready", codes(ctx.exception))
        caps = discovered()
        caps["harnesses"]["antigravity-native"]["agent_id"] = None
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(capabilities=caps)
        self.assertIn("agent_binding_missing", codes(ctx.exception))

    def test_antigravity_auto_mode_requires_qualified_host_prerequisite(self):
        with self.assertRaises(adapter.AdapterError) as ctx:
            build(features=["auto-mode"])
        self.assertIn("host_prerequisite_unqualified", codes(ctx.exception))
        problems = adapter.validate_launch_inputs(
            task=TASK, attempt=ATTEMPT, worker=worker(), workspace_receipt=RECEIPT, now=NOW,
            capabilities=discovered(**{"apparmor-userns-antigravity": "qualified"}), features=["auto-mode"],
            accept_first_turn_model_check=True)
        self.assertEqual(problems, [])
        problems = adapter.validate_launch_inputs(
            task=TASK, attempt=ATTEMPT, worker=worker("codex-native", None), workspace_receipt=RECEIPT,
            capabilities=discovered(), features=["auto-mode"], now=NOW)
        self.assertIn("feature_unknown", [p["code"] for p in problems])

    def test_contract_violations_in_a_body(self):
        body = build()
        for mutate, code in ((lambda b: b.__setitem__("harness_override", "antigravity-native"),
                              "harness_override_refused"),
                             (lambda b: b.__setitem__("workspace", None), "workspace_required"),
                             (lambda b: b["git"].__setitem__("base_branch", "main"), "git_options_conflict"),
                             (lambda b: b["labels"].__setitem__("cost_control.budget", "1"), "label_reserved"),
                             (lambda b: b["labels"].__setitem__("x" * 129, "1"), "label_invalid"),
                             (lambda b: b["labels"].pop(adapter.LABEL_DISPATCH), "label_missing"),
                             (lambda b: b.__setitem__("permission_mode", "skip"), "permission_mode_unsupported")):
            bad = copy.deepcopy(body)
            mutate(bad)
            with self.assertRaises(adapter.AdapterError) as ctx:
                adapter.validate_launch_request(bad, discovered(), "antigravity-native")
            self.assertIn(code, codes(ctx.exception))

    def test_dispatch_is_disabled(self):
        with self.assertRaises(adapter.AdapterError) as ctx:
            adapter.dispatch(build())
        self.assertEqual(ctx.exception.code, "dispatch_disabled")
        self.assertFalse(adapter.DISPATCH_DISABLED["authorized"])


class SessionStatusTests(unittest.TestCase):
    def snap(self, **kw):
        base = {"id": "conv_1", "status": "running", "labels": {adapter.LABEL_DISPATCH: "k"}, "host_online": True}
        base.update(kw)
        return adapter.interpret_session(base)

    def test_status_mapping(self):
        self.assertEqual(self.snap()["status"], "running")
        self.assertEqual(self.snap(status="waiting")["status"], "running")
        self.assertEqual(self.snap(status="launching")["status"], "running")
        self.assertEqual(self.snap(status="idle")["status"], "idle")
        approval = self.snap(pending_elicitations=[{"elicitation_id": "1"}])
        self.assertEqual((approval["status"], approval["pending_approvals"]), ("approval_pending", 1))
        failed = self.snap(status="failed", last_task_error={"code": "budget_exhausted", "message": "x"})
        self.assertEqual((failed["status"], failed["failure_code"]), ("failed", "budget_exhausted"))
        self.assertEqual(self.snap(host_online=False, host_resumable=True)["status"], "disconnected")
        self.assertEqual(self.snap(host_online=False)["status"], "missing")
        self.assertEqual(self.snap(archived=True)["status"], "closed")
        self.assertEqual(self.snap(status="something-new")["status"], "unknown")

    def test_unlabelled_sessions_are_not_ours(self):
        with self.assertRaises(adapter.AdapterError) as ctx:
            adapter.interpret_session({"id": "conv_1", "status": "running", "labels": {}})
        self.assertEqual(ctx.exception.code, "session_unlabelled")
        listing = [{"id": "a", "labels": {adapter.LABEL_DISPATCH: "k"}}, {"id": "b", "labels": {}}, "junk"]
        self.assertEqual([s["id"] for s in adapter.find_sessions_by_dispatch_key(listing, "k")], ["a"])

    def test_continuation_stays_within_the_attempt(self):
        cont = adapter.build_continuation("conv_1", "Run the tests again.")
        self.assertEqual(cont["path"], "/v1/sessions/conv_1/events")
        self.assertFalse(cont["dispatch"]["sent"])
        with self.assertRaises(adapter.AdapterError) as ctx:
            adapter.build_continuation("conv_1", "x", same_attempt=False)
        self.assertEqual(ctx.exception.code, "continuation_cross_worker")


@unittest.skipUnless(INSTALLED.is_dir(), "deployed Omnigent v0.24.0 package not present on this host")
class InstalledOmnigentDriftTests(unittest.TestCase):
    """Detect upstream drift in facts the adapter encodes (read-only import of constants)."""

    def load(self, relative):
        spec = importlib.util.spec_from_file_location("omni_" + relative.replace("/", "_"), INSTALLED / relative)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_version_and_revision(self):
        self.assertEqual(self.load("version.py").VERSION, adapter.OMNIGENT_VERSION)
        self.assertEqual(self.load("_build_info.py").COMMIT_SHA, adapter.OMNIGENT_REVISION)

    def test_permission_modes_match_upstream(self):
        upstream = self.load("native/permission_modes.py")
        self.assertEqual({h: tuple(m) for h, m in upstream.PERMISSION_LAUNCH_ARGS.items()}, adapter.PERMISSION_MODES)
        self.assertEqual(set(upstream.APPROVAL_SKIPPING_PERMISSION_MODES), set(adapter.APPROVAL_SKIPPING))


if __name__ == "__main__":
    unittest.main()
