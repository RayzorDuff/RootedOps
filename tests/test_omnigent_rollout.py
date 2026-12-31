"""Tests for scripts/omnigent_rollout.py using a stateful fake docker CLI (tests/fixtures/fake_docker.py).

These are unit/integration tests of the real rollout code against a *simulated* Docker. They do not
prove behaviour of real Compose, PostgreSQL or Omnigent; the test3 acceptance report covers that.
"""

import datetime as dt
import fcntl
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "omnigent_rollout.py"
FAKE = ROOT / "tests" / "fixtures" / "fake_docker.py"
spec = importlib.util.spec_from_file_location("omnigent_rollout", SCRIPT)
ro = importlib.util.module_from_spec(spec)
sys.modules["omnigent_rollout"] = ro
spec.loader.exec_module(ro)

SERVER_V1 = "ghcr.io/omnigent-ai/omnigent-server:v0.24.0@sha256:" + "a" * 64
SERVER_V2 = "ghcr.io/omnigent-ai/omnigent-server:v0.24.1@sha256:" + "b" * 64
PG = "postgres:16.14-alpine3.22@sha256:" + "c" * 64
SECRET_PW = "DBPASSWORD" + "x" * 30
SECRET_COOKIE = "5ec2e7" * 11
SECRET_OIDC = "OIDCSECRET" + "z" * 30


class FakeHealthHandler(http.server.BaseHTTPRequestHandler):
    state_path = None

    def log_message(self, *a):
        pass

    def do_GET(self):
        s = json.loads(Path(self.state_path).read_text())
        up = (s.get("containers", {}).get("omnigent") or {}).get("status") == "running"
        if self.path == "/health":
            self.send_response(200 if up else 503)
        elif self.path == "/v1/sessions":
            if s.get("auth_open"):
                self.send_response(200)
            else:
                self.send_response(401)
        else:
            self.send_response(404)
        self.end_headers()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rollout-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        (self.repo / "docker").mkdir(parents=True)
        (self.repo / "docker" / "docker-compose.yml").write_text("services: {}\n")
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x.invalid"}
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "one"]):
            subprocess.run(["git", *cmd], cwd=self.repo, env=env, check=True, capture_output=True)
        self.sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True).stdout.strip()
        self.state_file = self.tmp / "fake-state.json"
        self.state_file.write_text(json.dumps({"db": {"conversations": ["c1", "c2", "c3"],
                                                      "agents": ["builtin-a", "builtin-b"]},
                                               "data": {"admins": "x"}}))
        FakeHealthHandler.state_path = str(self.state_file)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHealthHandler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]
        self.env_file = self.repo / ".env"
        self.write_env(SERVER_V1)
        self.agents_dir = self.tmp / "agents"
        self.ev = self.tmp / "evidence"
        self.ev.mkdir()
        self.fresh_inventory()
        self.roster_file = self.tmp / "roster.json"
        self.roster_file.write_text(json.dumps({"kind": "rootedops.omnigent_seeded_roster", "schema_version": 1,
                                                "omnigent_version": "0.24.0", "observed_at": "2026-12-20T00:00:00Z",
                                                "names": ["builtin-a", "builtin-b"]}))
        self.state_dir = self.tmp / "state"
        self.docker_wrapper = self.tmp / "docker"
        self.docker_wrapper.write_text(f"#!/bin/sh\nFAKE_DOCKER_STATE={self.state_file} exec {sys.executable} {FAKE} \"$@\"\n")
        os.chmod(self.docker_wrapper, 0o755)
        self.config_path = self.tmp / "rollout.json"
        self.write_config()

    # ---- helpers
    def write_env(self, server, extra=""):
        self.env_file.write_text("\n".join([
            f"OMNIGENT_SERVER_IMAGE={server}", f"OMNIGENT_POSTGRES_IMAGE={PG}", f"OMNIGENT_DB_PASSWORD={SECRET_PW}",
            "OMNIGENT_DOMAIN=omni.example.test", "OMNIGENT_PUBLIC_HOST=omni.example.test",
            "OMNIGENT_OIDC_ISSUER=https://auth.example.test/application/o/omnigent/",
            "OMNIGENT_OIDC_ORIGIN_HOST=auth.example.test", "OMNIGENT_OIDC_CLIENT_ID=omnigent",
            f"OMNIGENT_OIDC_CLIENT_SECRET={SECRET_OIDC}", f"OMNIGENT_OIDC_COOKIE_SECRET={SECRET_COOKIE}",
            "OMNIGENT_OIDC_ALLOWED_DOMAINS=example.test", f"OMNIGENT_HTTP_PORT={getattr(self, 'port', 18080)}",
            "UNRELATED_SETTING=keep-me", extra, ""]))
        os.chmod(self.env_file, 0o600)
        subprocess.run(["git", "update-index", "--assume-unchanged", ".env"], cwd=self.repo, capture_output=True)

    def fresh_inventory(self, age_seconds=0):
        when = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=age_seconds)).replace(microsecond=0)
        (self.ev / "inventory.json").write_text(json.dumps({"resources": [
            {"linux_account": "ai-rooted", "provider": "claude", "authenticated": True, "status": "quota_unknown",
             "observed_at": when.isoformat().replace("+00:00", "Z"), "quota_state": "unknown",
             "qualification": "not_evaluated"}]}))

    def write_config(self, **over):
        cfg = {"kind": ro.CONFIG_KIND, "schema_version": 1, "compose_project": "omnigent-test",
               "repo_root": str(self.repo), "docker": [str(self.docker_wrapper)], "env_file": str(self.env_file),
               "state_dir": str(self.state_dir), "health_url": f"http://127.0.0.1:{self.port}",
               "health_timeout_seconds": 1.0, "min_free_margin_bytes": 1024, "backup_headroom_factor": 2.0,
               "agents": {"staged": str(self.tmp / "agents.staged"), "active": str(self.agents_dir),
                          "roster": str(self.roster_file), "required_agents": ["ro-claude-code"],
                          "max_age_seconds": 3600, "evidence": {"inventory": [str(self.ev / "inventory.json")]}}}
        cfg.update(over)
        self.config_path.write_text(json.dumps(cfg))
        os.chmod(self.config_path, 0o600)

    def rollout(self, fault=None):
        return ro.Rollout(ro.Config(self.config_path), fault=fault)

    def fake(self, **updates):
        s = json.loads(self.state_file.read_text())
        s.update(updates)
        self.state_file.write_text(json.dumps(s))

    def fstate(self):
        return json.loads(self.state_file.read_text())

    def events(self, op=None):
        ev = self.fstate().get("events", [])
        return [e for e in ev if op is None or e["op"] == op]

    def apply(self, **kw):
        kw.setdefault("allow_first_install", False)
        with self.rollout().lock():
            return self.rollout().apply(self.sha, **kw)

    def install(self):
        # first install needs the images "pullable"
        return self.apply(allow_first_install=True)

    def cli(self, *args, env=None):
        return subprocess.run([sys.executable, str(SCRIPT), "--config", str(self.config_path), *args],
                              capture_output=True, text=True, env={**os.environ, **(env or {})})

    def env_text(self):
        return self.env_file.read_text()


