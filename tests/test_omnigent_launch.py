"""#368 supervised launch: signed approval, scoped assignment, bind and managed clone.

Offline. The broker, its launcher socket, Git transport and the identity
provider's RS256 signature are real; GitHub's API and the signer are fakes.
"""

import base64
import hashlib
import importlib.util
import http.server
import io
import json
import os
from pathlib import Path
import pwd
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse

_spec = importlib.util.spec_from_file_location("broker_fixtures",
                                               Path(__file__).resolve().parent / "test_omnigent_github_broker.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)
br, cl, host, run = fx.br, fx.cl, fx.host, fx.run
ONE, TWO, UID, Refused = fx.ONE, fx.TWO, fx.UID, br.Refused

HOST_ID = "host_synthetic"


def _script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy, orch, recovery = (_script(n) for n in ("agentworks_deploy", "ai_worker_orchestration",
                                                "github_broker_recovery"))
launching = br.launching
worker = pwd.getpwuid(os.getuid()).pw_name  # who the clone runs as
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
                "auth_time": now - 5, "sub": "subject-1", "amr": ["pwd", "mfa"]}
        body.update(claims)
        head = f"{b64(json.dumps({'alg': alg}).encode())}.{b64(json.dumps(body).encode())}"
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key or self.key)],
                                   input=head.encode(), check=True, capture_output=True).stdout
        return f"{head}.{b64(signature)}"


def refusal(status, body):
    return urllib.error.HTTPError("https://auth.example.invalid/token", status, "refused", {},
                                  io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode()))


class IdentityProvider:
    """A stand-in for the token endpoint: single-use codes, PKCE checked, one signed ID token each."""

    def __init__(self, signer):
        self.signer, self.codes, self.forms = signer, {}, []

    def consent(self, url, **claims):
        """The operator approving what ``url`` asks for; returns the code and state sent back."""
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        code = f"code-{len(self.codes) + 1}"
        self.codes[code] = (asked, claims)
        return code, asked["state"]

    def __call__(self, url, form):
        self.forms.append(form)
        asked, claims = self.codes.pop(form["code"], (None, None))
        if asked is None:
            raise refusal(400, {"error": "invalid_grant"})
        challenge = b64(hashlib.sha256(form["code_verifier"].encode()).digest())
        if challenge != asked["code_challenge"] or form["redirect_uri"] != asked["redirect_uri"]:
            raise refusal(400, {"error": "invalid_grant"})
        kwargs = {k: claims.pop(k) for k in ("alg", "key") if k in claims}
        return {"id_token": self.signer.token(claims.pop("nonce", asked["nonce"]), **kwargs, **claims)}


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
                             "token_endpoint": "https://auth.example.invalid/token",
                             "redirect_uri": "https://omnigent.example.invalid/agentworks/launch",
                             "approvers": ["subject-1"], "hosts": {HOST_ID: "ai-rooted"}, "max_hours": 12}}
        kw.setdefault("accounts", {"ai-rooted": UID or 1000, "ai-dank": (UID or 1000) + 1})
        kw.setdefault("process", lambda pid: (self.cwd, dict(self.env)))
        kw.setdefault("home_of", lambda name: str(self.root / "home"))
        if not isinstance(self.gh, GitHubWithRefs):
            self.gh = GitHubWithRefs()
        broker = br.Broker(config, api=self.gh, sign=lambda: "jwt", **kw)
        self.idp = IdentityProvider(self.signer)
        broker.launcher.post = self.idp
        self.addCleanup(broker.db.close)
        return broker

    def launch(self, op, **args):
        return self.broker.launch({"op": "launch-" + op, "args": args})

    def request_plan(self, repositories=None, **kw):
        return self.launch("plan", host_id=HOST_ID, repositories=repositories or {ONE: ["develop"]},
                           primary=kw.pop("primary", ONE), **kw)

    def approve(self, pending, **claims):
        code, state = self.idp.consent(pending["authorize_url"], **claims)
        return self.launch("approve", state=state, code=code)

    def preview(self, repositories=None, **kw):
        """The launch preview, approving the separate repository authorization first when one is needed."""
        pending = self.request_plan(repositories, **kw)
        if pending["plan"]["action"] == "authorize":
            self.approve(pending)
            pending = self.request_plan(repositories, **kw)
        return pending


