"""#368 supervised launch: signed approval, scoped assignment, bind and managed clone.

Offline. The broker, its launcher socket, Git transport and the identity
provider's RS256 signature are real; GitHub's API and the signer are fakes.
"""

import base64
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import types
import unittest

_spec = importlib.util.spec_from_file_location("broker_fixtures",
                                               Path(__file__).resolve().parent / "test_omnigent_github_broker.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)
br, cl, host, run = fx.br, fx.cl, fx.host, fx.run
ONE, TWO, UID, Refused = fx.ONE, fx.TWO, fx.UID, br.Refused

HOST_ID = "host_synthetic"
ISSUER, CLIENT = "https://auth.example.invalid/application/o/agentworks-approval/", "agentworks-approval"


class GitHubWithRefs(fx.FakeGitHub):
    sha = "a" * 40

    def __call__(self, path, token, method="GET", payload=None):
        if path.startswith("/repos/"):
            if "/commits/" in path:
                return {"sha": self.sha}
            return {"default_branch": "main"}
        return super().__call__(path, token, method, payload)


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Signer:
    def __init__(self, directory):
        self.key, self.public = Path(directory) / "key.pem", Path(directory) / "public.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(self.key), "2048"], check=True, capture_output=True)
        subprocess.run(["openssl", "rsa", "-in", str(self.key), "-pubout", "-out", str(self.public)],
                       check=True, capture_output=True)

    def token(self, nonce, *, alg="RS256", key=None, **claims):
        now = int(time.time())
        body = {"iss": ISSUER, "aud": CLIENT, "iat": now, "exp": now + 300, "nonce": nonce,
                "sub": "subject-1", "email": "operator@example.invalid"}
        body.update(claims)
        head = f"{b64(json.dumps({'alg': alg}).encode())}.{b64(json.dumps(body).encode())}"
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key or self.key)],
                                   input=head.encode(), check=True, capture_output=True).stdout
        return f"{head}.{b64(signature)}"


class LaunchMixin:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.keys.cleanup)
        cls.signer = Signer(cls.keys.name)

    def make(self, **kw):
        config = {"app_id": 7, "installation_id": 5, "private_key": "/nonexistent",
                  "worker_accounts": ["ai-rooted", "ai-dank"], "state_dir": str(self.root / "state"),
                  "run_dir": str(self.root / "run"),
                  "launch": {"issuer": ISSUER, "client_id": CLIENT, "public_key": str(self.signer.public),
                             "authorization_endpoint": "https://auth.example.invalid/authorize",
                             "approvers": ["operator@example.invalid"], "hosts": {HOST_ID: "ai-rooted"},
                             "max_hours": 12}}
        kw.setdefault("accounts", {"ai-rooted": UID or 1000, "ai-dank": (UID or 1000) + 1})
        kw.setdefault("process", lambda pid: (self.cwd, dict(self.env)))
        kw.setdefault("home_of", lambda name: str(self.root / "home"))
        if not isinstance(self.gh, GitHubWithRefs):
            self.gh = GitHubWithRefs()
        broker = br.Broker(config, api=self.gh, sign=lambda: "jwt", **kw)
        self.addCleanup(broker.db.close)
        return broker

    def launch(self, op, **args):
        return self.broker.launch({"op": "launch-" + op, "args": args})

    def preview(self, repositories=None, **kw):
        return self.launch("plan", host_id=HOST_ID, repositories=repositories or {ONE: ["develop"]},
                           primary=kw.pop("primary", ONE), **kw)

    def approve(self, plan, **claims):
        return self.launch("approve", plan=plan, assertion=self.signer.token(plan["digest"], **claims))


