"""Execution-boundary acceptance against the real pinned Omnigent 0.24.0 server and host daemon.

Skipped unless ``ROOTEDOPS_ACCEPTANCE=1``. Everything is isolated (own HOME, database, port) and synthetic. The
``claude`` executable is an instrumented stand-in that records every launch and everything typed at it, so "no inference
was attempted" is observed rather than assumed. No provider is contacted and no credential is used.
"""

import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PREFIX = Path(os.environ.get("OMNIGENT_PREFIX") or Path.home() / ".local/opt/omnigent-v0.24.0")
OMNIGENT = PREFIX / "bin" / "omnigent"
ENFORCEMENT = ROOT / "docker" / "omnigent" / "enforcement"
ISSUER = ROOT / "scripts" / "ai_session_authorize.py"
MODEL = "claude-sonnet-synthetic"
ENABLED = os.environ.get("ROOTEDOPS_ACCEPTANCE") == "1" and OMNIGENT.exists() and shutil.which("tmux")

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
def rec(**kw):
    with open(os.environ.get("FAKE_HARNESS_LOG") or "@LOG@", "a") as fh:
        fh.write(json.dumps(kw) + "\n")
if "--version" in sys.argv:
    print("2.1.300 (Claude Code)"); sys.exit(0)
if sys.argv[1:2] == ["auth"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "team"})); sys.exit(0)
rec(event="exec", cwd=os.getcwd(), argv=sys.argv[1:], metered=sorted(
    k for k in os.environ if k.endswith("API_KEY") or k.endswith("AUTH_TOKEN")))
print("> ", end="", flush=True)
for line in sys.stdin:
    rec(event="input", cwd=os.getcwd(), text=line.strip()[:200])