class ApprovalTests(LaunchMixin, fx.Base):
    def nothing_granted(self):
        listed = self.admin("list")
        self.assertEqual((listed["repositories"], listed["assignments"]), ({}, []))

    def test_preview_uses_pkce_and_grants_nothing(self):
        pending = self.request_plan(issue=5)
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(pending["authorize_url"]).query))
        self.assertEqual((asked["response_type"], asked["code_challenge_method"], asked["max_age"]),
                         ("code", "S256", "900"))
        self.assertEqual(asked["nonce"], pending["plan"]["digest"])
        self.assertNotIn("code_verifier", json.dumps(pending))
        self.nothing_granted()

    def test_an_unauthorized_or_foreign_identity_token_is_refused(self):
        other = Signer(tempfile.mkdtemp(dir=self.root))
        now = int(time.time())
        cases = [("RS256", {"alg": "none"}), ("signature is not from", {"key": other.key}),
                 ("something else", {"aud": "omnigent"}), ("something else", {"iss": "https://evil.invalid/"}),
                 ("something else", {"azp": "another-client"}), ("expired", {"iat": now - 3600}),
                 ("expired", {"exp": now - 1}), ("different plan", {"nonce": "0" * 64}),
                 ("sign in again", {"auth_time": now - 3600}), ("sign in again", {"auth_time": None}),
                 ("may not approve", {"sub": "worker", "email": "subject-1"})]
        for message, claims in cases:
            self.denied(message, self.approve, self.request_plan(), **claims)
        self.broker.launcher.config["require_amr"] = ["hwk"]
        self.denied("authentication methods", self.approve, self.request_plan())
        self.nothing_granted()

    def test_replayed_expired_unknown_and_exchanged_codes_are_refused(self):
        self.denied("no preview", self.launch, "approve", state="guess", code="guess")
        first, second = self.request_plan(), self.request_plan({TWO: ["read"]}, primary=TWO)
        # A code consented for one plan cannot approve another: the verifiers differ.
        code, _ = self.idp.consent(first["authorize_url"])
        _, other = self.idp.consent(second["authorize_url"])
        self.denied("answered invalid_grant", self.launch, "approve", state=other, code=code)
        self.nothing_granted()
        # A spent preview stays spent, even with a fresh and valid code.
        code, state = self.idp.consent(second["authorize_url"])
        self.denied("already used", self.launch, "approve", state=state, code=code)
        pending = self.request_plan()
        self.approve(pending)
        code, state = self.idp.consent(pending["authorize_url"])
        self.denied("already used", self.launch, "approve", state=state, code=code)
        late = self.request_plan()
        self.broker.clock = lambda: time.time() + 3600
        self.denied("stale", self.approve, late)

    def test_repository_authorization_is_approved_apart_from_the_assignment(self):
        self.authorize(TWO, profiles=("read",), accounts=("ai-dank",))
        wanted = {ONE: ["develop"], TWO: ["read"]}
        first = self.request_plan(wanted)
        self.assertEqual(first["plan"]["action"], "authorize")
        self.assertEqual({n: r["authorization"] for n, r in first["plan"]["repositories"].items()},
                         {ONE: "new", TWO: "expanded"})
        done = self.approve(first)
        self.assertEqual(done["authorized"], [ONE, TWO])
        self.assertEqual(self.admin("list")["assignments"], [])
        self.assertEqual(self.admin("list")["repositories"][TWO]["accounts"], ["ai-dank", "ai-rooted"])
        second = self.request_plan(wanted)
        self.assertEqual(second["plan"]["action"], "create")
        # Narrowed after the preview: the approved launch cannot bring it back.
        self.admin("withdraw-repo", repository=TWO, accounts=["ai-rooted"])
        self.denied("not authorized", self.approve, second)

    def test_approval_grants_exactly_the_plan_and_binding_needs_its_token(self):
        pending = self.preview({ONE: ["develop"], TWO: ["read"]}, issue=61, hours=4)
        plan = pending["plan"]
        result = self.approve(pending)
        held = result["assignment"]
        self.assertEqual((held["account"], held["task"], held["session_id"]), ("ai-rooted", f"{ONE}#61", None))
        self.assertEqual(held["workspace"], plan["workspace"])
        self.assertEqual([c["repository"] for c in held["checkouts"]], [ONE, TWO])
        self.assertNotIn("contents", self.admin("list")["repositories"][TWO]["capabilities"])
        for op in ("bind", "status", "revoke"):
            self.denied("not yours", self.launch, op, id=held["id"], bind_token="guess", session_id="conv_other")
        bound = self.launch("bind", id=held["id"], bind_token=result["bind_token"], session_id="conv_abc123")
        self.assertEqual(bound["session_id"], "conv_abc123")
        self.denied("another session", self.launch, "bind", id=held["id"], bind_token=result["bind_token"],
                    session_id="conv_def456")
        audit = json.dumps(self.admin("audit"))
        self.assertNotIn(result["bind_token"], audit)
        self.assertNotIn(self.idp.forms[-1]["code_verifier"], audit)

    def test_a_maintenance_hold_stops_new_launches_and_renewals_only(self):
        held = self.approve(self.preview())
        waiting = self.preview()
        self.admin("hold-launches", reason="upgrade")
        for call, args in ((self.request_plan, {}), (self.launch, {"op": "plan", "renew": held["assignment"]["id"]})):
            self.denied("held for maintenance: upgrade", call, **args)
        self.denied("held for maintenance", self.approve, waiting)
        self.assertEqual(self.launch("options")["held"], "upgrade")
        self.launch("status", id=held["assignment"]["id"], bind_token=held["bind_token"])  # existing work goes on
        self.admin("resume-launches")
        self.approve(waiting)

    def test_renewal_needs_its_own_approval_and_keeps_scope_and_session(self):
        result = self.approve(self.preview(hours=1))
        held = result["assignment"]
        self.launch("bind", id=held["id"], bind_token=result["bind_token"], session_id="conv_abc123")
        self.denied("different plan", self.approve, self.launch("plan", renew=held["id"], hours=10), nonce="1" * 64)
        renewal = self.launch("plan", renew=held["id"], hours=10)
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
        self.assertLessEqual(self.broker.db.execute("SELECT count(*) FROM meta WHERE key LIKE 'pending:%'").fetchone()[0], 100)
        self.denied("Hours", self.request_plan, hours=13)
        self.denied("Unknown capability", self.request_plan, {ONE: ["administration"]})
        self.denied("another owner", self.request_plan, {"Elsewhere/One": []}, primary="Elsewhere/One")
        for op in ("authorize-repo", "assign", "grant", "list", "credential", "import-policy"):
            self.denied("Unknown operation", self.broker.launch, {"op": op, "args": {}})
        self.gh.granted["contents"] = "read"
        self.denied("installation lacks", self.request_plan)

    def test_the_launch_socket_offers_no_operator_operation_even_to_root_or_operators(self):
        socket_path = self.root / "launch.sock"
        server = br.Server(socket_path, self.broker, launcher=True)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.assertEqual(br.call("launch-options", path=str(socket_path))["hosts"], {HOST_ID: "ai-rooted"})
        self.denied("Unknown operation", br.call, "list", path=str(socket_path))