class ApprovalTests(LaunchMixin, fx.Base):
    def test_nothing_is_granted_by_preview_or_without_a_valid_signature(self):
        plan = self.preview(issue=5)
        self.assertEqual(plan["account"], "ai-rooted")
        self.assertEqual(plan["repositories"][ONE]["authorization"], "new")
        self.assertEqual(plan["repositories"][ONE]["sha"], GitHubWithRefs.sha)
        other = Signer(tempfile.mkdtemp(dir=self.root))
        good = self.signer.token(plan["digest"])
        head, body, _ = good.split(".")
        cases = {
            "not a signed": "omnigent-session-token",
            "RS256": self.signer.token(plan["digest"], alg="none"),
            "signature is not from": self.signer.token(plan["digest"], key=other.key),
            "something else": self.signer.token(plan["digest"], aud="omnigent"),
            "expired": self.signer.token(plan["digest"], iat=int(time.time()) - 3600),
            "different plan": self.signer.token("0" * 64),
            "may not approve": self.signer.token(plan["digest"], sub="x", email="worker@example.invalid"),
        }
        cases["signature is not from "] = f"{head}.{body}.{b64(b'forged')}"
        for message, assertion in cases.items():
            self.denied(message.strip(), self.launch, "approve", plan=plan, assertion=assertion)
        self.denied("may not approve", self.launch, "approve", plan=plan,
                    assertion=self.signer.token(plan["digest"], email_verified=False))
        listed = self.admin("list")
        self.assertEqual((listed["repositories"], listed["assignments"]), ({}, []))

    def test_an_altered_stale_or_replayed_plan_is_refused(self):
        plan = self.preview()
        wider = json.loads(json.dumps(plan))
        wider["repositories"][ONE]["capabilities"] = ["contents", "issues", "read", "workflows"]
        self.denied("altered", self.launch, "approve", plan=wider, assertion=self.signer.token(plan["digest"]))
        old = dict(plan, requested_at=plan["requested_at"] - 3600)
        old["digest"] = br.launching.digest(old)
        self.denied("stale", self.approve, old)
        moved = json.loads(json.dumps(self.preview()))
        moved["workspace"] = str(self.root / "home/elsewhere")
        moved["digest"] = br.launching.digest(moved)
        self.denied("not valid", self.approve, moved)
        self.approve(plan)
        self.denied("already used", self.approve, plan)

    def test_approval_authorizes_exactly_the_plan_and_binding_needs_its_token(self):
        self.authorize(TWO, profiles=("read",), accounts=("ai-dank",))
        plan = self.preview({ONE: ["develop"], TWO: ["read"]}, issue=61, hours=4)
        self.assertEqual(plan["repositories"][TWO]["authorization"], "expanded")
        result = self.approve(plan)
        held = result["assignment"]
        self.assertEqual((held["account"], held["task"], held["session_id"]), ("ai-rooted", f"{ONE}#61", None))
        self.assertEqual(held["workspace"], plan["workspace"])
        self.assertEqual([c["repository"] for c in held["checkouts"]], [ONE, TWO])
        policy = self.admin("list")["repositories"]
        self.assertEqual(policy[TWO]["accounts"], ["ai-dank", "ai-rooted"])
        self.assertNotIn("contents", policy[TWO]["capabilities"])
        for op in ("bind", "status", "revoke"):
            self.denied("not yours", self.launch, op, id=held["id"], bind_token="guess", session_id="conv_other")
        bound = self.launch("bind", id=held["id"], bind_token=result["bind_token"], session_id="conv_abc123")
        self.assertEqual(bound["session_id"], "conv_abc123")
        self.denied("another session", self.launch, "bind", id=held["id"], bind_token=result["bind_token"],
                    session_id="conv_def456")
        self.assertNotIn(result["bind_token"], json.dumps(self.admin("audit")))

    def test_renewal_needs_its_own_approval_and_keeps_scope_and_session(self):
        result = self.approve(self.preview(hours=1))
        held = result["assignment"]
        self.launch("bind", id=held["id"], bind_token=result["bind_token"], session_id="conv_abc123")
        renewal = self.launch("plan", renew=held["id"], hours=10)
        self.denied("different plan", self.launch, "approve", plan=renewal, assertion=self.signer.token("1" * 64))
        renewed = self.approve(renewal)["assignment"]
        self.assertGreater(renewed["expires_at"], held["expires_at"])
        self.assertEqual((renewed["repositories"], renewed["session_id"]), (held["repositories"], "conv_abc123"))
        self.launch("revoke", id=held["id"], bind_token=result["bind_token"])
        self.denied("active assignment", self.launch, "plan", renew=held["id"], hours=1)

    def test_an_expired_launch_cannot_bind_or_be_renewed(self):
        result = self.approve(self.preview(hours=1, project="Synthetic", issue=3))
        held = result["assignment"]
        self.assertEqual((held["project"], held["task"]), ("Synthetic", f"{ONE}#3"))
        self.broker.clock = lambda: time.time() + 2 * 3600
        self.denied("not active", self.launch, "bind", id=held["id"], bind_token=result["bind_token"],
                    session_id="conv_abc123")
        self.denied("active assignment", self.launch, "plan", renew=held["id"], hours=1)
        self.assertEqual(self.admin("list")["assignments"][0]["state"], "expired")

    def test_bounds_and_operator_separation(self):
        self.denied("not configured", self.launch, "plan", host_id="host_other", repositories={ONE: []}, primary=ONE)
        self.denied("Hours", self.preview, hours=13)
        self.denied("Unknown capability", self.preview, {ONE: ["administration"]})
        self.denied("another owner", self.preview, {"Elsewhere/One": []}, primary="Elsewhere/One")
        for op in ("authorize-repo", "assign", "grant", "list", "credential", "import-policy"):
            self.denied("Unknown operation", self.broker.launch, {"op": op, "args": {}})
        self.gh.granted["contents"] = "read"
        self.denied("installation lacks", self.preview)

    def test_the_launch_socket_offers_no_operator_operation_even_to_root_or_operators(self):
        socket_path = self.root / "launch.sock"
        server = br.Server(socket_path, self.broker, launcher=True)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.assertEqual(br.call("launch-options", path=str(socket_path))["hosts"], {HOST_ID: "ai-rooted"})
        self.denied("Unknown operation", br.call, "list", path=str(socket_path))


