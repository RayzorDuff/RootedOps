"""#317 GitHub App broker, worker client and #318 integration.

Deterministic and offline: GitHub's API is a fake, the broker is real (with
real peer credentials and /proc inspection) and Git transport is real, against
a local ``git http-backend`` that accepts only the broker's live tokens.
"""

import base64
import contextlib
import datetime as dt
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


br = _load("broker_under_test", SCRIPTS / "omnigent_github_broker.py")
cl = _load("client_under_test", SCRIPTS / "omnigent_github_client.py")
host = _load("host_under_test", SCRIPTS / "omnigent_github_host.py")
OMNIGENT = Path.home() / ".local/opt/omnigent-v0.24.0/bin/python"
Refused = br.Refused

ONE, TWO = "RayzorDuff/One", "RayzorDuff/Two"
UID = os.getuid()
INSTALLED = {"metadata": "read", "contents": "write", "issues": "write", "pull_requests": "write",
             "checks": "write", "actions": "write", "workflows": "write"}


class FakeGitHub:
    """Just enough of the App API: installation, scoped tokens, listing, revoke."""

    def __init__(self):
        self.repos = {ONE: 11, TWO: 22}
        self.granted = dict(INSTALLED)
        self.registered = dict(INSTALLED)
        self.account, self.app_id, self.suspended = "RayzorDuff", 7, None
        self.tokens, self.mints, self.count, self.fail = {}, [], 0, False
        self.lifetime = 3600
        self.clock = lambda: dt.datetime.now(dt.timezone.utc).timestamp()

    def __call__(self, path, token, method="GET", payload=None):
        if self.fail:
            raise Refused("GitHub API failed: HTTP 502")
        if path == "/app":
            return {"id": self.app_id, "permissions": self.registered}
        if path == "/app/installations/5":
            return {"account": {"login": self.account}, "app_id": self.app_id, "repository_selection": "selected",
                    "permissions": self.granted, "suspended_at": self.suspended}
        if method == "POST":
            if "repository_ids" in payload:
                names = [n for n, i in self.repos.items() if i in payload["repository_ids"]]
            else:
                names = [n for n in self.repos if n.split("/")[1] in payload["repositories"]]
            if not names:
                raise Refused("GitHub API POST failed: HTTP 422")
            self.count += 1
            value = f"ghs_synthetic_{self.count:04d}"
            self.tokens[value] = {"repos": {n: self.repos[n] for n in names}, "permissions": payload["permissions"]}
            self.mints.append(payload)
            expires = dt.datetime.fromtimestamp(self.clock() + self.lifetime, dt.timezone.utc)
            return {"token": value, "permissions": dict(payload["permissions"]),
                    "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "repositories": [{"id": i, "full_name": n} for n, i in self.tokens[value]["repos"].items()]}
        if path.startswith("/installation/repositories"):
            held = self.tokens[token]["repos"]
            return {"total_count": len(held), "repositories": [{"full_name": n, "id": i} for n, i in held.items()]}
        if method == "DELETE":
            self.tokens.pop(token, None)
            return {}
        raise AssertionError(path)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.gh = FakeGitHub()
        self.cwd, self.env = str(self.root / "home/a"), {}
        self.broker = self.make()

    def make(self, **kw):
        config = {"app_id": 7, "installation_id": 5, "private_key": "/nonexistent",
                  "worker_accounts": ["ai-rooted", "ai-dank"], "state_dir": str(self.root / "state"),
                  "run_dir": str(self.root / "run")}
        kw.setdefault("accounts", {"ai-rooted": UID or 1000, "ai-dank": (UID or 1000) + 1})
        kw.setdefault("process", lambda pid: (self.cwd, dict(self.env)))
        kw.setdefault("home_of", lambda name: str(self.root / "home"))
        broker = br.Broker(config, api=self.gh, sign=lambda: "jwt", **kw)
        self.addCleanup(broker.db.close)
        return broker

    def admin(self, op, **args):
        return self.broker.handle(0, 0, {"op": op, "args": args})

    def worker(self, op="credential", uid=None, **args):
        return self.broker.handle(uid or self.broker_uid(), 1, {"op": op, "args": args})

    def broker_uid(self):
        return next(u for u, n in self.broker.workers.items() if n == "ai-rooted")

    def authorize(self, repo=ONE, profiles=("develop", "issues"), accounts=("ai-rooted",)):
        return self.admin("authorize-repo", repository=repo, accounts=list(accounts), profiles=list(profiles))

    def assign(self, name="a", repos=None, **kw):
        return self.admin("assign", id=name, account=kw.pop("account", "ai-rooted"),
                          workspace=str(self.root / "home" / kw.pop("path", name)), repositories=repos or {ONE: ["develop"]}, **kw)

    def denied(self, text, fn, *args, **kw):
        with self.assertRaises(Refused) as ctx:
            fn(*args, **kw)
        self.assertIn(text, str(ctx.exception))


class AuthorizationTests(Base):
    def test_repository_identity_is_discovered_and_diagnosed(self):
        self.assertEqual(self.authorize()["id"], 11)
        self.denied("not accessible to the App installation", self.authorize, "RayzorDuff/Missing")
        self.denied("another owner", self.authorize, "Someone/One")
        self.assertEqual(self.gh.tokens, {})  # discovery tokens are revoked at once

    def test_wrong_app_owner_or_suspension_fails_closed(self):
        for name, value, text in (("app_id", 8, "App ID"), ("account", "Other", "owner"),
                                  ("suspended", "2026-01-01", "suspended")):
            old = getattr(self.gh, name)
            setattr(self.gh, name, value)
            self.denied(text, self.authorize)
            setattr(self.gh, name, old)

    def test_installation_visibility_is_not_authorization(self):
        self.authorize()
        self.assign()
        self.denied("not part of this assignment", self.worker, repository=TWO)
        self.denied("not authorized", self.assign, "b", {TWO: ["read"]})
        self.denied("does not authorize: actions", self.assign, "b", {ONE: ["actions"]})
        self.denied("is not authorized for", self.assign, "b", account="ai-dank")

    def test_only_operators_administer_and_only_workers_get_credentials(self):
        self.denied("Only an operator", self.broker.handle, self.broker_uid(), 1, {"op": "list"})
        self.denied("Only a configured worker", self.broker.handle, 4242, 1, {"op": "credential"})
        self.denied("cannot also be an operator", self.broker_with_operator)

    def broker_with_operator(self):
        br.Broker({"worker_accounts": ["w"], "operator_accounts": ["w"]})

    def test_permissions_follow_the_profile(self):
        self.authorize(profiles=("develop", "issues", "review", "actions"))
        expected = {"read": {}, "develop": {"contents": "write", "pull_requests": "write"},
                    "issues": {"issues": "write"}, "review": {"pull_requests": "write", "checks": "write"},
                    "actions": {"actions": "write"}}
        for i, (profile, writes) in enumerate(expected.items()):
            self.assign(f"p{i}", {ONE: [profile]})
            self.cwd = str(self.root / "home" / f"p{i}")
            self.worker()
            permissions = self.gh.mints[-1]["permissions"]
            self.assertEqual({k: v for k, v in permissions.items() if v == "write"}, writes, profile)
            self.assertEqual(self.gh.mints[-1]["repository_ids"], [11])
            self.assertNotIn("administration", permissions)
            self.assertNotIn("workflows", permissions)

    def test_missing_app_permission_is_reported_not_downgraded(self):
        self.gh.granted["contents"] = "read"  # the interim App setup
        self.authorize()
        self.assign()
        self.cwd = str(self.root / "home/a")
        self.denied("lacks contents:write", self.worker)

    def test_multi_repository_tokens_are_separate(self):
        self.authorize()
        self.authorize(TWO, profiles=("read",))
        self.assign("a", {ONE: ["develop"], TWO: ["read"]})
        self.cwd = str(self.root / "home/a")
        one, two = self.worker(repository=ONE), self.worker(repository=TWO)
        self.assertNotEqual(one["token"], two["token"])
        self.assertEqual(self.gh.tokens[two["token"]]["permissions"]["contents"], "read")
        self.assertEqual(self.worker()["repository"], ONE)  # primary


class AdditiveAuthorizationTests(Base):
    """#339: authorizing again adds; only an explicit withdrawal or replacement removes."""

    def state(self, name):
        return next(i["state"] for i in self.admin("list")["assignments"] if i["id"] == name)

    def setUp(self):
        super().setUp()
        self.authorize(accounts=("ai-rooted",))
        self.assign("first")

    def test_concurrent_updates_lose_nothing(self):
        api = self.broker.api

        def slow(*args, **kw):  # widen the window between reading the authorization and writing it
            time.sleep(0.01)
            return api(*args, **kw)

        self.broker.api = slow
        wanted = [(("ai-dank",), ("read",)), (("ai-rooted",), ("contents",)), (("ai-rooted",), ("issues",)),
                  (("ai-dank",), ("workflows",))] * 3
        threads = [threading.Thread(target=self.authorize, kwargs={"accounts": a, "profiles": p}) for a, p in wanted]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        entry = self.admin("list")["repositories"][ONE]
        self.assertEqual(entry["accounts"], ["ai-dank", "ai-rooted"])
        self.assertTrue({"contents", "issues", "pulls", "workflows"} <= set(entry["capabilities"]), entry)
        self.assertEqual(self.state("first"), "active")

    def test_adding_an_account_preserves_the_other_and_its_assignment(self):
        out = self.authorize(accounts=("ai-dank",), profiles=("read",))
        self.assertEqual(out["accounts"], ["ai-dank", "ai-rooted"])
        self.assertIn("pulls", out["capabilities"])
        self.assertEqual((out["applied"], out["affected_assignments"], self.state("first")), (True, [], "active"))
        self.assertEqual(self.admin("list")["eligible_unassigned"][ONE], ["ai-dank"])

    def test_repeating_an_authorization_changes_nothing(self):
        before = len(self.admin("audit")["audit"])
        out = self.authorize()
        self.assertEqual((out["changed"], out["applied"]), (False, False))
        self.assertEqual(len([e for e in self.admin("audit")["audit"][before:] if e["event"].startswith("repos")]), 0)

    def test_replacement_previews_then_revokes_only_what_it_removes(self):
        self.authorize(accounts=("ai-dank",))
        self.assign("second", account="ai-dank")
        args = {"repository": ONE, "accounts": ["ai-dank"], "profiles": ["develop", "issues"], "replace": True}
        preview = self.admin("authorize-repo", dry_run=True, **args)
        self.assertEqual((preview["removed"]["accounts"], preview["affected_assignments"], preview["applied"]),
                         (["ai-rooted"], ["first"], False))
        self.assertEqual(self.state("first"), "active")
        self.admin("authorize-repo", **args)
        self.assertEqual((self.state("first"), self.state("second")), ("revoked", "active"))
        self.authorize()  # restoring eligibility must not revive the revoked assignment
        self.assertEqual(self.state("first"), "revoked")
        with self.assertRaises(Refused):
            self.admin("resume", id="first")

    def test_withdrawal_removes_named_access_and_is_audited(self):
        self.authorize(accounts=("ai-dank",))
        out = self.admin("withdraw-repo", repository=ONE, profiles=["pulls"], reason="done")
        self.assertNotIn("pulls", out["capabilities"])
        self.assertEqual((out["accounts"], self.state("first")), (["ai-dank", "ai-rooted"], "revoked"))
        event = [e for e in self.admin("audit")["audit"] if e["event"] == "repository_authorized"][-1]["detail"]
        self.assertEqual((event["reason"], event["affected_assignments"], event["operator_uid"]), ("done", ["first"], 0))
        self.assertIn("pulls", event["before"]["capabilities"])
        self.denied("deauthorize-repo", self.admin, "withdraw-repo", repository=ONE,
                    accounts=["ai-dank", "ai-rooted"])

    def test_a_replaced_repository_identity_is_not_merged(self):
        self.gh.repos[ONE] = 99
        self.denied("different repository", self.authorize, accounts=("ai-dank",))


class GrantTests(Base):
    def setUp(self):
        super().setUp()
        self.authorize()
        self.authorize(TWO)

    def grant(self, name="a", repos=None, **kw):
        return self.admin("grant", id=name, account=kw.pop("account", "ai-rooted"),
                          workspace=str(self.root / "home" / kw.pop("path", name)),
                          repositories=repos or {ONE: ["develop", "issues"], TWO: ["read"]}, **kw)

    def test_preview_has_no_assignment_or_token_and_preserves_policy(self):
        before = self.admin("list")
        plan = self.grant(session_id="lc_session")
        self.assertEqual(plan["action"], "create")
        self.assertEqual(plan["state"], "planned")
        self.assertTrue(plan["preview"])
        self.assertEqual(plan["session_id"], "lc_session")
        self.assertEqual(self.admin("list"), before)
        self.assertFalse(self.broker.tokens)

    def test_apply_binds_immediately_and_is_idempotent(self):
        before = self.admin("list")["repositories"]
        result = self.grant(session_id="lc_session", apply=True)
        self.assertEqual(result["state"], "active")
        self.assertEqual(result["session_id"], "lc_session")
        self.assertEqual(self.admin("list")["repositories"], before)
        self.assertEqual(self.grant(session_id="lc_session", apply=True), result)
        self.env = {"OMNIGENT_SESSION_ID": "wrong_session"}
        self.denied("another session", self.worker, repository=ONE)
        self.env = {"OMNIGENT_SESSION_ID": "lc_session"}
        self.assertNotEqual(self.worker(repository=ONE)["token"], self.worker(repository=TWO)["token"])
        self.denied("bound to another", self.grant, session_id="different_session", apply=True)
        self.denied("bound to another", self.grant, "b", session_id="lc_session", apply=True)
        self.assertEqual(len(self.admin("list")["assignments"]), 1)

    def test_new_worker_pending_then_bound_preserves_expiry(self):
        pending = self.grant(pending_session=True, apply=True)
        self.assertIsNone(pending["session_id"])
        plan = self.grant(session_id="new_session")
        self.assertEqual(plan["action"], "bind")
        self.assertIsNone(self.admin("list")["assignments"][0]["session_id"])
        bound = self.grant(session_id="new_session", apply=True)
        self.assertEqual(bound["session_id"], "new_session")
        self.assertEqual(bound["expires_at"], pending["expires_at"])

    def test_refuses_missing_authorization_and_invalid_scope(self):
        self.denied("not authorized", self.grant, repos={"RayzorDuff/Missing": ["read"]},
                    session_id="lc_session", apply=True)
        self.denied("not authorized for", self.grant, account="ai-dank", session_id="lc_session", apply=True)
        self.denied("does not authorize", self.grant, repos={ONE: ["actions"]}, session_id="lc_session", apply=True)
        self.denied("Invalid session", self.grant, session_id="bad!", apply=True)
        self.denied("Specify either", self.grant, apply=True)
        self.denied("Specify either", self.grant, pending_session=True, session_id="lc_session", apply=True)
        self.assertFalse(self.admin("list")["assignments"])

    def test_preserves_unrelated_and_refuses_overlap_ended_or_changed(self):
        other = self.assign("other", {ONE: ["read"]})
        first = self.grant(session_id="lc_session", apply=True)
        self.denied("overlaps", self.grant, "new", path="a/child", session_id="another", apply=True)
        self.denied("other settings", self.grant, repos={ONE: ["read"]}, session_id="lc_session", apply=True)
        self.admin("revoke", id="a")
        self.denied("has ended", self.grant, session_id="lc_session", apply=True)
        self.assertEqual(next(x for x in self.admin("list")["assignments"] if x["id"] == "other"), other)
        self.assertEqual(first["session_id"], "lc_session")

    def test_worker_cannot_preview_or_grant(self):
        self.denied("Only an operator", self.worker, "grant", id="a")

    def test_cli_requires_explicit_mode_and_apply(self):
        parser = br.build_parser()
        base = ["grant", "a", "--account", "ai-rooted", "--workspace", "/home/ai-rooted/project",
                "--repository", ONE + "=develop,issues"]
        args = parser.parse_args(base + ["--session-id", "lc_session"])
        self.assertFalse(args.apply)
        self.assertEqual(args.session_id, "lc_session")
        args = parser.parse_args(base + ["--pending-session", "--apply"])
        self.assertTrue(args.pending_session and args.apply)


class SessionTests(Base):
    def setUp(self):
        super().setUp()
        self.authorize()
        self.authorize(TWO)
        self.assign("a", {ONE: ["develop"]})
        self.assign("b", {TWO: ["read"]})

    def at(self, name, session=None, **env):
        self.cwd = str(self.root / "home" / name / "src")
        self.env = dict(env, **({"OMNIGENT_TERMINAL_LAUNCH_SESSION_ID": session} if session else {}))

    def test_concurrent_sessions_get_only_their_own_credentials(self):
        self.admin("bind", id="a", session_id="conv_a")
        self.admin("bind", id="b", session_id="conv_b")
        self.at("a", "conv_a")
        self.assertEqual(self.gh.tokens[self.worker()["token"]]["permissions"]["contents"], "write")
        self.denied("not part of this assignment", self.worker, repository=TWO)
        self.at("b", "conv_b")
        self.assertEqual(self.gh.tokens[self.worker()["token"]]["permissions"]["contents"], "read")
        # A read-only session that changes into the writer's directory is refused.
        self.at("a", "conv_b")
        self.denied("belongs to another", self.worker)

    def test_session_evidence_for_each_harness(self):
        self.admin("bind", id="a", session_id="conv_a")
        self.at("elsewhere", CODEX_HOME=f"/h/.omnigent/codex-native/{br.codex_home_key('conv_a')}/codex-home")
        self.assertEqual(self.worker()["repository"], ONE)
        self.at("elsewhere", OMNIGENT_SESSION_ID="conv_a")
        self.assertEqual(self.worker()["repository"], ONE)
        self.at("a", OMNIGENT_TERMINAL_LAUNCH_SESSION_ID="conv_sub", OMNIGENT_RUNNER_PRIMARY_SESSION_ID="conv_a")
        self.assertEqual(self.worker()["repository"], ONE)

    def test_account_alone_authorizes_nothing(self):
        self.at("unassigned")
        self.denied("No assignment", self.worker)

    def test_cancel_one_keeps_the_other(self):
        self.at("a")
        first = self.worker()["token"]
        self.at("b")
        second = self.worker()["token"]
        self.admin("revoke", id="a")
        self.assertNotIn(first, self.gh.tokens)
        self.assertIn(second, self.gh.tokens)
        self.at("a")
        self.denied("revoked", self.worker)

    def test_exclusive_isolation_and_overlap(self):
        self.denied("overlaps", self.assign, "inner", path="a/inner")
        self.denied("Exclusive isolation", self.assign, "c", isolation="exclusive")
        self.admin("revoke", id="a")
        self.admin("revoke", id="b")
        self.assign("c", isolation="exclusive")
        self.denied("Exclusive isolation", self.assign, "d")
        self.denied("inside the worker's home", self.admin, "assign", id="x", account="ai-dank",
                    workspace="/etc", repositories={ONE: []})

    def test_withdrawn_authorization_and_suspension(self):
        self.at("a")
        token = self.worker()["token"]
        self.admin("suspend", id="a")
        self.assertNotIn(token, self.gh.tokens)
        self.denied("suspended", self.worker)
        self.admin("resume", id="a")
        token = self.worker()["token"]
        self.admin("withdraw-repo", repository=ONE, profiles=["contents", "pulls", "issues"])  # narrowed
        self.assertNotIn(token, self.gh.tokens)
        self.denied("revoked", self.worker)
        self.at("b")
        self.worker()
        self.admin("deauthorize-repo", repository=TWO)
        self.assertEqual(self.gh.tokens, {})


class LifetimeTests(Base):
    def setUp(self):
        super().setUp()
        self.now = self.gh.clock()
        self.gh.clock = lambda: self.now
        self.broker = self.make(clock=lambda: self.now)
        # verify_scope compares with the wall clock, so stay within it.
        self.authorize()
        self.assign(hours=1)
        self.cwd = str(self.root / "home/a")

    def test_renews_near_expiry_and_stops_at_assignment_expiry(self):
        first = self.worker()["token"]
        self.assertEqual(self.worker()["token"], first)
        self.broker.tokens[("a", ONE)] = (first, self.now + 60)
        second = self.worker()["token"]
        self.assertNotEqual(second, first)
        self.assertNotIn(first, self.gh.tokens)
        self.now += 3601
        self.denied("expired", self.worker)
        self.assertEqual(self.gh.tokens, {})

    def test_restart_revokes_leftovers_and_reissues(self):
        token = self.worker()["token"]
        kept = self.root / "run/tokens.json"
        self.assertEqual((kept.stat().st_mode & 0o777, json.loads(kept.read_text())), (0o600, [token]))
        self.broker = self.make(clock=lambda: self.now)  # killed, then restarted
        self.assertNotIn(token, self.gh.tokens)
        self.assertNotEqual(self.worker()["token"], token)
        self.broker.shutdown()
        self.assertEqual(self.gh.tokens, {})

    def test_state_restored_on_another_machine_revives_no_assignment(self):
        self.broker.db.execute("UPDATE meta SET value='original' WHERE key='machine'")
        self.broker = self.make(clock=lambda: self.now, machine="original")
        self.worker()
        self.broker = self.make(clock=lambda: self.now, machine="rebuilt")
        self.denied("revoked", self.worker)
        self.assertEqual(self.admin("list")["repositories"][ONE]["id"], 11)  # policy survives

    def test_nothing_persistent_or_audited_holds_a_token(self):
        token = self.worker()["token"]
        stored = b"".join(p.read_bytes() for p in (self.root / "state").iterdir())
        self.assertNotIn(token.encode(), stored)
        self.assertNotIn(token, json.dumps([self.admin(op) for op in ("audit", "list", "leases",
                                                                      "export-policy", "health")]))

    def test_policy_export_import_redetects_replaced_repositories(self):
        policy = self.admin("export-policy")
        self.admin("deauthorize-repo", repository=ONE)
        self.assertEqual(self.admin("import-policy", policy=policy)["imported"], [ONE])
        self.gh.repos[ONE] = 999
        self.denied("different repository", self.admin, "import-policy", policy=policy)


class GitHandler(http.server.BaseHTTPRequestHandler):
    """git http-backend behind Basic auth that only the broker's live tokens pass."""

    def log_message(self, *args):
        pass

    def serve(self):
        path, _, query = self.path.partition("?")
        name = "/".join(path.strip("/").split("/")[:2]).removesuffix(".git")
        auth = self.headers.get("Authorization", "")
        held = None
        if auth.startswith("Basic "):
            user, _, token = base64.b64decode(auth[6:]).decode().partition(":")
            held = self.server.github.tokens.get(token) if user == "x-access-token" else None
        push = "git-receive-pack" in self.path
        if not held or name not in held["repos"] or (push and held["permissions"]["contents"] != "write"):
            self.send_response(403 if held else 401)
            self.send_header("WWW-Authenticate", 'Basic realm="fake"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        env = {"PATH": "/usr/bin:/bin", "GIT_PROJECT_ROOT": self.server.root, "GIT_HTTP_EXPORT_ALL": "1",
               "PATH_INFO": path, "QUERY_STRING": query, "REQUEST_METHOD": self.command, "REMOTE_USER": "x",
               "CONTENT_TYPE": self.headers.get("Content-Type", ""), "CONTENT_LENGTH": str(len(body))}
        env["ROOTEDOPS_WORKFLOWS"] = held["permissions"].get("workflows", "")
        if self.headers.get("Content-Encoding"):
            env["HTTP_CONTENT_ENCODING"] = self.headers["Content-Encoding"]
        if self.headers.get("Git-Protocol"):
            env["GIT_PROTOCOL"] = self.headers["Git-Protocol"]
        out = subprocess.run(["git", "http-backend"], input=body, capture_output=True, env=env, check=True).stdout
        head, _, payload = out.partition(b"\r\n\r\n")
        lines = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        self.send_response(int(lines.pop("Status", "200").split()[0]))
        for key, value in lines.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = serve


def run(cwd, *args, env=None, check=True, **kw):
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=check, timeout=60, **kw)