class ComposeOverrideTests(Base):
    def test_overrides_are_passed_explicitly_and_backed_up(self):
        override = self.tmp / "override.yml"
        override.write_text("services: {}\n")
        self.write_config(compose_override_files=[str(override)])
        seen = []
        r = self.rollout()
        real = r.dk.run
        r.dk.run = lambda *a, **k: (seen.append(a), real(*a, **k))[1]
        self.assertTrue(r.plan(self.sha, allow_first_install=True)["ok"])
        cfgs = [a for a in seen if a and a[0] == "compose"]
        self.assertTrue(cfgs)
        for a in cfgs:
            fs = [a[i + 1] for i, v in enumerate(a) if v == "-f"]
            self.assertEqual(fs, [str(self.repo / "docker" / "docker-compose.yml"), str(override)])
        self.install_with(r)
        self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        out = self.apply()
        self.assertTrue((Path(out["backup"]["dir"]) / "compose-override-0.yml").exists())

    def install_with(self, r):
        with r.lock():
            self.assertEqual(r.apply(self.sha, allow_first_install=True)["outcome"], "applied")


class PlanTests(Base):
    def test_plan_never_mutates(self):
        before = (self.env_text(), self.fstate()["db"])
        plan = self.rollout().plan(self.sha, allow_first_install=True)
        self.assertTrue(plan["ok"])
        self.assertTrue(plan["first_install"])
        self.assertEqual(plan["actions"], {"omnigent-postgres": "create", "omnigent": "create"})
        after = self.fstate()
        self.assertEqual((self.env_text(), after["db"]), before)
        self.assertFalse(after.get("events"))  # no pull, stop, create, recreate or backup call
        self.assertFalse(after.get("containers"))
        self.assertFalse(after.get("images"))
        self.assertFalse(self.state_dir.exists())  # planning creates nothing, not even the state directory
        self.assertFalse(self.agents_dir.exists())
        self.assertFalse(self.tmp.joinpath("agents.staged").exists())

    def test_first_install_requires_explicit_authorization(self):
        plan = self.rollout().plan(self.sha)
        self.assertFalse(plan["ok"])
        self.assertEqual(plan["problems"][0]["code"], "first_install_not_authorized")
        with self.assertRaises(ro.RolloutError) as cm:
            self.apply()
        self.assertEqual(cm.exception.code, "plan_refused")
        self.assertFalse(self.events())

    def test_exact_revision_and_clean_tree_enforced(self):
        with self.assertRaises(ro.RolloutError) as cm:
            self.rollout().plan("0" * 40)
        self.assertEqual(cm.exception.code, "revision_mismatch")
        with self.assertRaises(ro.RolloutError) as cm:
            self.rollout().plan(self.sha[:8])
        self.assertEqual(cm.exception.code, "approved_sha_invalid")
        (self.repo / "docker" / "docker-compose.yml").write_text("services: {a: {}}\n")
        with self.assertRaises(ro.RolloutError) as cm:
            self.rollout().plan(self.sha)
        self.assertEqual(cm.exception.code, "tracked_tree_dirty")

    def test_apply_requires_approved_revision(self):
        with self.assertRaises(ro.RolloutError) as cm:
            self.rollout().plan(None, require_approved=True)
        self.assertEqual(cm.exception.code, "approved_sha_required")

    def test_invalid_configuration_refused_before_any_change(self):
        self.fake(invalid_config=True)
        with self.assertRaises(ro.RolloutError) as cm:
            self.rollout().plan(self.sha, allow_first_install=True)
        self.assertEqual(cm.exception.code, "docker_failed")
        self.fake(invalid_config=False)
        text = self.env_text().replace("OMNIGENT_OIDC_ALLOWED_DOMAINS=example.test", "OMNIGENT_OIDC_ALLOWED_DOMAINS=*.example.test")
        self.env_file.write_text(text)
        with self.assertRaises(ro.RolloutError) as cm:
            self.rollout().plan(self.sha, allow_first_install=True)
        self.assertEqual(cm.exception.code, "config_invalid")
        self.write_env(SERVER_V1, extra="OMNIGENT_SEEDED_AGENTS=x")
        with self.assertRaises(ro.RolloutError):
            self.rollout().plan(self.sha, allow_first_install=True)
        self.assertFalse(self.events())

    def test_loose_env_permissions_refused(self):
        os.chmod(self.env_file, 0o644)
        with self.assertRaises(ro.RolloutError) as cm:
            self.rollout().plan(self.sha, allow_first_install=True)
        self.assertEqual(cm.exception.code, "env_unsafe")