class ProbeOperationTests(LaunchMixin, fx.Base):
    def test_only_an_operator_can_test_the_exchange_and_it_grants_nothing(self):
        self.broker = self.make()
        self.assertTrue(self.admin("check-approval")["ok"])
        self.assertTrue(self.idp.forms[-1]["code"].startswith("agentworks-check-"))
        self.assertFalse(self.broker.assignments())
        self.denied("Only an operator", self.broker.handle, self.broker_uid(), 1, {"op": "check-approval"})


class ExchangeTests(unittest.TestCase):
    """What the broker sends to the token endpoint and what it says when that fails (#379)."""

    CONFIG = {"client_id": CLIENT, "redirect_uri": "https://omnigent.example.invalid/agentworks/launch"}

    def serve(self, status, body):
        seen = []

        class Edge(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(dict(self.headers))
                # As an edge filter does: the unnamed library default never reaches the provider.
                blocked = self.headers["User-Agent"].startswith("Python-urllib")
                data = b"<html>blocked</html>" if blocked else body
                self.send_response(403 if blocked else status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Edge)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return dict(self.CONFIG, token_endpoint=f"http://127.0.0.1:{server.server_port}/token"), seen

    def test_the_exchange_names_itself_and_passes_an_edge_that_refuses_the_default(self):
        config, seen = self.serve(400, b'{"error": "invalid_grant"}')
        passed = launching.probe(config)
        self.assertTrue(passed["ok"])
        self.assertIn("live authorization was not tested", passed["detail"])
        self.assertRegex(seen[0]["User-Agent"], r"^RootedOps-AgentWorks/\d+\.\d+\.\d+$")
        self.assertEqual(seen[0]["Accept"], "application/json")

    def test_each_failure_is_distinct_and_repeats_nothing_from_the_reply(self):
        for status, body, category, text in (
                (403, b"<html>secret-marker</html>", "http", "HTTP 403 without an OAuth answer"),
                (401, b'{"error": "invalid_client", "error_description": "secret-marker"}', "invalid_client",
                 "public client"),
                (400, b'{"error": "secret-marker"}', "http", "HTTP 400"),
                (302, b"", "redirect", "redirect"),
                (200, b"<html>secret-marker</html>", "malformed", "not JSON"),
                (200, b'{"id_token": "secret-marker"}', "accepted", "accepted an invalid code")):
            result = launching.probe(self.serve(status, body)[0])
            self.assertEqual((result["ok"], result["category"]), (False, category), result)
            self.assertIn(text, result["detail"])
            self.assertNotIn("secret-marker", json.dumps(result))
        for exc, category in ((urllib.error.URLError(ssl.SSLError("bad")), "tls"), (TimeoutError(), "timeout"),
                              (urllib.error.URLError(OSError("refused")), "unreachable")):
            self.assertEqual(launching.exchange_failure(exc)[0], category)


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
        pending = self.preview()
        plan = pending["plan"]
        result = self.approve(pending)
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
        # The name of the Linux account that cloned: in production, the assignment's worker account.
        self.assertEqual(run(path, "git", "config", "user.name", env=self.clean).stdout.strip(), worker)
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

    def launched(self):
        pending = self.preview()
        plan = pending["plan"]
        result = self.approve(pending)
        Path(plan["workspace"]).mkdir(parents=True)
        path = plan["repositories"][ONE]["path"]
        done = self.clone(path)
        self.assertEqual(done.status, "ok", getattr(done, "error", ""))
        self.launch("bind", id=plan["launch_id"], bind_token=result["bind_token"], session_id="conv_ready1")
        return plan, path

    def check(self, path, env):
        done = subprocess.run([str(self.libexec / "claude"), "check", "--json"], cwd=path, env=env,
                              capture_output=True, text=True, check=False)
        report = json.loads(done.stdout)
        self.assertEqual(done.returncode, {"READY": 0, "DEGRADED": 3, "UNVERIFIED": 4}[report["verdict"]], done.stderr)
        return report["verdict"], {c["check"]: c["state"] for c in report["checks"]}, done.stdout

    def session_env(self, path, workspace):
        (self.root / "real-gh").write_text("#!/usr/bin/python3\nimport sys\nprint(sys.argv[2].split('/', 1)[1])\n")
        env = cl.managed_environment(path, self.clean, self.root / "session-state")
        env.update({cl.WORKSPACE_ENV: workspace, "OMNIGENT_RUNNER_PRIMARY_SESSION_ID": "conv_ready1"})
        return env

    def test_readiness_verifies_each_condition_and_says_what_it_could_not(self):
        plan, path = self.launched()
        # The clone records the identity in the repository itself.
        local = run(path, "git", "config", "--local", "user.email", env=self.clean).stdout.strip()
        self.assertEqual(local, f"{worker}@users.noreply.{self.host}")  # github.com when installed
        env = self.session_env(path, plan["session_workspace"])
        # No agent process of this session exists, so what it started with is not claimed.
        verdict, checks, text = self.check(path, env)
        self.assertEqual(verdict, "UNVERIFIED", checks)
        self.assertEqual({name for name, state in checks.items() if state == "unknown"}, {"harness process"})
        for name in ("managed routing", "host launcher", "connector settings", "assignment", "session binding",
                     "One commit identity", "One git credential", "One git fetch", "One gh read"):
            self.assertEqual(checks[name], "ok", name)
        self.assertIn("not a security boundary", text)
        self.assertNotIn(next(iter(self.gh.tokens)), text)

        def verdict_with(harness, **change):
            # The installed client in a process of its own, given a stand-in process list.
            script = (self.libexec / "claude").read_text().replace(
                "sys.exit(c.main(program='claude'))",
                f"import json; print(json.dumps(c.readiness(processes=lambda session: {harness!r})))")
            done = subprocess.run([sys.executable, "-c", script.split("\n", 1)[1]], cwd=path,
                                  env=dict(env, **change), capture_output=True, text=True, check=True)
            verdict, found = json.loads(done.stdout)
            return verdict, {check: state for state, check, _ in found}

        self.assertEqual(verdict_with([(9, "claude", dict(cl.CONNECTORS_OFF))])[0], "READY")
        verdict, checks = verdict_with([(9, "claude", {})])
        self.assertEqual((verdict, checks["harness process"]), ("DEGRADED", "fail"))
        self.assertEqual(verdict_with([(9, "codex", dict(cl.CONNECTORS_OFF))])[0], "UNVERIFIED")

        # As under a host service that was not restarted after an upgrade.
        old = {k: v for k, v in env.items() if k not in (*cl.CONNECTORS_OFF, "ROOTEDOPS_GH_LAUNCHER")}
        verdict, checks, _ = self.check(path, old)
        self.assertEqual((verdict, checks["host launcher"], checks["connector settings"]),
                         ("DEGRADED", "fail", "fail"))
        # Setting the one variable by hand, as the recovery guide does, does not make a session managed.
        verdict, checks, _ = self.check(path, dict(self.clean, ROOTEDOPS_GH_MANAGED="1", PATH=env["PATH"]))
        self.assertEqual((verdict, checks["managed routing"]), ("DEGRADED", "fail"))
        nameless = {k: v for k, v in env.items() if k != "OMNIGENT_RUNNER_PRIMARY_SESSION_ID"}
        verdict, checks, _ = self.check(path, nameless)
        self.assertEqual((verdict, checks["session binding"]), ("UNVERIFIED", "unknown"))
        self.assertEqual(self.check(path, dict(env, OMNIGENT_RUNNER_PRIMARY_SESSION_ID="conv_other1"))[0],
                         "DEGRADED")
        # A gh that is not the RootedOps one could answer with a personal login.
        self.assertEqual(self.check(path, dict(env, PATH="/usr/bin:/bin"))[1]["One gh read"], "fail")

    def test_a_hand_recovered_assignment_is_never_reported_as_ready(self):
        path = self.workspace("hand")
        self.broker.bind("hand", "conv_ready1")
        run(path, "git", "fetch", "-q", "origin", env=self.clean)
        run(path, "git", "checkout", "-q", "-B", "main", "origin/main", env=self.clean)
        env = self.session_env(path, str(path))
        verdict, checks, _ = self.check(path, env)
        self.assertEqual((verdict, checks["approval"]), ("UNVERIFIED", "unknown"), checks)

    def test_only_this_sessions_agent_process_is_inspected(self):
        proc = self.root / "proc"
        for pid, name, session in ((11, "claude", "conv_mine"), (12, "bash", "conv_mine"), (13, "claude", "conv_other")):
            (proc / str(pid)).mkdir(parents=True)
            (proc / str(pid) / "cmdline").write_bytes(f"/usr/bin/{name}\0-p\0".encode())
            (proc / str(pid) / "environ").write_bytes(f"OMNIGENT_RUNNER_PRIMARY_SESSION_ID={session}\0".encode())
        self.assertEqual([(p, n) for p, n, _ in cl.harness_processes("conv_mine", proc)], [(11, "claude")])

    def test_a_failed_clone_says_why_and_can_be_retried(self):
        self.gh.sha = "b" * 40  # a commit the remote does not have
        pending = self.preview()
        plan = pending["plan"]
        self.approve(pending)
        Path(plan["workspace"]).mkdir(parents=True)
        path = plan["repositories"][ONE]["path"]
        done = self.clone(path)
        self.assertEqual(done.status, "failed")
        self.assertIn("checkout of the approved commit failed", done.error)
        self.assertIn("Nothing was left behind", done.error)
        self.assertFalse(Path(path).exists())
        self.assertEqual(cl.failure_detail(subprocess.CalledProcessError(
            1, "git", stderr=b"fatal: https://x-access-token:ghs_abc123@github.com/o/n refused ghs_abc123\n")),
            "fatal: https://github.com/o/n refused [redacted]")

    def test_unapproved_paths_and_repositories_are_not_cloned(self):
        pending = self.preview()
        plan = pending["plan"]
        self.approve(pending)
        Path(plan["workspace"]).mkdir(parents=True)
        for path, url in ((plan["workspace"] + "/Other", None),
                          (plan["repositories"][ONE]["path"], f"http://{self.host}/{TWO}.git")):
            done = self.clone(path, url)
            self.assertEqual(done.status, "failed")
            self.assertFalse(Path(path).exists())


class OperationsTests(unittest.TestCase):
    """The standard deployment, maintenance hold and recovery paths carry the launch settings."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.key = self.root / "etc/rootedops/github-broker/approval.pub.pem"
        self.key.parent.mkdir(parents=True)
        private = self.root / "private.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(private), "2048"], check=True, capture_output=True)
        subprocess.run(["openssl", "rsa", "-in", str(private), "-pubout", "-out", str(self.key)], check=True,
                       capture_output=True)
        self.key.chmod(0o644)
        self.section = {"issuer": "https://id.example/o/a/", "client_id": "c",
                        "authorization_endpoint": "https://id.example/authorize",
                        "token_endpoint": "https://id.example/token",
                        "redirect_uri": "https://omnigent.example/agentworks/launch",
                        "public_key": "/etc/rootedops/github-broker/approval.pub.pem", "approvers": ["subject-1"],
                        "hosts": {HOST_ID: "ai-rooted"}}

    def write(self, path, value, mode=0o600):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))
        path.chmod(mode)

    def test_deployment_writes_the_launch_section_once_and_keeps_the_rest(self):
        config = self.root / deploy.BROKER_CONFIG
        self.write(config, {"app_id": 7, "worker_accounts": ["ai-rooted"]})
        step = deploy.Deployment(role="root", install_root=self.root)
        self.assertEqual(step.check_launch_config()[0], "not_applicable")
        self.write(self.root / deploy.LAUNCH_SOURCE, self.section)
        self.assertEqual(step.check_launch_config()[0], "pending")
        step.apply_launch_config()
        self.assertEqual(step.check_launch_config()[0], "done")
        self.assertEqual(json.loads(config.read_text()), {"app_id": 7, "worker_accounts": ["ai-rooted"], "launch": self.section})
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.key.chmod(0o666)
        self.assertEqual(step.check_launch_config()[0], "blocked")

    def test_only_the_operators_own_store_holds_the_launch_page(self):
        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            return types.SimpleNamespace(returncode=len(calls) - 1, stdout="", stderr="refused")

        client = self.key  # any existing file
        self.assertIsNone(orch.hold_launch_page("hold-launches", self.root / "scratch.db", client=client,
                                                runner=runner))
        self.assertEqual(calls, [])
        args = ("hold-launches", orch.DEFAULT_DB, "--reason", "upgrade")
        self.assertEqual(orch.hold_launch_page(*args, client=client, runner=runner), "updated")
        self.assertIn("NOT updated", orch.hold_launch_page(*args, client=client, runner=runner))

    def test_recovery_captures_the_launch_settings_and_public_key(self):
        section = dict(self.section, public_key=str(self.key))
        path = self.root / "config.json"
        self.write(path, {"app_id": 7, "installation_id": 5, "private_key": "/etc/rootedops/github-app/k.pem",
                          "worker_accounts": ["ai-rooted"], "launch": section})
        output = self.root / "capture.json"
        recovery.capture_backup(config_path=path, state_dir=self.root / "state", output_path=output,
                                require_root=False)
        recovery.validate_backup_file(output)
        held = json.loads(output.read_text())["config"]
        self.assertEqual((held["launch"], held["launch_public_key_pem"]), (section, self.key.read_text()))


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
