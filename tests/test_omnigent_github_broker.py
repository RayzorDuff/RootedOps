"""#317 GitHub App broker, worker client and #318 integration.

Deterministic and offline: GitHub's API is a fake, the broker is real (with
real peer credentials and /proc inspection) and Git transport is real, against
a local ``git http-backend`` that accepts only the broker's live tokens.
"""

import base64
import datetime as dt
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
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
Refused = br.Refused

ONE, TWO = "RayzorDuff/One", "RayzorDuff/Two"
UID = os.getuid()
INSTALLED = {"metadata": "read", "contents": "write", "issues": "write", "pull_requests": "write",
             "checks": "write", "actions": "write"}


class FakeGitHub:
    """Just enough of the App API: installation, scoped tokens, listing, revoke."""

    def __init__(self):
        self.repos = {ONE: 11, TWO: 22}
        self.granted = dict(INSTALLED)
        self.account, self.app_id, self.suspended = "RayzorDuff", 7, None
        self.tokens, self.mints, self.count, self.fail = {}, [], 0, False
        self.lifetime = 3600
        self.clock = lambda: dt.datetime.now(dt.timezone.utc).timestamp()

    def __call__(self, path, token, method="GET", payload=None):
        if self.fail:
            raise Refused("GitHub API failed: HTTP 502")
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
        self.authorize(profiles=("read",))  # narrowed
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

    def test_harness_wrapper_is_transparent_unless_managed(self):
        real = self.root / "bin"
        real.mkdir()
        (real / "claude").write_text("#!/bin/sh\necho \"$* managed=$ROOTEDOPS_GH_MANAGED token=$GH_TOKEN\"\n")
        (real / "claude").chmod(0o755)
        env = dict(self.clean, PATH=f"{real}:/usr/bin:/bin", GH_TOKEN="personal")
        wrapper = str(self.libexec / "claude")
        self.assertEqual(run(self.root, wrapper, "--x", env=env).stdout.strip(), "--x managed= token=personal")
        managed = self.home / "omnigent-workspaces/managed/t3"
        managed.mkdir(parents=True)
        self.assertEqual(run(managed, wrapper, "--x", env=env).stdout.strip(), "--x managed=1 token=")

    def test_provisioner_clones_with_assignment_credentials_and_cleanup_can_verify(self):
        ws = _load("cleanup_under_test", SCRIPTS / "ai_workspace_cleanup.py")
        ws.APP_CREDENTIAL_HELPER = str(self.libexec / "git-credential-rootedops")
        path = self.home / "omnigent-workspaces/managed/att-1"
        self.admin("assign", id="att-1", account="ai-rooted", workspace=str(path), repositories={ONE: ["develop"]})
        sha = run(self.root / "seed", "git", "rev-parse", "HEAD", env=self.clean).stdout.strip()
        policy = ws.load_policy(None, "ai-rooted", str(self.home))
        registry = self.home / "registry.json"
        request = {"attempt_id": "att-1", "task_id": "t", "repository": ONE, "base_sha": sha, "branch": "feature/p",
                   "existing_branch": False, "write_access": True}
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
            info = type("I", (), {"pw_dir": home, "pw_name": "ai-rooted"})
            # The test's OS user stands in for the worker, whatever it is called.
            life.pwd = type("P", (), {"getpwnam": staticmethod(lambda name: info),
                                      "getpwuid": staticmethod(lambda uid: info)})
        kw.setdefault("git_auth", "github-app")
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
        self.assertIn("/omnigent-workspaces/managed/", receipt["path"])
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
        broker_module = _load("omnigent_github_broker_stub", SCRIPTS / "omnigent_github_broker.py")
        broker_module.call = lambda op, args=None, **kw: life.broker_call(op, **(args or {}))
        self.addCleanup(setattr, orch, "_load", orch._load)
        orch._load = lambda name, filename: broker_module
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
        error = self.refused("scope_changed", life.release_prompt, self.store, self.gh, tid,
                             *self.inputs(receipt), now=il.NOW)
        self.assertEqual(self.states(), ["suspended"])
        life.reconcile_scope(self.store, self.gh, tid, approval="x", expect=orch.digest(error.facts["current"]),
                             now=il.NOW)
        self.assertEqual(self.states(), ["active"])
        life.abandon(self.store, tid, reason="cancel", now=il.NOW)
        self.assertEqual(self.states(), ["revoked"])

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


if __name__ == "__main__":
    unittest.main()