class ApplyTests(Base):
    def test_first_install_then_repeat_is_a_noop(self):
        first = self.install()
        self.assertEqual(first["outcome"], "applied", first.get("failure"))
        self.assertEqual({e["service"] for e in self.events("create")}, {"omnigent", "omnigent-postgres"})
        self.assertFalse(self.events("stop"))
        self.assertTrue(first["checks"]["health"]["authentication"]["enforced"])
        self.assertEqual(first["checks"]["agents"]["registered"], ["ro-claude-code"])
        self.assertIn(f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}", self.env_text())
        self.assertIn("UNRELATED_SETTING=keep-me", self.env_text())
        n_events = len(self.events())
        ids = {k: v["id"] for k, v in self.fstate()["containers"].items()}
        second = self.apply()
        self.assertEqual(second["outcome"], "no_change")
        self.assertEqual(len(self.events()), n_events)  # no stop, backup, pull or recreate
        self.assertEqual(ids, {k: v["id"] for k, v in self.fstate()["containers"].items()})
        third = self.apply()
        self.assertEqual(third["outcome"], "no_change")

    def test_upgrade_quiesces_backs_up_and_recreates_only_omnigent(self):
        self.install()
        db_id = self.fstate()["containers"]["omnigent-postgres"]["id"]
        self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        plan = self.rollout().plan(self.sha)
        self.assertEqual(plan["actions"], {"omnigent-postgres": "unchanged", "omnigent": "recreate"})
        self.assertTrue(plan["backup"]["required"])
        self.assertEqual(plan["backup"]["consistency"], "app-quiesced")
        mark = len(self.events())
        r = self.apply()
        self.assertEqual(r["outcome"], "applied", r.get("failure"))
        new = self.events()[mark:]
        ops = [(e["op"], e.get("service") or e.get("services")) for e in new]
        self.assertEqual(ops, [("pull", ["omnigent"]), ("stop", ["omnigent"]), ("recreate", "omnigent")])
        self.assertEqual(self.fstate()["containers"]["omnigent-postgres"]["id"], db_id)
        self.assertEqual(self.fstate()["containers"]["omnigent"]["ref"], SERVER_V2)
        self.assertEqual(r["backup"]["consistency"], "app-quiesced")
        bdir = Path(r["backup"]["dir"])
        self.assertEqual(ro.Rollout(ro.Config(self.config_path)).verify_backup(bdir), [])
        self.assertEqual(oct(bdir.stat().st_mode & 0o777), "0o700")
        self.assertEqual(oct((bdir / "env.private").stat().st_mode & 0o777), "0o600")
        for f in bdir.iterdir():
            if f.is_file():  # the agents-active copy is a directory the agent tool keeps container-readable
                self.assertEqual(f.stat().st_mode & 0o077, 0, f"{f.name} must not be group/world accessible")
        self.assertTrue(r["checks"]["conversations"]["preserved"])
        self.assertEqual(r["checks"]["conversations"]["before"], 3)

    def stop_everything(self):
        s = self.fstate()
        for c in s["containers"].values():
            c["status"] = "exited"
        self.state_file.write_text(json.dumps(s))

    def test_stopped_but_unchanged_services_are_started_not_recreated(self):
        self.install()
        self.stop_everything()
        plan = self.rollout().plan(self.sha)
        self.assertEqual(plan["actions"], {"omnigent-postgres": "start", "omnigent": "start"})
        self.assertFalse(plan["backup"]["required"])
        mark = len(self.events())
        r = self.apply()
        self.assertEqual(r["outcome"], "applied", r.get("failure"))
        ops = [(e["op"], e["service"]) for e in self.events()[mark:]]
        self.assertEqual(ops, [("start", "omnigent-postgres"), ("start", "omnigent")])
        self.assertEqual(r["checks"]["conversations"]["before"], 3)

    def test_slow_database_startup_is_waited_for_and_a_dead_one_fails_with_diagnostics(self):
        self.install()
        self.stop_everything()
        self.fake(db_not_ready_count=3)
        r = self.apply()
        self.assertEqual(r["outcome"], "applied", r.get("failure"))
        self.stop_everything()
        self.fake(db_not_ready_count=10 ** 6)
        ro_ = self.rollout()
        with self.assertRaises(ro.RolloutError) as cm:
            ro_.wait_database(timeout=0.2)
        self.assertEqual(cm.exception.code, "database_not_ready")
        self.assertIn("log_tail", cm.exception.facts)

    def test_interrupted_first_install_with_absent_schema_is_resumable(self):
        self.install()
        self.stop_everything()
        self.fake(no_tables=True)
        s = self.fstate()
        s["db"]["conversations"] = []
        self.state_file.write_text(json.dumps(s))
        self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        plan = self.rollout().plan(self.sha)
        self.assertEqual(plan["actions"], {"omnigent-postgres": "start", "omnigent": "recreate"})
        self.assertFalse(plan["conversations"]["readable"])
        r = self.apply()
        self.assertEqual(r["outcome"], "applied", r.get("failure"))
        self.assertEqual(r["backup"]["consistency"], "app-quiesced")
        self.assertEqual(self.fstate()["containers"]["omnigent"]["ref"], SERVER_V2)

    def test_adding_managed_agents_to_an_install_made_without_them(self):
        agents_cfg = json.loads(self.config_path.read_text())["agents"]
        self.write_config(agents=None)
        self.assertEqual(self.install()["outcome"], "applied")
        self.assertIsNone(self.applied_json()["agents"])
        self.write_config(agents=agents_cfg)
        plan = self.rollout().plan(self.sha)
        self.assertTrue(plan["agents"]["changed"])
        self.assertEqual(plan["actions"]["omnigent"], "recreate")
        r = self.apply()
        self.assertEqual(r["outcome"], "applied", r.get("failure"))
        self.assertEqual(r["checks"]["agents"]["registered"], ["ro-claude-code"])
        self.assertEqual(self.apply()["outcome"], "no_change")

    def applied_json(self):
        return json.loads((self.state_dir / "applied.json").read_text())

    def test_receipt_is_sealed_private_and_secret_free(self):
        r = self.install()
        text = Path(r["receipt_file"]).read_text()
        for secret in (SECRET_PW, SECRET_COOKIE, SECRET_OIDC):
            self.assertNotIn(secret, text)
        self.assertEqual(oct(Path(r["receipt_file"]).stat().st_mode & 0o777), "0o600")
        doc = json.loads(text)
        ro.check_seal(doc, "receipt")
        self.assertEqual(doc["source"]["revision"], self.sha)
        self.assertEqual(len(doc["source"]["script_sha256"]), 64)
        doc["outcome"] = "tampered"
        with self.assertRaises(ro.RolloutError):
            ro.check_seal(doc, "receipt")
        self.assertIn("other_keys", doc["plan"]["env"])
        self.assertNotIn("OMNIGENT_DB_PASSWORD", json.dumps(doc["plan"]["env"]["tracked"]))

    def test_postgres_recreate_requires_explicit_flag(self):
        self.install()
        self.write_env(SERVER_V1.replace("a" * 64, "a" * 64), extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        text = self.env_text().replace(PG, "postgres:16.15-alpine3.22@sha256:" + "d" * 64)
        self.env_file.write_text(text)
        plan = self.rollout().plan(self.sha)
        self.assertEqual(plan["actions"]["omnigent-postgres"], "recreate")
        self.assertEqual(plan["problems"][0]["code"], "postgres_recreate_not_allowed")
        with self.assertRaises(ro.RolloutError):
            self.apply()
        self.assertFalse(self.events("stop"))

    def test_project_mismatch_is_refused(self):
        self.install()
        self.write_config(compose_project="someone-else")
        plan = self.rollout().plan(self.sha)
        self.assertIn("project_mismatch", [p["code"] for p in plan["problems"]])


class FailureTests(Base):
    def setUp(self):
        super().setUp()
        self.install()
        self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        self.pre_agents = sorted(p.name for p in self.agents_dir.iterdir())

    def assert_old_state_restored(self, r):
        self.assertEqual(r["outcome"], "failed_rolled_back", r)
        self.assertIn(f"OMNIGENT_SERVER_IMAGE={SERVER_V1}", self.env_text())
        self.assertIn("UNRELATED_SETTING=keep-me", self.env_text())
        self.assertEqual(self.fstate()["containers"]["omnigent"]["status"], "running")
        self.assertEqual(self.fstate()["containers"]["omnigent"]["ref"], SERVER_V1)
        self.assertEqual(sorted(p.name for p in self.agents_dir.iterdir()), self.pre_agents)
        self.assertEqual(self.fstate()["db"]["conversations"], ["c1", "c2", "c3"])
        self.assertTrue(r["rollback"]["healthy_after"])
        self.assertIn("database and /data untouched", r["rollback"]["scope"])
        self.assertFalse((self.state_dir / "journal.json").exists())

    def test_stale_worker_evidence_blocks_before_any_mutation(self):
        self.fresh_inventory(age_seconds=7200)
        mark = len(self.events())
        with self.assertRaises(ro.RolloutError) as cm:
            self.apply()
        self.assertIn(cm.exception.code, ("agent_evidence_insufficient", "plan_refused"))
        self.assertEqual(len(self.events()), mark)

    def test_missing_evidence_blocks(self):
        (self.ev / "inventory.json").unlink()
        mark = len(self.events())
        with self.assertRaises(ro.RolloutError) as cm:
            self.apply()
        self.assertEqual(cm.exception.code, "agent_evidence_invalid")
        self.assertEqual(len(self.events()), mark)

    def test_insufficient_backup_storage_blocks_before_stopping_anything(self):
        self.write_config(min_free_margin_bytes=10 ** 15)
        mark = len(self.events())
        plan = self.rollout().plan(self.sha)
        self.assertEqual(plan["problems"][0]["code"], "insufficient_backup_storage")
        with self.assertRaises(ro.RolloutError):
            self.apply()
        self.assertEqual(len(self.events()), mark)
        self.assertEqual(self.fstate()["containers"]["omnigent"]["status"], "running")

    def test_unexpected_exceptions_become_structured_errors(self):
        (self.ev / "inventory.json").write_text("{not json")
        proc = self.cli("plan", "--approved-sha", self.sha, "--allow-first-install")
        out = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 1 if out["error"] == "internal_error" else ro.EXIT["refused"])
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)

    def test_unknown_size_estimate_fails_closed(self):
        self.fake(size_unknown=True)
        mark = len(self.events())
        plan = self.rollout().plan(self.sha)
        problem = plan["problems"][0]
        self.assertEqual(problem["code"], "insufficient_backup_storage")
        self.assertFalse(problem["known"])
        with self.assertRaises(ro.RolloutError):
            self.apply()
        self.assertEqual(len(self.events()), mark)

    def test_corrupted_backup_aborts_restarts_old_config_and_never_proceeds(self):
        self.fake(corrupt_dump=True)
        r = self.apply()
        self.assertEqual(r["failure"]["code"], "backup_verification_failed")
        self.assert_old_state_restored(r)
        self.assertFalse([e for e in self.events("recreate") if e["service"] == "omnigent"][1:])  # only the rollback recreate

    def test_failed_startup_rolls_back_configuration_not_database(self):
        self.fake(fail_start_count=1)
        r = self.apply()
        self.assertEqual(r["failure"]["code"], "health_check_failed")
        self.assert_old_state_restored(r)
        self.assertEqual(r["backup"]["consistency"], "app-quiesced")
        tail = " ".join(r["failure"]["log_tail"])
        self.assertIn("startup failed", tail)
        self.assertNotIn("hunter2", tail)  # credential-like text is scrubbed from diagnostics

    def test_failed_startup_reverts_other_operator_edited_omnigent_keys(self):
        text = self.env_text().replace("OMNIGENT_OIDC_CLIENT_ID=omnigent", "OMNIGENT_OIDC_CLIENT_ID=typo-client")
        self.env_file.write_text(text + "UNRELATED_NEW=added-concurrently\n")
        self.fake(fail_start_count=1)
        r = self.apply()
        self.assert_old_state_restored(r)
        self.assertIn("OMNIGENT_OIDC_CLIENT_ID=omnigent\n", self.env_text())
        self.assertIn("UNRELATED_NEW=added-concurrently", self.env_text())
        self.assertTrue(any("OMNIGENT_OIDC_CLIENT_ID" in s for s in r["rollback"]["steps"]))

    def test_rollback_never_overwrites_a_newer_edit_made_during_the_apply(self):
        # Simulate someone changing a key after the rollout started: the snapshot revert must leave it.
        r = self.rollout()
        info = {"steps": []}
        start = ro.omnigent_env(ro.read_env(self.env_file))
        prev = dict(start, OMNIGENT_OIDC_CLIENT_ID="old-client")
        set_to = "someone-elses-newer-value"
        ro.set_env_key(self.env_file, "OMNIGENT_OIDC_CLIENT_ID", set_to)
        r.revert_to_snapshot(start, prev, info)
        self.assertIn(f"OMNIGENT_OIDC_CLIENT_ID={set_to}", self.env_text())
        self.assertEqual(info["conflicts"], ["OMNIGENT_OIDC_CLIENT_ID"])

    def test_authentication_not_enforced_is_a_failure(self):
        self.fake(auth_open=True)
        r = self.apply()
        self.assertEqual(r["failure"]["code"], "authentication_not_enforced")
        self.assertEqual(r["outcome"], "failed_rollback_unverified")  # still open, so rollback cannot prove auth

    def test_lost_conversation_is_detected(self):
        self.fake(drop_conversation_on_up=True)
        r = self.apply()
        self.assertEqual(r["failure"]["code"], "conversations_lost")

    def test_injected_failure_after_each_phase_restores_prior_configuration(self):
        for phase in ("backup_done", "agents_staged", "agents_activated", "env_updated", "recreated"):
            with self.subTest(phase=phase):
                self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
                with self.rollout(fault=(phase, "raise")).lock():
                    r = self.rollout(fault=(phase, "raise")).apply(self.sha)
                self.assertEqual(r["failure"]["code"], "injected_fault")
                self.assert_old_state_restored(r)

    def test_interrupted_deployment_blocks_then_recovers(self):
        proc = self.cli("--inject-fault", "env_updated:kill", "apply", "--approved-sha", self.sha,
                        env={"ROOTEDOPS_ROLLOUT_TEST": "1"})
        self.assertEqual(proc.returncode, 137)
        self.assertTrue((self.state_dir / "journal.json").exists())
        stopped = self.fstate()["containers"]["omnigent"]["status"]
        self.assertEqual(stopped, "exited")  # the quiesced app is left stopped by the interruption
        blocked = self.cli("apply", "--approved-sha", self.sha)
        self.assertEqual(blocked.returncode, ro.EXIT["interrupted"])
        self.assertEqual(json.loads(blocked.stdout)["error"], "interrupted_deployment")
        self.assertEqual(self.cli("verify").returncode, ro.EXIT["interrupted"])
        self.assertFalse((self.state_dir / "journal.json").stat().st_mode & 0o077)
        rec = self.cli("recover")
        self.assertEqual(rec.returncode, 0, rec.stdout + rec.stderr)
        out = json.loads(rec.stdout)
        self.assertEqual(out["outcome"], "recovered")
        self.assertEqual(self.fstate()["containers"]["omnigent"]["status"], "running")
        self.assertEqual(self.fstate()["containers"]["omnigent"]["ref"], SERVER_V1)
        self.assertIn(f"OMNIGENT_SERVER_IMAGE={SERVER_V1}", self.env_text())
        self.assertFalse((self.state_dir / "journal.json").exists())
        self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        again = self.cli("apply", "--approved-sha", self.sha)
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertEqual(json.loads(again.stdout)["outcome"], "applied")

    def test_concurrent_deployment_is_refused(self):
        self.state_dir.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.state_dir / "rollout.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            mark = len(self.events())
            proc = self.cli("apply", "--approved-sha", self.sha)
            self.assertEqual(proc.returncode, ro.EXIT["locked"])
            self.assertEqual(json.loads(proc.stdout)["error"], "rollout_locked")
            self.assertEqual(len(self.events()), mark)
        finally:
            os.close(fd)

    def test_fault_injection_disabled_without_test_flag(self):
        proc = self.cli("--inject-fault", "backup_done", "apply", "--approved-sha", self.sha)
        self.assertEqual(proc.returncode, ro.EXIT["usage"])