class ManagedCloneTests(LaunchMixin, fx.NativeGitTests):
    """What the host does for the page's clone request: real Git, the real credential helper."""

    def setUp(self):
        fx.NativeGitTests.setUp(self)
        self.gh.sha = run(self.root / "seed", "git", "rev-parse", "HEAD", env=self.clean).stdout.strip()

    def clone(self, path, url=None):
        frame = types.SimpleNamespace(request_id="r1", url=url or f"http://{self.host}/{ONE}.git", path=path)

        def installed_client(argv, **kw):  # the installed client, pointed at the test broker
            return subprocess.run([str(self.libexec / "claude"), *argv[2:]], **kw)

        return host.managed_clone(cl, frame, types.SimpleNamespace, env=self.clean, runner=installed_client)

    def test_clone_uses_the_approved_commit_and_credential_then_refuses_reuse(self):
        plan = self.preview()
        result = self.approve(plan)
        Path(plan["workspace"]).mkdir(parents=True)
        # The branch moves after approval: the worker still starts at the approved commit.
        seed = self.root / "seed"
        (seed / "later").write_text("later")
        for args in (["add", "later"], ["commit", "-qm", "later"], ["push", "-q", "origin", "HEAD:main"]):
            run(seed, "git", *args, env=self.clean)
        path = plan["repositories"][ONE]["path"]
        done = self.clone(path)
        self.assertEqual(done.status, "ok", getattr(done, "error", ""))
        head = run(path, "git", "rev-parse", "HEAD", env=self.clean).stdout.strip()
        self.assertEqual(head, plan["repositories"][ONE]["sha"])
        self.assertTrue((Path(path) / ".git" / cl.MARKER).is_file())
        self.assertEqual(run(path, "git", "config", "user.name", env=self.clean).stdout.strip(), "ai-rooted")
        # A retry after a lost reply accepts the finished clone without touching it.
        (Path(path) / "untracked").write_text("keep")
        self.assertEqual(self.clone(path).status, "ok")
        self.assertEqual((Path(path) / "untracked").read_text(), "keep")
        # A folder that is no longer the approved clone is refused and left alone.
        run(path, "git", "-c", "user.email=f@example.invalid", "commit", "-qm", "work", "--allow-empty",
            env=self.clean)
        moved = self.clone(path)
        self.assertEqual(moved.status, "failed")
        self.assertIn("left unchanged", moved.error)
        token = next(iter(self.gh.tokens))
        for item in (Path(path) / ".git").rglob("*"):
            if item.is_file():
                self.assertNotIn(token.encode(), item.read_bytes(), item)
        self.launch("revoke", id=plan["launch_id"], bind_token=result["bind_token"])
        self.assertNotEqual(run(path, "git", "fetch", "origin", env=self.clean, check=False).returncode, 0)

    def test_unapproved_paths_and_repositories_are_not_cloned(self):
        plan = self.preview()
        self.approve(plan)
        Path(plan["workspace"]).mkdir(parents=True)
        for path, url in ((plan["workspace"] + "/Other", None),
                          (plan["repositories"][ONE]["path"], f"http://{self.host}/{TWO}.git")):
            done = self.clone(path, url)
            self.assertEqual(done.status, "failed")
            self.assertFalse(Path(path).exists())


class LauncherWrapperTests(unittest.TestCase):
    def test_only_managed_destinations_are_handled_by_the_broker_clone(self):
        seen = []
        connect = types.SimpleNamespace(clone_repository=lambda frame: seen.append(frame.path) or "native")
        host.install_clone(cl, connect, types.SimpleNamespace)
        self.assertEqual(connect.clone_repository(types.SimpleNamespace(path="/tmp/plain")), "native")
        self.assertEqual(seen, ["/tmp/plain"])
        with self.assertRaises(RuntimeError):
            host.install_clone(cl, types.SimpleNamespace(), types.SimpleNamespace)


# The fixtures' own test classes run from their file, not again from here.
for _name in ("test_clone_fetch_pull_ls_remote_and_push",
              "test_read_only_assignment_cannot_push_and_revocation_stops_access",
              "test_session_environment_overrides_ssh_remotes_and_personal_logins",
              "test_gh_uses_the_assignment_token_and_never_a_personal_login",
              "test_workflow_files_need_the_explicit_capability", "test_nested_directories_and_added_worktrees",
              "test_session_keeps_its_own_assignment_in_any_directory", "test_gh_argument_forms",
              "test_real_gh_sends_only_the_broker_token",
              "test_provisioner_clones_with_assignment_credentials_and_cleanup_can_verify"):
    setattr(ManagedCloneTests, _name, None)


if __name__ == "__main__":
    unittest.main()