class NativeGitTests(Base):
    """Ordinary git and gh commands, through a real socket with real peer credentials."""

    def setUp(self):
        super().setUp()
        if UID == 0:
            self.skipTest("the test user stands in for a worker, so it cannot be root")
        self.home = self.root / "home"
        self.home.mkdir(exist_ok=True)
        self.home.chmod(0o700)
        self.broker = self.make(accounts={"ai-rooted": UID, "ai-dank": UID + 1}, process=br.read_process)
        sock = self.root / "broker.sock"
        server = br.Server(sock, self.broker)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        served = self.root / "served"
        bare = served / "RayzorDuff" / "One.git"
        bare.mkdir(parents=True)
        self.clean = {"PATH": "/usr/bin:/bin", "HOME": str(self.home), "GIT_TERMINAL_PROMPT": "0",
                      "GIT_AUTHOR_NAME": "f", "GIT_AUTHOR_EMAIL": "f@example.invalid",
                      "GIT_COMMITTER_NAME": "f", "GIT_COMMITTER_EMAIL": "f@example.invalid"}
        run(bare, "git", "init", "-q", "--bare", "-b", "main", env=self.clean)
        run(bare, "git", "config", "http.receivepack", "true", env=self.clean)
        # Stands in for GitHub, which refuses workflow-file changes without the workflows permission.
        hook = bare / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nwhile read old new ref; do\n"
                        '  case "$old" in 000000*) old=main;; esac\n'
                        '  if git diff --name-only "$old" "$new" | grep -q "^.github/workflows/" '
                        '&& [ "$ROOTEDOPS_WORKFLOWS" != write ]; then\n'
                        '    echo "refusing to update workflow without workflows permission" >&2; exit 1\n'
                        "  fi\ndone\n")
        hook.chmod(0o755)
        seed = self.root / "seed"
        run(self.root, "git", "clone", "-q", str(bare), str(seed), env=self.clean)
        (seed / "a").write_text("a")
        for args in (["add", "a"], ["commit", "-qm", "a"], ["push", "-q", "origin", "HEAD:main"]):
            run(seed, "git", *args, env=self.clean)

        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHandler)
        web.github, web.root = self.gh, str(served)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.host = f"127.0.0.1:{web.server_port}"

        # The installed client, pointed at the test broker and server.
        fake_gh = self.root / "real-gh"
        fake_gh.write_text("#!/usr/bin/python3\nimport json,os,sys\n"
                           "print(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ)}))\n")
        fake_gh.chmod(0o755)
        launcher = textwrap.dedent(f"""\
            #!{sys.executable}
            import importlib.util, sys
            spec = importlib.util.spec_from_file_location("c", {str(SCRIPTS / 'omnigent_github_client.py')!r})
            c = importlib.util.module_from_spec(spec); spec.loader.exec_module(c)
            c.SOCKET, c.HOST, c.SCHEME, c.REAL_GH = {str(sock)!r}, {self.host!r}, "http", {str(fake_gh)!r}
            c.HELPER, c.SHIMS = {str(self.root / 'libexec/git-credential-rootedops')!r}, {str(self.root / 'libexec/shims')!r}
            sys.exit(c.main(program=PROGRAM))
            """)
        libexec = self.root / "libexec"
        (libexec / "shims").mkdir(parents=True)
        for path, program in (("git-credential-rootedops", "git-credential-rootedops"), ("shims/gh", "gh"),
                              ("claude", "claude")):
            script = libexec / path
            script.write_text(launcher.replace("PROGRAM", repr(program)))
            script.chmod(0o755)
        self.libexec = libexec
        for name, value in (("HELPER", str(libexec / "git-credential-rootedops")), ("SHIMS", str(libexec / "shims")),
                            ("HOST", self.host), ("SCHEME", "http")):
            self.addCleanup(setattr, cl, name, getattr(cl, name))
            setattr(cl, name, value)
        self.authorize(profiles=("develop",))

    def workspace(self, name="t1", profile="develop", global_config=""):
        path = self.home / name
        path.mkdir()
        self.assign(name, {ONE: [profile]})
        # A user-level rewrite to a deploy-key alias, as on the current workers.
        (self.home / ".gitconfig").write_text(global_config or
                                              f'[url "git@alias:{ONE}.git"]\n\tinsteadOf = http://{self.host}/{ONE}.git\n')
        run(path, "git", "init", "-q", "-b", "main", env=self.clean)
        run(path, "git", "remote", "add", "origin", f"http://{self.host}/{ONE}.git", env=self.clean)
        # setup() accepts the URL as written; the rewrite above must not take effect afterwards.
        cl.setup(path, ONE)
        return path

    def test_clone_fetch_pull_ls_remote_and_push(self):
        path = self.workspace()
        for args in (["ls-remote", "origin"], ["fetch", "-q", "origin"], ["checkout", "-q", "-B", "main",
                                                                          "origin/main"], ["pull", "-q"]):
            run(path, "git", *args, env=self.clean)
        (path / "b").write_text("b")
        for args in (["add", "b"], ["commit", "-qm", "b"], ["push", "-q", "origin", "HEAD:feature/x"]):
            run(path, "git", *args, env=self.clean)
        self.assertIn("feature/x", run(path, "git", "ls-remote", "origin", env=self.clean).stdout)
        token = next(iter(self.gh.tokens))
        for item in (path / ".git").rglob("*"):
            if item.is_file():
                self.assertNotIn(token.encode(), item.read_bytes(), item)
        self.assertNotIn(token, (self.home / ".gitconfig").read_text())

    def test_read_only_assignment_cannot_push_and_revocation_stops_access(self):
        path = self.workspace(profile="read")
        run(path, "git", "fetch", "-q", "origin", env=self.clean)
        run(path, "git", "checkout", "-q", "-B", "main", "origin/main", env=self.clean)
        self.assertNotEqual(run(path, "git", "push", "origin", "HEAD:feature/y", env=self.clean,
                                check=False).returncode, 0)
        self.admin("revoke", id="t1")
        failed = run(path, "git", "fetch", "origin", env=self.clean, check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("revoked", failed.stderr)

    def test_session_environment_overrides_ssh_remotes_and_personal_logins(self):
        path = self.home / "omnigent-workspaces/managed/t2"
        path.mkdir(parents=True)
        self.admin("assign", id="t2", account="ai-rooted", workspace=str(path), repositories={ONE: ["develop"]})
        (self.home / ".gitconfig").write_text("[user]\n\tname = Worker\n\temail = w@example.invalid\n"
                                              "[credential]\n\thelper = !echo password=personal\n")
        env = dict(self.clean, SSH_AUTH_SOCK="/tmp/agent", GH_TOKEN="personal", GITHUB_TOKEN="personal")
        managed = cl.managed_environment(path, env, self.root / "session")
        self.assertEqual((managed.get("GH_TOKEN"), managed.get("GITHUB_TOKEN"), managed.get("SSH_AUTH_SOCK")),
                         (None, None, None))
        self.assertEqual(managed["GIT_SSH_COMMAND"], "/bin/false")
        self.assertEqual(managed["ENABLE_CLAUDEAI_MCP_SERVERS"], "false")
        self.assertEqual(managed["CLAUDE_CODE_SKIP_PLUGIN_MCP_SERVERS"], "1")
        self.assertTrue(managed["PATH"].startswith(str(self.libexec / "shims")))
        config = Path(managed["GIT_CONFIG_GLOBAL"]).read_text()
        self.assertIn("insteadOf = git@", config)
        self.assertNotIn("echo password", config)
        run(path, "git", "init", "-q", env=managed)
        out = run(path, "git", "ls-remote", f"http://{self.host}/{ONE}.git", env=managed).stdout
        self.assertIn("refs/heads/main", out)

    def test_gh_uses_the_assignment_token_and_never_a_personal_login(self):
        path = self.workspace()
        env = dict(self.clean, GH_TOKEN="personal", GITHUB_TOKEN="personal", GH_CONFIG_DIR="/home/x/.config/gh")
        gh = str(self.libexec / "shims/gh")
        seen = json.loads(run(path, gh, "issue", "list", env=env).stdout)
        self.assertIn(seen["env"]["GH_TOKEN"], self.gh.tokens)
        self.assertNotIn("GITHUB_TOKEN", seen["env"])
        self.assertNotIn(seen["env"]["GH_TOKEN"], " ".join(seen["argv"]))
        self.assertFalse(Path(seen["env"]["GH_CONFIG_DIR"]).exists())  # private and removed
        for argv, text in ((["auth", "login"], "gh auth is not used"), (["pr", "merge", "1"], "operator"),
                           (["issue", "list", "-R", TWO], "not part of this assignment")):
            refused = run(path, gh, *argv, env=env, check=False)
            self.assertEqual((refused.returncode, refused.stdout), (4, ""), argv)
            self.assertIn(text, refused.stderr)
        self.admin("revoke", id="t1")
        self.assertEqual(run(path, gh, "issue", "list", env=env, check=False).stdout, "")
        # Outside a managed directory nothing changes.
        other = json.loads(run(self.root, gh, "issue", "list", env=env).stdout)
        self.assertEqual(other["env"]["GH_TOKEN"], "personal")

    def test_workflow_files_need_the_explicit_capability(self):
        def push(path, branch):
            run(path, "git", "fetch", "-q", "origin", env=self.clean)
            run(path, "git", "checkout", "-q", "-B", branch, "origin/main", env=self.clean)
            (path / ".github/workflows").mkdir(parents=True, exist_ok=True)
            (path / ".github/workflows/ci.yml").write_text("on: push\n")
            run(path, "git", "add", ".github", env=self.clean)
            run(path, "git", "commit", "-qm", "ci", env=self.clean)
            return run(path, "git", "push", "origin", f"HEAD:{branch}", env=self.clean, check=False)

        denied = push(self.workspace("dev"), "feature/dev")
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("without workflows permission", denied.stderr)
        self.authorize(profiles=("develop", "workflows"))
        self.admin("revoke", id="dev")
        allowed = push(self.workspace("flows", profile="workflows"), "feature/flows")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(self.gh.mints[-1]["permissions"]["workflows"], "write")

    def test_nested_directories_and_added_worktrees(self):
        path = self.workspace()
        run(path, "git", "fetch", "-q", "origin", env=self.clean)
        run(path, "git", "checkout", "-q", "-B", "main", "origin/main", env=self.clean)
        nested = path / "a-dir/b"
        nested.mkdir(parents=True)
        gh = str(self.libexec / "shims/gh")
        for argv in (["issue", "list"], ["api", "repos/{owner}/{repo}"], ["run", "view", "1"]):
            seen = json.loads(run(nested, gh, *argv, env=self.clean).stdout)
            self.assertIn(seen["env"]["GH_TOKEN"], self.gh.tokens)
        run(nested, "git", "fetch", "-q", "origin", env=self.clean)
        # A worktree added elsewhere is still managed and is not covered by the assignment.
        run(path, "git", "worktree", "add", "-q", "-b", "side", str(self.home / "side"), env=self.clean)
        self.assertTrue(cl.is_managed(self.home / "side", {}))
        refused = run(self.home / "side", "git", "fetch", "origin", env=self.clean, check=False)
        self.assertIn("No assignment", refused.stderr)

    def test_session_keeps_its_own_assignment_in_any_directory(self):
        writer = self.workspace("writer")
        reader = self.workspace("reader", profile="read")
        session = dict(self.clean, ROOTEDOPS_GH_WORKSPACE=str(reader), ROOTEDOPS_GH_MANAGED="1")
        gh = str(self.libexec / "shims/gh")
        for directory in (reader, writer, self.root):
            seen = json.loads(run(directory, gh, "api", f"repos/{ONE}", env=session).stdout)
            self.assertEqual(self.gh.tokens[seen["env"]["GH_TOKEN"]]["permissions"]["contents"], "read", directory)
        self.admin("revoke", id="reader")
        self.assertEqual(run(writer, gh, "api", f"repos/{ONE}", env=session, check=False).returncode, 4)

    def test_gh_argument_forms(self):
        path = self.workspace()
        gh = str(self.libexec / "shims/gh")
        for argv in (["pr", "view", f"https://{self.host}/{TWO}/pull/1"], ["-R", TWO, "pr", "merge", "1"],
                     ["pr", "-R", ONE, "merge", "1"], ["issue", "comment", "1", "--repo", TWO, "-b", "x"]):
            self.assertEqual(run(path, gh, *argv, env=self.clean, check=False).returncode, 4, argv)
        self.admin("revoke", id="t1")
        local = json.loads(run(path, gh, "--version", env=dict(self.clean, GH_TOKEN="personal")).stdout)
        self.assertNotIn("GH_TOKEN", local["env"])

    @unittest.skipUnless(Path("/usr/bin/gh").exists() and shutil.which("openssl"), "needs gh and openssl")
    def test_real_gh_sends_only_the_broker_token(self):
        """The installed gh, with its real API host answered by a local TLS proxy."""
        path = self.workspace()
        with self.github_proxy() as (env, seen):
            personal = self.home / ".config/gh"
            personal.mkdir(parents=True)
            (personal / "hosts.yml").write_text("github.com:\n    oauth_token: gho_synthetic_personal\n"
                                                "    user: someone\n    git_protocol: https\n")
            launcher = self.libexec / "real-shim"
            launcher.write_text((self.libexec / "shims/gh").read_text().replace(str(self.root / "real-gh"),
                                                                                 "/usr/bin/gh"))
            launcher.chmod(0o755)
            env = dict(self.clean, **env)
            for argv in (["api", f"repos/{ONE}"], ["api", "-X", "POST", f"repos/{ONE}/issues/1/comments",
                                                     "-f", "body=hello"],
                         ["api", "-X", "PATCH", f"repos/{ONE}/pulls/1", "-f", "title=t"]):
                out = run(path, str(launcher), *argv, env=env, check=False)
                self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual([m for m, _, _ in seen], ["GET", "POST", "PATCH"])
            for _method, _path, auth in seen:
                self.assertIn(auth.split()[-1], self.gh.tokens)
            # Calling /usr/bin/gh directly inside a managed session finds no login at all.
            managed = cl.managed_environment(path, env, self.root / "session")
            direct = run(path, "/usr/bin/gh", "api", f"repos/{ONE}", env=managed, check=False)
            self.assertNotEqual(direct.returncode, 0)
            self.assertEqual(len(seen), 3)
            # The same call without the managed environment would have used the personal login.
            run(path, "/usr/bin/gh", "api", f"repos/{ONE}", env=env)
            self.assertIn("gho_synthetic_personal", seen[-1][2])

    @contextlib.contextmanager
    def github_proxy(self):
        pem = self.root / "tls.pem"
        key = self.root / "tls.key"
        run(self.root, "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-keyout",
            str(key), "-out", str(pem), "-subj", "/CN=api.github.com", "-addext",
            "subjectAltName=DNS:api.github.com")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pem, key)
        seen = []

        class Api(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append((self.command, self.path, self.headers.get("Authorization", "")))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = do_POST = do_PATCH = answer

        class Proxy(Api):
            def do_CONNECT(self):
                if self.path != "api.github.com:443":
                    self.send_error(403)
                    return
                self.send_response(200)
                self.end_headers()
                tls = context.wrap_socket(self.connection, server_side=True)
                Api(tls, self.client_address, self.server)
                tls.close()
                self.close_connection = True

        proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{proxy.server_port}"
        previous = cl.HOST
        cl.HOST = "github.com"
        try:
            # The shim launcher pins the test host; point it at github.com for this test.
            shim = self.libexec / "shims/gh"
            shim.write_text(shim.read_text().replace(repr(self.host), repr("github.com")))
            yield {"HTTPS_PROXY": url, "SSL_CERT_FILE": str(pem)}, seen
        finally:
            cl.HOST = previous
            proxy.shutdown()
            proxy.server_close()

    def test_provisioner_clones_with_assignment_credentials_and_cleanup_can_verify(self):
        ws = _load("cleanup_under_test", SCRIPTS / "ai_workspace_cleanup.py")
        ws.APP_CREDENTIAL_HELPER = str(self.libexec / "git-credential-rootedops")
        path = Path(ws.app_workspace_path(str(self.home / "omnigent-workspaces"), "att-1", ONE))
        self.admin("assign", id="att-1", account="ai-rooted", workspace=str(path), repositories={ONE: ["develop"]})
        sha = run(self.root / "seed", "git", "rev-parse", "HEAD", env=self.clean).stdout.strip()
        policy = ws.load_policy(None, "ai-rooted", str(self.home))
        registry = self.home / "registry.json"
        request = {"attempt_id": "att-1", "task_id": "t", "repository": ONE, "base_sha": sha, "branch": "feature/p",
                   "existing_branch": False, "write_access": True, "omnigent_host_name": "ai-rooted",
                   "request_digest": "0" * 64}
        kw = {"account": "ai-rooted", "home": str(self.home), "expected_uid": UID, "policy": policy,
              "registry_path": registry, "clone_url": f"http://x-access-token@{self.host}/{ONE}.git"}
        first = ws._provision_app_clone(request, **kw)
        self.assertEqual((first["path"], first["head_rev"], first["authorization"]["write"]),
                         (str(path), sha, "verified_push_dry_run"))
        self.assertEqual(ws._provision_app_clone(request, **kw)["worktree_status"], "already_exists")
        env = ws.git_env("ai-rooted", str(self.home))
        self.assertTrue(ws._collect_ls_remote_heads(str(path), "origin", env, 60)[0])
        self.admin("revoke", id="att-1")
        self.assertFalse(ws._collect_ls_remote_heads(str(path), "origin", env, 60)[0])
        self.admin("assign", id="att-1.cleanup", account="ai-rooted", workspace=str(path),
                   repositories={ONE: ["read"]}, hours=1)
        self.assertTrue(ws._collect_ls_remote_heads(str(path), "origin", env, 60)[0])

    def test_existing_linked_worktree_keeps_shared_config(self):
        base = self.home / "base"
        run(self.home, "git", "init", "-q", "-b", "main", str(base), env=self.clean)
        run(base, "git", "commit", "-qm", "x", "--allow-empty", env=self.clean)
        run(base, "git", "remote", "add", "origin", f"git@github-rayzorduff-one-abc:{ONE}.git", env=self.clean)
        run(base, "git", "worktree", "add", "-q", "-b", "w", str(self.home / "wt"), env=self.clean)
        before = (base / ".git/config").read_text()
        self.assertTrue(cl.setup(self.home / "wt", ONE)["linked_worktree"])
        self.assertEqual((base / ".git/config").read_text(), before)
        self.assertTrue(cl.is_managed(self.home / "wt", {}))
        self.assertFalse(cl.is_managed(base, {}))
        cl.setup(self.home / "wt", ONE, undo=True)
        self.assertFalse(cl.is_managed(self.home / "wt", {}))
        with self.assertRaises(cl.Denied):
            cl.setup(base, TWO)


class HostLauncherTests(unittest.TestCase):
    """One boundary for every harness: the runner environment the host builds."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.managed = self.home / "omnigent-workspaces/managed/att-1"
        self.managed.mkdir(parents=True)
        self.base = {"PATH": "/usr/bin:/bin", "HOME": str(self.home), "SSH_AUTH_SOCK": "/a", "GH_TOKEN": "p",
                     "GIT_TOKEN": "p", "OMNIGENT_RUNNER_ENV_PASSTHROUGH": "KEEP,GH_TOKEN"}

    def test_managed_runners_are_isolated_and_others_untouched(self):
        connect = type("C", (), {})()
        connect._build_runner_env = lambda base, *, workspace: dict(base)
        host.install(cl, connect, "0.24.0")
        self.assertEqual(connect._build_runner_env(self.base, workspace=str(self.home)), self.base)
        env = connect._build_runner_env(self.base, workspace=str(self.managed))
        self.assertEqual([env.get(k) for k in ("SSH_AUTH_SOCK", "GH_TOKEN", "GIT_TOKEN")], [None] * 3)
        self.assertEqual(env["ROOTEDOPS_GH_WORKSPACE"], str(self.managed))
        self.assertEqual(env["OMNIGENT_RUNNER_ENV_PASSTHROUGH"].split(",")[0], "KEEP")
        self.assertNotIn("GH_TOKEN", env["OMNIGENT_RUNNER_ENV_PASSTHROUGH"].split(","))
        previous = os.getcwd()
        os.chdir(self.managed)
        try:
            self.assertEqual(connect._build_runner_env(self.base, workspace=""), self.base)
        finally:
            os.chdir(previous)

    def test_unsupported_omnigent_is_refused(self):
        connect = type("C", (), {})()
        connect._build_runner_env = lambda base, *, workspace: dict(base)
        for target, version in ((connect, "0.25.0"), (type("D", (), {})(), "0.24.0")):
            with self.assertRaises(RuntimeError):
                host.install(cl, target, version)

    @unittest.skipUnless(OMNIGENT.exists(), "needs the installed Omnigent 0.24.0")
    def test_installed_omnigent_delivers_the_environment_to_every_harness(self):
        probe = self.home / "probe.py"
        probe.write_text(textwrap.dedent(f"""
            import importlib.util, json, os, sys
            from pathlib import Path
            spec = importlib.util.spec_from_file_location("h", {str(SCRIPTS / 'omnigent_github_host.py')!r})
            h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
            from omnigent.host import connect
            from omnigent.version import VERSION
            h.install(h._client(), connect, VERSION)
            env = connect._build_runner_env(dict(os.environ), server_url="http://x", runner_id="r",
                binding_token="b", workspace={str(self.managed)!r}, parent_pid=1)
            os.environ.clear(); os.environ.update(env)
            from omnigent.inner.codex_executor import _clean_codex_env
            from omnigent.harnesses.opencode_native.app_server import filtered_server_env
            from omnigent.inner.terminal import terminal_pane_environment
            print(json.dumps({{
                "codex": _clean_codex_env(),
                "opencode": filtered_server_env(bridge_dir=Path({str(self.home)!r}) / "b", auth_secret="s"),
                "terminal": terminal_pane_environment(inherit_env=True, env={{}}, env_unset=[])}}))
            """))
        seen = json.loads(run(self.home, str(OMNIGENT), "-P", str(probe), env=self.base).stdout)
        for harness, env in seen.items():
            for key in cl.MANAGED_KEYS:
                self.assertIn(key, env, (harness, key))
            self.assertEqual(env["GH_CONFIG_DIR"].split("/.cache/")[0], str(self.home), harness)
            self.assertEqual(env["GIT_SSH_COMMAND"], "/bin/false", harness)
            self.assertTrue(env["PATH"].startswith(cl.SHIMS), harness)
            for key in ("SSH_AUTH_SOCK", "GH_TOKEN", "GIT_TOKEN"):
                self.assertNotIn(key, env, harness)


class InstallTests(unittest.TestCase):
    def test_repeat_install_shim_toggle_and_rollback(self):
        with tempfile.TemporaryDirectory() as dest:
            script = str(SCRIPTS / "install_omnigent_github_broker.sh")

            def install(*args, check=True):
                return run(dest, "bash", script, *args, env={"PATH": "/usr/bin:/bin", "DESTDIR": dest},
                           check=check)

            root = Path(dest)
            install()
            install()
            self.assertFalse((root / "usr/local/bin/gh").is_symlink())
            install("--enable-gh-shim")
            self.assertTrue((root / "usr/local/bin/gh").is_symlink())
            install("--disable-gh-shim")
            (root / "usr/local/bin/gh").write_text("someone else's")
            self.assertNotEqual(install("--enable-gh-shim", check=False).returncode, 0)
            (root / "etc/rootedops/github-broker/config.json").write_text("{}")
            install("--uninstall")
            self.assertFalse((root / "usr/local/libexec/rootedops-github").exists())
            self.assertEqual((root / "usr/local/bin/gh").read_text(), "someone else's")
            self.assertTrue((root / "etc/rootedops/github-broker/config.json").exists())


# ---------------------------------------------------------- #318 integration

il = _load("issue_lifecycle_fixtures", ROOT / "tests" / "test_ai_issue_lifecycle.py")
life, orch = il.life, il.orch


class LifecycleIntegrationTests(il.Case):
    session_workspace_required = True  # the production default: the App clone must satisfy it

    def setUp(self):
        self.github_app = None
        super().setUp()

    def project(self, key="RootedOps", **kw):
        if self.github_app is None:
            self.github_app = FakeGitHub()
            self.github_app.repos = {il.REPO: il.REPO_ID}
            home = str(Path(self.rooted.home))
            self.broker = br.Broker({"app_id": 7, "installation_id": 5, "private_key": "/x",
                                     "worker_accounts": ["ai-rooted"], "state_dir": str(self.root / "bstate"),
                                     "run_dir": str(self.root / "brun")}, api=self.github_app, sign=lambda: "jwt",
                                    accounts={"ai-rooted": 1000}, home_of=lambda name: home,
                                    process=lambda pid: ("/", {}))
            self.addCleanup(self.broker.db.close)
            self.addCleanup(setattr, life, "broker_call", life.broker_call)
            life.broker_call = lambda op, **args: self.broker.handle(0, 0, {"op": op, "args": args})
            self.addCleanup(setattr, life, "pwd", life.pwd)
            info = type("I", (), {"pw_dir": home, "pw_name": "ai-rooted", "pw_uid": os.getuid()})
            # The test's OS user stands in for the worker, whatever it is called.
            life.pwd = type("P", (), {"getpwnam": staticmethod(lambda name: info),
                                      "getpwuid": staticmethod(lambda uid: info)})
        kw.setdefault("git_auth", "github-app")
        if not getattr(self, "orch_stubbed", False):
            self.orch_stubbed = True
            stub = _load("omnigent_github_broker_stub", SCRIPTS / "omnigent_github_broker.py")
            stub.call = lambda op, args=None, **kw: life.broker_call(op, **(args or {}))
            real = orch._load
            self.addCleanup(setattr, orch, "_load", real)
            orch._load = lambda name, filename: stub if name == "omnigent_github_broker" else real(name, filename)

            def stub_call(op, args=None, **kw):
                try:
                    return life.broker_call(op, **(args or {}))
                except life.LifecycleError as exc:
                    raise stub.Refused(exc.detail) from None
            stub.call = stub_call
        return super().project(key, **kw)

    def provisioned(self, tid):
        orch.recommend(self.store, tid, il.fleet(), now=il.NOW)
        orch.reserve(self.store, tid, "rooted/codex", il.fleet(), now=il.NOW)
        orch.approve(self.store, tid, "operator#2", now=il.NOW)
        life.provision(self.store, tid, self.rooted.provisioner(self.url), now=il.NOW)
        return json.loads(self.store.active_attempt(tid)["workspace_receipt"])

    def states(self):
        return [a["state"] for a in self.broker.handle(0, 0, {"op": "list"})["assignments"]]

    def test_authorize_provision_bind_accept_revoke(self):
        tid, receipt = self.launched()
        item = self.broker.handle(0, 0, {"op": "list"})["assignments"][0]
        self.assertEqual((item["workspace"], item["session_id"], item["repositories"]),
                         (receipt["path"], "conv_1", {il.REPO: ["contents", "issues", "pulls", "read"]}))
        self.assertTrue(receipt["path"].startswith(receipt["session_workspace"] + "/repositories/"))
        self.assertIn("/omnigent-workspaces/sessions/", receipt["path"])
        self.assertTrue((Path(receipt["path"]) / ".git").is_dir())  # standalone, no shared config
        self.assertEqual(receipt["head_rev"], self.src)
        sha, report = self.work(tid, receipt)
        life.record_report(self.store, tid, report, now=il.NOW)
        self.pull(receipt, sha)
        self.assertEqual(self.accept(tid)["credentials"]["state"], "revoked")
        self.assertEqual(self.states(), ["revoked"])
        archived = self.snapshot(receipt, archived=True)
        done = life.archive(self.store, tid, archived, now=il.NOW)
        self.assertEqual(done["credentials_withdrawn"], "broker assignments revoked")
        grant = life.cleanup_access(self.store, tid, now=il.NOW)["assignment"]
        opened = {a["id"]: a for a in self.broker.handle(0, 0, {"op": "list"})["assignments"]}[grant]
        self.assertEqual((opened["state"], opened["repositories"]), ("active", {il.REPO: ["read"]}))
        life.record_cleanup(self.store, tid, {"status": "removed", "workspace_id": done["workspace_id"],
                                              "receipt_digest": done["receipt_digest"]}, now=il.NOW)
        self.assertEqual(self.states(), ["revoked", "revoked"])

    def test_provisioning_a_new_attempt_revokes_the_earlier_one(self):
        tid = self.submitted()["task_id"]
        self.broker.handle(0, 0, {"op": "assign", "args": {
            "id": "earlier-attempt", "account": "ai-rooted", "task": tid,
            "workspace": str(Path(self.rooted.home) / "earlier"), "repositories": {il.REPO: ["read"]}}})
        self.provisioned(tid)
        states = {a["id"]: a["state"] for a in self.broker.handle(0, 0, {"op": "list"})["assignments"]}
        self.assertEqual(states.pop("earlier-attempt"), "revoked")
        self.assertEqual(list(states.values()), ["active"])

    def test_orchestration_cancel_revokes(self):
        tid, _receipt = self.launched()
        self.assertEqual(orch.cancel(self.store, tid, now=il.NOW)["credentials"], "revoked")
        self.assertEqual(self.states(), ["revoked"])

    def test_refused_project_change_leaves_broker_authorization_alone(self):
        self.project()
        before = self.broker.repositories()
        self.refused("project_exists", self.project, operations=("comment_issue",))
        self.assertEqual(self.broker.repositories(), before)

    def test_scope_change_suspends_and_abandon_revokes(self):
        tid, receipt = self.launched()
        self.gh.issues[100]["body"] += "\nwider"
        error = self.refused("scope_changed", self.release, tid, receipt)
        self.assertEqual(self.states(), ["suspended"])
        life.reconcile_scope(self.store, self.gh, tid, approval="x", expect=orch.digest(error.facts["current"]),
                             now=il.NOW)
        self.assertEqual(self.states(), ["active"])
        life.abandon(self.store, tid, reason="cancel", now=il.NOW)
        self.assertEqual(self.states(), ["revoked"])

    def assignments(self):
        return {a["id"]: a for a in self.broker.handle(0, 0, {"op": "list"})["assignments"]}

    def approved(self, tid):
        orch.recommend(self.store, tid, il.fleet(), now=il.NOW)
        orch.reserve(self.store, tid, "rooted/codex", il.fleet(), now=il.NOW)
        orch.approve(self.store, tid, "operator#2", now=il.NOW)

    def test_multi_repository_and_workflow_provisioning(self):
        self.github_app.repos["RayzorDuff/Other"] = 77
        self.project(profiles=("workflows",), replace=True)
        self.broker.handle(0, 0, {"op": "authorize-repo", "args": {
            "repository": "RayzorDuff/Other", "accounts": ["ai-rooted"], "profiles": ["contents"]}})
        tid = self.submitted()["task_id"]
        self.approved(tid)
        provisioner = self.rooted.provisioner(self.url)
        self.refused("invalid_request", life.provision, self.store, tid, provisioner,
                     extra={il.REPO: ["workflows"]}, now=il.NOW)
        life.provision(self.store, tid, provisioner, extra={"RayzorDuff/Other": ["contents"]}, now=il.NOW)
        item = self.assignments()[self.store.active_attempt(tid)["attempt_id"]]
        self.assertEqual(item["repositories"], {il.REPO: ["contents", "issues", "pulls", "read"],
                                                "RayzorDuff/Other": ["contents", "read"]})

    def test_each_further_repository_gets_its_own_exact_base_clone(self):
        other = "RayzorDuff/Other"
        remote = self.root / "other.git"
        il.git(self.root, "clone", "--quiet", "--bare", self.url, str(remote))
        url = "file://" + str(remote)
        head = il.git(remote, "rev-parse", "refs/heads/main")
        ws = il.lt.ws
        real = ws._app_url
        self.addCleanup(setattr, ws, "_app_url", real)
        ws._app_url = lambda repository: url if repository == other else real(repository)
        self.project()
        self.github_app.repos[other] = 77
        self.broker.handle(0, 0, {"op": "authorize-repo", "args": {
            "repository": other, "accounts": ["ai-rooted"], "profiles": ["contents"]}})
        api = self.gh.get
        self.gh.get = lambda path: (
            {"full_name": other, "id": 77, "default_branch": "main"} if path == f"repos/{other}" else
            {"object": {"sha": head}} if path.startswith(f"repos/{other}/git/ref/") else api(path))
        tid = self.submitted()["task_id"]
        self.approved(tid)
        life.provision(self.store, tid, self.rooted.provisioner(self.url), extra={other: ["contents"]},
                       github=self.gh, now=il.NOW)
        attempt = self.store.active_attempt(tid)
        receipt = json.loads(attempt["workspace_receipt"])
        second = receipt["additional_workspaces"][0]
        self.assertEqual((second["repository"], second["head_rev"], second["branch"]),
                         (other, head, receipt["branch"]))
        self.assertEqual(Path(second["path"]).parent, Path(receipt["path"]).parent)
        self.assertEqual(il.git(second["path"], "rev-parse", "HEAD"), head)
        item = self.assignments()[attempt["attempt_id"]]
        self.assertEqual(item["workspace"], str(Path(receipt["path"]).parent))
        self.assertEqual(item["repositories"][other], ["contents", "read"])
        sealed = json.loads((Path(receipt["session_workspace"]) / "workspace.json").read_text())
        self.assertEqual([r["path"] for r in sealed["repositories"]], [receipt["path"], second["path"]])
        for bad in ({}, dict(receipt, additional_workspaces=[]),
                    dict(receipt, additional_workspaces=[dict(second, head_rev="0" * 40)])):
            problems = orch.validate_workspace_receipt(bad, orch.workspace_request(self.store, tid))
            self.assertTrue(problems)
        self.assertEqual(orch.validate_workspace_receipt(receipt, orch.workspace_request(self.store, tid)), [])
        task = self.store.task(tid)
        message = orch.compose_prompt(task, json.loads(attempt["worker"]), receipt)
        self.assertIn(f"Also in this task: {other}, branch {receipt['branch']}", message)

    def test_workflow_writes_are_granted_only_with_an_approval(self):
        self.project(profiles=("workflows",), replace=True)
        tid = self.submitted()["task_id"]
        self.approved(tid)
        life.provision(self.store, tid, self.rooted.provisioner(self.url), workflows="operator#3", now=il.NOW)
        item = self.assignments()[self.store.active_attempt(tid)["attempt_id"]]
        self.assertIn("workflows", item["repositories"][il.REPO])

    def test_workflow_writes_need_a_permitting_project(self):
        tid = self.submitted()["task_id"]
        self.approved(tid)
        self.refused("workflows_not_permitted", life.provision, self.store, tid,
                     self.rooted.provisioner(self.url), workflows="operator#3", now=il.NOW)

    def test_replacement_worker_gets_fresh_access_and_the_old_one_loses_it(self):
        tid, receipt = self.launched()
        old = self.store.active_attempt(tid)["attempt_id"]
        self.cwd_of_broker = receipt["path"]
        self.broker.process = lambda pid: (self.cwd_of_broker, {})
        uid = 1000
        first = self.broker.handle(uid, 1, {"op": "credential", "args": {}})["token"]
        sha, _report = self.work(tid, receipt)
        later = il.NOW + dt.timedelta(minutes=10)
        orch.record_failure(self.store, tid, {"code": "usage_limit_reached",
                                              "occurred_at": later.isoformat()}, now=later)
        self.assertEqual(self.assignments()[old]["state"], "active")  # interrupted work can still publish
        cp = life.checkpoint_receipt(receipt["path"], il.REPO, receipt["branch"], now=later, env=il.lt.GIT_ENV)
        orch.record_checkpoint(self.store, tid, {"receipt": cp}, now=later)
        state = il.fleet()
        handoff = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later, routing_state=state)
        self.assertTrue(handoff["authorizable"], handoff["blockers"])
        orch.authorize_handoff(self.store, tid, handoff["handoff_id"], "rooted/claude-opus", state, now=later)
        self.assertEqual(self.assignments()[old]["state"], "revoked")
        self.assertNotIn(first, self.github_app.tokens)
        orch.approve(self.store, tid, "operator#4", now=later)
        life.provision(self.store, tid, self.rooted.provisioner(self.url), now=later)
        attempt = self.store.active_attempt(tid)
        fresh = json.loads(attempt["workspace_receipt"])
        self.assertNotEqual(fresh["path"], receipt["path"])
        self.assertEqual(fresh["head_rev"], sha)
        self.cwd_of_broker = fresh["path"]
        second = self.broker.handle(uid, 1, {"op": "credential", "args": {}})["token"]
        self.assertNotEqual(first, second)

    def test_unreachable_broker_is_recorded_and_reconciled(self):
        tid, _receipt = self.launched()
        working = life.broker_call

        def down(op, **args):
            raise life.LifecycleError("broker_refused", "unreachable")

        life.broker_call = down
        self.assertEqual(life.abandon(self.store, tid, reason="x", now=il.NOW)["credentials"]["state"],
                         "revocation_pending")
        life.broker_call = working
        self.assertEqual(life.reconcile_credentials(self.store, now=il.NOW)["reconciled"], {tid: "revoked"})


class HealthScopeTests(Base):
    def health(self):
        return self.broker.handle(0, 0, {"op": "health", "args": {}})

    def test_health_names_a_permission_the_installation_has_not_accepted(self):
        self.broker.handle(0, 0, {"op": "authorize-repo", "args": {
            "repository": ONE, "accounts": ["ai-rooted"], "profiles": ["workflows"]}})
        self.assertEqual(self.health()["permission_gaps"], [])
        del self.gh.granted["workflows"]
        report = self.health()
        self.assertEqual(report["permission_gaps"], [{
            "repository": ONE, "scope": "policy", "missing": ["workflows:write"],
            "remedy": "accept the pending permission request on the installation"}])
        self.assertEqual(report["pending_installation_approval"], ["workflows:write"])
        del self.gh.registered["workflows"]
        report = self.health()
        self.assertEqual(report["pending_installation_approval"], [])
        self.assertIn("add the permission to the App registration", report["permission_gaps"][0]["remedy"])

    def test_health_names_a_repository_removed_from_the_installation(self):
        self.broker.handle(0, 0, {"op": "authorize-repo", "args": {
            "repository": ONE, "accounts": ["ai-rooted"], "profiles": ["contents"]}})
        del self.gh.repos[ONE]
        self.assertEqual(self.health()["unreachable_repositories"], [ONE])


if __name__ == "__main__":
    unittest.main()