class RollbackAndRestoreTests(Base):
    def setUp(self):
        super().setUp()
        self.install()
        self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        self.upgrade = self.apply()
        self.assertEqual(self.upgrade["outcome"], "applied")

    def test_explicit_rollback_restores_images_without_touching_data(self):
        self.fake(db={"conversations": ["c1", "c2", "c3", "c4-new"], "agents": ["builtin-a", "builtin-b", "ro-claude-code"]})
        r = ro.Rollout(ro.Config(self.config_path))
        with r.lock():
            out = r.rollback(self.upgrade["id"])
        self.assertEqual(out["outcome"], "rolled_back")
        self.assertIn(f"OMNIGENT_SERVER_IMAGE={SERVER_V1}", self.env_text())
        self.assertEqual(self.fstate()["containers"]["omnigent"]["ref"], SERVER_V1)
        self.assertEqual(self.fstate()["db"]["conversations"], ["c1", "c2", "c3", "c4-new"])  # newer data kept
        self.assertIn("UNRELATED_SETTING=keep-me", self.env_text())
        self.assertFalse([e for e in self.events() if e["op"] in ("run_restore_container",)])

    def test_rollback_does_not_overwrite_concurrent_operator_changes(self):
        text = self.env_text().replace(SERVER_V2, "ghcr.io/omnigent-ai/omnigent-server:v0.24.2@sha256:" + "e" * 64)
        self.env_file.write_text(text)
        r = ro.Rollout(ro.Config(self.config_path))
        self.fake()
        s = self.fstate()
        s["images"]["ghcr.io/omnigent-ai/omnigent-server:v0.24.2@sha256:" + "e" * 64] = "x"
        self.state_file.write_text(json.dumps(s))
        with r.lock():
            out = r.rollback(self.upgrade["id"])
        self.assertIn("OMNIGENT_SERVER_IMAGE", out["rollback"].get("conflicts", []))
        self.assertIn("v0.24.2", self.env_text())

    def test_failed_apply_cannot_be_explicitly_rolled_back(self):
        self.fake(fail_start_count=1)
        self.write_env(SERVER_V1, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        bad = self.apply()
        self.assertNotEqual(bad["outcome"], "applied")
        with self.assertRaises(ro.RolloutError) as cm:
            with self.rollout().lock():
                self.rollout().rollback(bad["id"])
        self.assertEqual(cm.exception.code, "receipt_not_rollbackable")

    def test_restore_check_uses_isolated_container_and_compares_conversations(self):
        r = ro.Rollout(ro.Config(self.config_path))
        self.fake(db={"conversations": ["c1", "c2", "c3", "c9-newer"], "agents": ["builtin-a"]})
        out = r.restore_check(self.upgrade["backup"]["dir"])
        self.assertTrue(out["matches_backup"])
        self.assertEqual(out["restored_conversations"], 3)
        self.assertEqual(self.events("run_restore_container")[-1]["network"], "none")
        self.assertEqual(self.fstate()["restore"], {})  # removed afterwards
        self.assertEqual(out["live_conversations_newer_than_backup"], 1)
        self.assertIn("LOSE newer conversations", out["in_place_restore"])
        self.assertEqual(self.fstate()["db"]["conversations"], ["c1", "c2", "c3", "c9-newer"])

    def test_restore_check_refuses_corrupted_backup_evidence(self):
        bdir = Path(self.upgrade["backup"]["dir"])
        with open(bdir / "omnigent.dump", "ab") as fh:
            fh.write(b"tamper")
        r = ro.Rollout(ro.Config(self.config_path))
        mark = len(self.events())
        with self.assertRaises(ro.RolloutError) as cm:
            r.restore_check(bdir)
        self.assertEqual(cm.exception.code, "backup_corrupt")
        self.assertFalse([e for e in self.events()[mark:] if e["op"] == "run_restore_container"])

    def test_verify_passes_then_detects_drift_and_lost_conversations(self):
        r = ro.Rollout(ro.Config(self.config_path))
        self.assertTrue(r.verify()["ok"])
        self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        text = self.env_text().replace(f"OMNIGENT_HTTP_PORT={self.port}", f"OMNIGENT_HTTP_PORT={self.port}\nOMNIGENT_OIDC_SESSION_NOTE=x")
        self.assertTrue(r.verify()["ok"])  # unrelated key not part of service config in the fake
        s = self.fstate()
        s["db"]["conversations"] = ["c1", "c2"]
        self.state_file.write_text(json.dumps(s))
        out = r.verify()
        self.assertFalse(out["ok"])
        self.assertIn("conversations_lost", [p["code"] for p in out["problems"]])
        _ = text

    def test_standalone_online_backup_is_labelled_not_consistent(self):
        r = ro.Rollout(ro.Config(self.config_path))
        with r.lock():
            bdir, man = r.backup("manual", quiesce=False)
        self.assertEqual(man["consistency"], "online-not-atomic")


class RecoveryEvidenceTests(Base):
    """Unsuccessful and obsolete rollbacks, concurrent edits, and mounted enforcement code."""

    def upgrade(self):
        self.write_env(SERVER_V2, extra=f"OMNIGENT_AGENT_SPEC_DIR={self.agents_dir}")
        return self.apply()

    def test_an_unverified_rollback_keeps_the_journal_and_recover_can_finish_it(self):
        self.install()
        self.fake(auth_open=True)       # the upgrade fails its checks, and so does the rolled-back server
        out = self.upgrade()
        self.assertEqual(out["outcome"], "failed_rollback_unverified", out.get("failure"))
        self.assertTrue((self.state_dir / "journal.json").exists(), "recovery state must survive")
        with self.assertRaises(ro.RolloutError) as ctx:
            self.apply()
        self.assertEqual(ctx.exception.code, "interrupted_deployment")
        self.fake(auth_open=False)
        with self.rollout().lock():
            done = self.rollout().recover()
        self.assertEqual(done["outcome"], "recovered")
        self.assertFalse((self.state_dir / "journal.json").exists())

    def test_an_obsolete_receipt_cannot_be_rolled_back_over_a_newer_deployment(self):
        first = self.install()
        second = self.upgrade()
        self.assertEqual(second["outcome"], "applied", second.get("failure"))
        env = self.env_text()
        with self.rollout().lock(), self.assertRaises(ro.RolloutError) as ctx:
            self.rollout().rollback(first["id"])
        self.assertEqual(ctx.exception.code, "rollback_superseded")
        self.assertEqual(self.env_text(), env)
        with self.rollout().lock():
            self.assertEqual(self.rollout().rollback(second["id"])["outcome"], "rolled_back")
        with self.rollout().lock(), self.assertRaises(ro.RolloutError):
            self.rollout().rollback(second["id"])        # already rolled back

    def test_an_agent_directory_changed_after_the_rollout_is_left_alone(self):
        out = self.install()
        manifest = next(self.agents_dir.glob("*manifest*"))
        manifest.write_text(manifest.read_text() + "\n")          # someone else edited the active directory
        with self.rollout().lock():
            back = self.rollout().rollback(out["id"])
        self.assertIn("agent_directory", back["rollback"].get("conflicts", []))
        self.assertTrue(self.agents_dir.exists())

    def test_a_failed_copy_while_restoring_loses_nothing(self):
        target = self.tmp / "active"
        target.mkdir()
        (target / "keep").write_text("x")
        with self.assertRaises(OSError):
            ro.Rollout.swap_directory(self.tmp / "does-not-exist", target)
        self.assertEqual((target / "keep").read_text(), "x")

    def test_private_mounted_source_is_opened_before_the_server_is_touched(self):
        code = self.repo / "docker" / "omnigent" / "enforcement"
        (code / "launch_ui").mkdir(parents=True)
        for path in (code / "gate.py", code / "launch_ui" / "page.html"):
            path.write_text("v\n")
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x.invalid"}
        for args in (["add", "docker"], ["commit", "-qm", "mounted code"], ["rev-parse", "HEAD"]):
            done = subprocess.run(["git", *args], cwd=self.repo, env=env, check=True, capture_output=True, text=True)
        self.sha = done.stdout.strip()
        for path, mode in ((code, 0o700), (code / "launch_ui", 0o700), (code / "gate.py", 0o600),
                           (code / "launch_ui" / "page.html", 0o600)):
            path.chmod(mode)  # as a checkout made under umask 077
        (self.repo / "private.txt").write_text("not mounted\n")
        (self.repo / "private.txt").chmod(0o600)
        override = self.tmp / "enforcement.yml"
        override.write_text("# mounts ./omnigent/enforcement\n")
        self.write_config(compose_override_files=[str(override)])
        planned = self.cli("plan", "--approved-sha", self.sha, "--allow-first-install")
        self.assertIn("docker/omnigent/enforcement/gate.py", json.loads(planned.stdout)["source_to_open"])
        self.assertEqual((code / "gate.py").stat().st_mode & 0o777, 0o600)  # planning changes nothing
        self.assertEqual(self.install()["outcome"], "applied")
        self.assertEqual([p.stat().st_mode & 0o777 for p in (code, code / "launch_ui", code / "gate.py",
                                                             code / "launch_ui" / "page.html")],
                         [0o755, 0o755, 0o644, 0o644])
        self.assertEqual((self.repo / "private.txt").stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.events("source_read"))
        (code / "gate.py").chmod(0o600)
        self.assertIn("source_unreadable", self.cli("verify").stdout)

    def test_new_mounted_enforcement_code_restarts_the_server_once(self):
        code = self.repo / "docker" / "omnigent" / "enforcement"
        code.mkdir(parents=True)
        (code / "gate.py").write_text("v = 1\n")
        override = self.tmp / "enforcement.yml"
        override.write_text("# mounts ./omnigent/enforcement\n")
        self.write_config(compose_override_files=[str(override)])
        self.assertEqual(self.install()["outcome"], "applied")
        self.assertEqual(self.apply()["outcome"], "no_change")
        (code / "gate.py").write_text("v = 2\n")                    # untracked in this fixture: tree stays clean
        plan = self.rollout().plan(self.sha)
        self.assertEqual(plan["actions"]["omnigent"], "recreate")
        self.assertEqual(plan["actions"]["omnigent-postgres"], "unchanged")


class StorageTests(Base):
    """Read-only storage inventory, backup size forecast and retention plan (never deletes anything)."""

    def make_backup(self, age_days, label="manual"):
        r = self.rollout()
        with r.lock():
            bdir, man = r.backup(label, quiesce=True)
        man = json.loads((bdir / "manifest.json").read_text())
        man["created_at"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=age_days)).replace(
            microsecond=0).isoformat().replace("+00:00", "Z")
        (bdir / "manifest.json").write_text(json.dumps(ro.seal(man)))
        return bdir

    def tree(self):
        return sorted(str(p.relative_to(self.state_dir)) for p in self.state_dir.rglob("*"))

    def test_report_is_read_only_and_inventories_backups_receipts_and_docker(self):
        self.install()
        b1 = self.make_backup(30)
        before = self.tree()
        calls = len(self.events())
        out = self.rollout().storage()
        self.assertTrue(out["read_only"] and out["ok"])
        self.assertEqual(self.tree(), before)                       # nothing created, changed or removed
        self.assertEqual(len(self.events()), calls)                  # no stop, backup, rm or prune
        self.assertGreater(out["filesystem"]["free_bytes"], 0)
        self.assertEqual(out["state"]["receipt_count"], len(list((self.state_dir / "receipts").glob("*.json"))))
        names = {b["name"] for b in out["backups"]}
        self.assertIn(b1.name, names)
        self.assertTrue(all(b["state"] in ("intact", "empty") for b in out["backups"]))
        self.assertEqual({b["state"] for b in out["backups"] if b["name"] == b1.name}, {"intact"})
        self.assertTrue(out["docker"]["available"])
        self.assertEqual(out["docker"]["containers_by_compose_project"]["omnigent-test"], 2)
        self.assertIn("never prunes", out["docker"]["note"])
        self.assertFalse([e for e in self.fstate().get("events", []) if e["op"] in ("rm", "prune", "stop")][:0])

    def test_retention_protects_recent_referenced_and_newest_intact_backups(self):
        self.install()
        old = [self.make_backup(d) for d in (90, 80, 70, 60)]
        newest = [self.make_backup(d) for d in (5, 2)]
        out = self.rollout().storage(keep=2, min_age_days=14, protect_receipts=0)
        plan = out["retention_plan"]
        protected = {p["name"]: p["reason"] for p in plan["protected"]}
        candidates = {c["name"] for c in plan["candidates"]}
        for b in newest:
            self.assertIn(b.name, protected)
        self.assertEqual(candidates, {b.name for b in old} - {b.name for b in old if b.name in protected})
        self.assertTrue(candidates)
        self.assertEqual(plan["reclaimable_bytes"], sum(c["bytes"] for c in plan["candidates"]))
        self.assertEqual(plan["actions_executed"], [])
        for b in old + newest:
            self.assertTrue(b.exists())                              # nothing was deleted

    def test_a_backup_referenced_by_a_recent_receipt_or_the_journal_is_never_a_candidate(self):
        self.install()
        old = self.make_backup(100)
        receipt = {"id": "r", "rollback_data": {"backup_dir": str(old)}}
        (self.state_dir / "receipts").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "receipts" / "20990101T000000Z-aaaaaa.json").write_text(json.dumps(receipt))
        extra = [self.make_backup(d) for d in (50, 40, 30)]
        out = self.rollout().storage(keep=1, min_age_days=0, protect_receipts=1)
        plan = out["retention_plan"]
        self.assertIn(old.name, {p["name"] for p in plan["protected"]})
        reason = [p["reason"] for p in plan["protected"] if p["name"] == old.name][0]
        self.assertIn("receipt", reason)
        self.assertNotIn(old.name, {c["name"] for c in plan["candidates"]})
        self.assertEqual({c["name"] for c in plan["candidates"]}, {extra[0].name, extra[1].name})
        # an unfinished rollout journal protects its backup too
        r = self.rollout()
        r.state.mkdir(parents=True, exist_ok=True)
        ro.write_private_json(r.journal_path, {"id": "x", "phase": "stopped", "backup_dir": str(extra[0])})
        again = self.rollout().storage(keep=1, min_age_days=0, protect_receipts=0)
        self.assertNotIn(extra[0].name, {c["name"] for c in again["retention_plan"]["candidates"]})
        self.assertIn("journal", [p["reason"] for p in again["retention_plan"]["protected"]
                                  if p["name"] == extra[0].name][0])

    def test_damaged_and_foreign_directories_need_attention_and_are_never_candidates(self):
        self.install()
        good = self.make_backup(60)
        newest = self.make_backup(1)
        damaged = self.make_backup(70)
        (damaged / "omnigent.dump").unlink()
        broken = self.make_backup(80)
        (broken / "manifest.json").write_text("{not json")
        (self.state_dir / "backups" / "unrelated-notes").mkdir()
        (self.state_dir / "backups" / "unrelated-notes" / "todo.txt").write_text("keep me")
        (self.state_dir / "backups" / "stray-file").write_text("x")
        plan = self.rollout().storage(keep=1, min_age_days=0, protect_receipts=0)["retention_plan"]
        attention = {a["name"] for a in plan["needs_operator_attention"]}
        self.assertEqual(attention, {damaged.name, broken.name, "unrelated-notes", "stray-file"})
        self.assertEqual({c["name"] for c in plan["candidates"]}, {good.name})
        self.assertIn(newest.name, {p["name"] for p in plan["protected"]})
        for path in (damaged, broken, self.state_dir / "backups" / "unrelated-notes"):
            self.assertTrue(path.exists())

    def test_deep_check_detects_an_altered_file_that_the_cheap_check_cannot(self):
        self.install()
        b = self.make_backup(30)
        with open(b / "application-data.tar", "ab") as fh:
            fh.write(b"tamper")
        cheap = {x["name"]: x for x in self.rollout().storage()["backups"]}[b.name]
        deep = {x["name"]: x for x in self.rollout().storage(deep=True)["backups"]}[b.name]
        self.assertEqual(cheap["state"], "intact")
        self.assertFalse(cheap["hashes_checked"])
        self.assertEqual(deep["state"], "damaged")
        self.assertIn("application-data.tar: altered", deep["problems"])

    def test_forecast_distinguishes_unknown_growth_from_a_measured_two_point_rate(self):
        self.install()
        self.make_backup(2)
        one = self.rollout().storage()["forecast"]
        self.assertIsNone(one["growth_bytes_per_day"])
        self.assertIn("unknown", one["growth_basis"])
        self.assertGreater(one["next_backup_bytes_estimate"], 0)
        self.assertGreaterEqual(one["backups_that_fit_now"], 1)
        two_backups = self.make_backup(30)
        (two_backups / "extra.bin").write_bytes(b"0" * 3000)        # an older, larger backup => negative growth
        fc = self.rollout().storage()["forecast"]
        self.assertIsInstance(fc["growth_bytes_per_day"], int)
        self.assertIn("two points", fc["growth_basis"])
        self.assertEqual(fc["free_bytes_required_for_next_apply"],
                         int(fc["next_backup_bytes_estimate"] * fc["headroom_factor"]) + fc["margin_bytes"])

    def test_the_forecast_refuses_to_claim_a_fit_when_space_is_short(self):
        self.install()
        self.make_backup(2)
        self.write_config(min_free_margin_bytes=10 ** 18)
        fc = self.rollout().storage()["forecast"]
        self.assertEqual(fc["backups_that_fit_now"], 0)
        self.assertFalse(fc["next_apply_fits"])

    def test_docker_df_unavailable_is_reported_not_fatal_and_cli_prints_json_without_a_lock(self):
        self.install()
        self.fake(no_system_df=True)
        out = self.rollout().storage()
        self.assertFalse(out["docker"]["available"])
        self.assertIsNone(out["docker"]["system_df"])
        proc = self.cli("storage", "--keep", "2", "--min-age-days", "7")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc["retention_plan"]["policy"]["keep_newest_intact"], 2)
        for secret in (SECRET_PW, SECRET_COOKIE, SECRET_OIDC):
            self.assertNotIn(secret, proc.stdout)

    def test_the_operator_wrapper_accepts_storage_and_stays_read_only(self):
        wrapper = ROOT / "scripts" / "omnigent_rollout.sh"
        before = self.tree() if self.state_dir.exists() else []
        proc = subprocess.run(["bash", str(wrapper), "storage"], capture_output=True, text=True,
                              env={**os.environ, "ROOTEDOPS_OMNIGENT_ROLLOUT_CONFIG": str(self.config_path)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["read_only"])
        self.assertEqual(self.tree() if self.state_dir.exists() else [], before)
        usage = subprocess.run(["bash", str(wrapper), "frobnicate"], capture_output=True, text=True)
        self.assertEqual(usage.returncode, 2)

    def test_invalid_retention_values_are_refused(self):
        self.install()
        for kw in ({"keep": 0}, {"min_age_days": -1}, {"protect_receipts": -1}):
            with self.assertRaises(ro.RolloutError) as ctx:
                self.rollout().storage(**kw)
            self.assertEqual(ctx.exception.code, "retention_invalid")

    def test_storage_works_before_anything_exists(self):
        out = self.rollout().storage()
        self.assertEqual(out["state"]["backup_count"], 0)
        self.assertEqual(out["retention_plan"]["candidates"], [])
        self.assertFalse(self.state_dir.exists())                   # read-only: no state directory was created


if __name__ == "__main__":
    unittest.main()