'''


def stamp(offset=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + offset))


@unittest.skipUnless(ENABLED, "set ROOTEDOPS_ACCEPTANCE=1 on a host with the pinned Omnigent 0.24.0 and tmux")
class EnforcementAcceptance(unittest.TestCase):
    MODE = "enforce"

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="ro-accept-"))
        cls.procs = []
        cls.addClassCleanup(cls._cleanup)
        for name in ("bin", "home", "registry", "state", "sessions", "log", "srvhome"):
            (cls.tmp / name).mkdir()
        os.chmod(cls.tmp / "registry", 0o755)
        cls.harness_log = cls.tmp / "log" / "harness.jsonl"
        fake = cls.tmp / "bin" / "claude"
        fake.write_text(FAKE_CLAUDE.replace("@LOG@", str(cls.harness_log)))
        fake.chmod(0o755)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        cls.url = f"http://127.0.0.1:{cls.port}"
        base = {"PATH": f"{cls.tmp / 'bin'}:/usr/bin:/bin", "LANG": "C.UTF-8", "TERM": "xterm-256color",
                "PYTHONPATH": str(ENFORCEMENT), "ROOTEDOPS_AUTHZ_REGISTRY": str(cls.tmp / "registry"),
                "ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid())}
        cls.server_env = {**base, "HOME": str(cls.tmp / "srvhome"), "ROOTEDOPS_ENFORCEMENT": cls.MODE,
                          "ROOTEDOPS_AUTHZ_STATE": str(cls.tmp / "state")}
        cls.host_env = {**base, "HOME": str(cls.tmp / "home"), "ROOTEDOPS_HOST_ENFORCEMENT": cls.MODE}
        cls.spawn("server", cls.server_env, "server", "--host", "127.0.0.1", "-p", str(cls.port), "--database-uri",
                  f"sqlite:///{cls.tmp}/chat.db", "--artifact-location", str(cls.tmp / "artifacts"))
        cls.wait(lambda: cls.api("GET", "/health")[0] == 200, "server health")
        cls.spawn("host", cls.host_env, "host", "--server", cls.url, "--no-open", "--non-interactive")
        hosts = cls.wait(lambda: [h for h in cls.api("GET", "/v1/hosts")[1].get("hosts", [])
                                  if h["status"] == "online"], "host online")
        cls.host_id = hosts[0]["host_id"]
        agents = cls.api("GET", "/v1/agents")[1]
        cls.agent_id = next(a["id"] for a in agents.get("data", agents) if a["name"] == "claude-native-ui")

    @classmethod
    def spawn(cls, name, env, *args):
        log = open(cls.tmp / "log" / f"{name}.log", "w")
        proc = subprocess.Popen([str(OMNIGENT), *args], env=env, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True, cwd=cls.tmp)
        log.close()
        cls.procs.append((name, proc))
        return proc

    @classmethod
    def _cleanup(cls):
        for _name, proc in reversed(cls.procs):   # only the process groups this test started
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                    proc.wait(timeout=10)
                    break
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    continue
        if os.environ.get("ROOTEDOPS_ACCEPTANCE_KEEP") != "1":
            shutil.rmtree(cls.tmp, ignore_errors=True)
        else:
            print("kept", cls.tmp)

    @classmethod
    def api(cls, method, path, body=None):
        request = urllib.request.Request(cls.url + path, method=method, headers={"Content-Type": "application/json"},
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw.strip().startswith((b"{", b"[")) else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, json.loads(raw) if raw.strip().startswith(b"{") else {"raw": raw[:200].decode()}
        except OSError:
            return 0, {}

    @classmethod
    def wait(cls, probe, what, timeout=60):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = probe()
            if value:
                return value
            time.sleep(0.5)
        raise AssertionError(f"timed out waiting for {what}; see {cls.tmp / 'log'}")

    # ---- synthetic workspaces and authorizations
    def workspace(self, name):
        session = self.tmp / "sessions" / name
        repo = session / "repositories" / "Alpha"
        repo.parent.mkdir(parents=True)
        origin = self.tmp / "origin.git"
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp / "home"), "GIT_AUTHOR_NAME": "t",
               "GIT_AUTHOR_EMAIL": "t@x.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x.invalid"}

        def git(*args, cwd=None):
            return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                                  text=True).stdout.strip()

        if not origin.exists():
            git("init", "-q", "--bare", "-b", "main", str(origin))
            seed = self.tmp / "seed"
            git("clone", "-q", str(origin), str(seed))
            (seed / "f").write_text("1")
            git("add", "f", cwd=seed)
            git("commit", "-qm", "one", cwd=seed)
            git("push", "-q", "origin", "main", cwd=seed)
        git("clone", "-q", str(origin), str(repo))
        git("switch", "-qc", "feature/synthetic", cwd=repo)
        (session / "workspace.json").write_text(json.dumps({"state": "active"}))
        return repo, str(origin), git("rev-parse", "HEAD", cwd=repo)

    def authorize(self, repo, origin, base, *extra, model=MODEL, quota="available", check=True):
        att = self.tmp / f"att-{repo.parents[1].name}.json"
        att.write_text(json.dumps({
            "kind": "rootedops.billing_attestation", "harness": "claude-native", "model": model,
            "provider": "anthropic", "billing_status": "subscription_included", "billing_observed_at": stamp(),
            "qualified": True, "attested_by": "synthetic-operator",
            "quota": {"state": quota, "observed_at": stamp(), "max_age_seconds": 3600}}))
        att.chmod(0o600)
        host_pid = next(p for n, p in self.procs if n == "host").pid
        env = {"PATH": f"{self.tmp / 'bin'}:/usr/bin:/bin", "ROOTEDOPS_AUTHZ_TEST": "1",
               "ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid()), "ROOTEDOPS_AUTHZ_TEST_HOME": str(self.tmp / "home")}
        proc = subprocess.run(
            [sys.executable, str(ISSUER), "--registry", str(self.tmp / "registry"), "issue", "--account",
             pwd.getpwuid(os.getuid()).pw_name, "--host-id", self.host_id, "--host-name", "synthetic",
             "--workspace", str(repo), "--repository", "Alpha", "--origin", origin, "--base-revision", base,
             "--branch", "feature/synthetic", "--attestation", str(att), "--daemon-pid", str(host_pid),
             "--sessions-root", str(self.tmp / "sessions"), *extra],
            env=env, capture_output=True, text=True)
        if check:
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def cli(self, *args):
        env = {"PATH": "/usr/bin:/bin", "ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid())}
        proc = subprocess.run([sys.executable, str(ISSUER), "--registry", str(self.tmp / "registry"), *args], env=env,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def create(self, repo, model=MODEL, **extra):
        body = {"agent_id": self.agent_id, "host_id": self.host_id, "workspace": str(repo), **extra}
        if model:
            body["model_override"] = model
        return self.api("POST", "/v1/sessions", body)

    def say(self, session_id, text):
        return self.api("POST", f"/v1/sessions/{session_id}/events",
                        {"type": "message", "data": {"role": "user",
                                                     "content": [{"type": "input_text", "text": text}]}})

    def harness(self, event=None, cwd=None):
        if not self.harness_log.exists():
            return []
        rows = [json.loads(x) for x in self.harness_log.read_text().splitlines()]
        return [r for r in rows if (event is None or r["event"] == event) and (cwd is None or r["cwd"] == str(cwd))]

    def session_launches(self):
        """Harness launches inside any workspace (the host's own model-catalog probes run from its HOME)."""
        return [r for r in self.harness("exec") if r["cwd"].startswith(str(self.tmp / "sessions"))]

    def server_log(self):
        return (self.tmp / "log" / "server.log").read_text(errors="replace")

    def assert_never_executed(self, repo):
        time.sleep(4)
        self.assertEqual(self.harness(cwd=repo), [], "the harness must not have been started")

    def assert_refused(self, result, code, repo):
        status, body = result
        session_id = body.get("id") or body.get("session_id")
        text = json.dumps(body)
        if session_id:                      # created but not launched: a prompt must be refused too
            status, body = self.say(session_id, "must not reach a model")
            text += json.dumps(body) + json.dumps(self.api("GET", f"/v1/sessions/{session_id}")[1])
        self.assertIn(f"RootedOps [{code}]", text + self.server_log()[-4000:])
        self.assert_never_executed(repo)

    def assert_no_prompt_outside_workspaces(self):
        for row in self.harness("input"):
            if not row["cwd"].startswith(str(self.tmp / "sessions")):
                self.assertNotIn("must not reach a model", row["text"])
                if '"type": "user"' in row["text"]:
                    self.assertIn('"content": "/model"', row["text"])

    # ---- acceptance
    def test_01_authorized_session_runs_in_exactly_the_authorized_workspace(self):
        repo, origin, base = self.workspace("s-ok")
        self.authorize(repo, origin, base)
        status, body = self.create(repo)
        self.assertEqual(status, 201, body)
        session_id = body["id"]
        runs = self.wait(lambda: self.harness("exec", repo), "authorized harness launch", 90)
        self.assertEqual(runs[0]["cwd"], str(repo))
        self.assertEqual(runs[0]["metered"], [])
        type(self).authorized = (session_id, repo, origin, base)

    def test_02_unauthorized_workspace_and_fabricated_marker_are_refused(self):
        repo, _, _ = self.workspace("s-unauth")            # has the worker-written workspace.json, no authorization
        self.assert_refused(self.create(repo), "workspace_not_provisioned", repo)
        forged = self.tmp / "sessions" / "s-forged"
        forged.mkdir()
        (forged / "workspace.json").write_text(json.dumps({"state": "active", "authorized": True}))
        self.assert_refused(self.create(forged), "workspace_not_provisioned", forged)

    def test_03_unauthorized_or_missing_model_is_refused(self):
        repo, origin, base = self.workspace("s-model")
        self.authorize(repo, origin, base)
        self.assert_refused(self.create(repo, model="claude-opus-unauthorized"), "model_not_qualified", repo)

    def test_04_model_override_after_authorization_is_refused_before_dispatch(self):
        session_id, repo, _, _ = self.authorized
        before = len(self.harness("input", repo))
        status, body = self.api("PATCH", f"/v1/sessions/{session_id}", {"model_override": "claude-opus-unauthorized"})
        status, body = self.say(session_id, "override attempt")
        time.sleep(4)
        self.assertEqual(len(self.harness("input", repo)), before, body)
        self.assertIn("RootedOps [model_not_qualified]", json.dumps(body) + self.server_log()[-4000:])
        self.api("PATCH", f"/v1/sessions/{session_id}", {"model_override": MODEL})

    def test_05_quota_exhausted_after_preparation_stops_dispatch_without_fallback(self):
        session_id, repo, _, _ = self.authorized
        record = next(json.loads(p.read_text()) for p in (self.tmp / "registry").glob("auth-*.json")
                      if json.loads(p.read_text())["workspace"] == str(repo))
        self.cli("quota", record["authorization_id"], "--state", "exhausted")
        before, launches = len(self.harness("input", repo)), len(self.session_launches())
        status, body = self.say(session_id, "after exhaustion")
        time.sleep(4)
        self.assertEqual((len(self.harness("input", repo)), len(self.session_launches())), (before, launches), body)
        self.assertIn("RootedOps [quota_exhausted]", json.dumps(body) + self.server_log()[-4000:])
        self.cli("quota", record["authorization_id"], "--state", "available")

    def test_06_another_session_cannot_reuse_the_authorization(self):
        _, repo, _, _ = self.authorized
        launches = len(self.session_launches())
        status, body = self.create(repo)
        time.sleep(4)
        self.assertEqual(len(self.session_launches()), launches, body)
        self.assertIn("RootedOps [session_mismatch]", json.dumps(body) + self.server_log()[-4000:])

    def test_07_authorized_session_continues_with_unpublished_work_after_a_stop(self):
        session_id, repo, _, _ = self.authorized
        (repo / "unpublished.txt").write_text("work in progress")
        self.api("POST", f"/v1/sessions/{session_id}/events", {"type": "stop_session", "data": {}})
        time.sleep(3)
        launches = len(self.harness("exec", repo))
        status, body = self.say(session_id, "continue")
        self.assertIn(status, (200, 201, 202), body)
        self.wait(lambda: len(self.harness("exec", repo)) > launches, "relaunch of the authorized session", 90)
        self.assertEqual((repo / "unpublished.txt").read_text(), "work in progress")

    def test_08_interrupted_work_moves_to_another_workspace_only_with_a_superseding_authorization(self):
        session_id, repo, origin, base = self.authorized
        record = next(json.loads(p.read_text()) for p in (self.tmp / "registry").glob("auth-*.json")
                      if json.loads(p.read_text())["workspace"] == str(repo)
                      and json.loads(p.read_text())["state"] == "active")
        target, _, _ = self.workspace("s-recovered")
        self.assert_refused(self.create(target), "workspace_not_provisioned", target)
        self.authorize(target, origin, base, "--supersedes", record["authorization_id"])
        status, body = self.create(target)
        self.assertEqual(status, 201, body)
        self.wait(lambda: self.harness("exec", target), "recovered session launch", 90)
        before = len(self.harness("input", repo))
        status, body = self.say(session_id, "the old session is withdrawn")
        time.sleep(4)
        self.assertEqual(len(self.harness("input", repo)), before, body)
        self.assertIn("RootedOps [authorization_revoked]", json.dumps(body) + self.server_log()[-4000:])

    def test_10_harness_probes_outside_sessions_carry_no_prompt(self):
        self.assert_no_prompt_outside_workspaces()

    def test_09_issuer_refuses_shared_checkouts_and_metered_launch_environments(self):
        repo, origin, base = self.workspace("s-shared")
        (repo / ".git" / "objects" / "info" / "alternates").write_text("/elsewhere\n")
        self.assertEqual(self.authorize(repo, origin, base, check=False)["error"], "shared_checkout")
        clean, origin, base = self.workspace("s-settings")
        (clean / ".claude").mkdir()
        (clean / ".claude" / "settings.json").write_text(json.dumps({"apiKeyHelper": "/bin/false"}))
        self.assertEqual(self.authorize(clean, origin, base, check=False)["error"], "unexpected_metered_credential")

    def test_11_a_credential_introduced_after_authorization_stops_the_launch_on_the_host(self):
        repo, origin, base = self.workspace("s-late-credential")
        self.authorize(repo, origin, base)
        (repo / ".claude").mkdir()
        (repo / ".claude" / "settings.json").write_text(json.dumps({"apiKeyHelper": "/bin/false"}))
        status, body = self.create(repo)          # the server authorizes; the worker host must still refuse
        self.assert_never_executed(repo)
        text = json.dumps(body) + self.server_log()[-6000:] + (self.tmp / "log" / "host.log").read_text()
        self.assertIn("RootedOps [unexpected_metered_credential]", text, (status, body))

    def test_12_terminal_attach_and_new_terminals_are_refused_once_withdrawn(self):
        repo, origin, base = self.workspace("s-attach")
        record = self.authorize(repo, origin, base)
        status, body = self.create(repo)
        self.assertEqual(status, 201, body)
        session_id = body["id"]
        self.wait(lambda: self.harness("exec", repo), "authorized harness launch", 90)

        def terminals():
            data = self.api("GET", f"/v1/sessions/{session_id}/resources/terminals")[1]
            return data.get("data") or []

        terminal_id = self.wait(terminals, "native terminal", 60)[0]["id"]
        path = f"/v1/sessions/{session_id}/resources/terminals/{terminal_id}/attach"
        self.assertIn("101", self.upgrade_status(path), "an authorized session can attach")
        self.cli("revoke", record["authorization_id"], "--reason", "synthetic withdrawal")
        self.assertNotIn("101", self.upgrade_status(path))
        status, body = self.api("POST", f"/v1/sessions/{session_id}/resources/terminals",
                                {"terminal": "bash", "session_key": "s1"})
        self.assertGreaterEqual(status, 400, body)
        self.assertIn("refused session " + session_id + " at terminal-attach", self.server_log())

    def upgrade_status(self, path):
        request = (f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nUpgrade: websocket\r\n"
                   "Connection: Upgrade\r\nSec-WebSocket-Key: c3ludGhldGljLWtleS0wMA==\r\n"
                   f"Origin: {self.url}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        with socket.create_connection(("127.0.0.1", self.port), timeout=20) as sock:
            sock.sendall(request.encode())
            return sock.recv(200).decode(errors="replace").split("\r\n")[0]


if __name__ == "__main__":
    unittest.main()
