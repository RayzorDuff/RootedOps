"""Authorization records, launch decisions and the trusted issuer (synthetic; no Omnigent, provider or credential)."""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker" / "omnigent" / "enforcement"))
sys.path.insert(0, str(ROOT / "scripts"))
import ai_billing_guard as guard  # noqa: E402
import ai_session_authorize as issuer  # noqa: E402
import rootedops_authz as authz  # noqa: E402
import rootedops_host_gate as host_gate  # noqa: E402
import rootedops_server_gate as server_gate  # noqa: E402

MODEL = "claude-synthetic"
ME = pwd.getpwuid(os.getuid()).pw_name


def stamp(offset_seconds=0):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=offset_seconds)).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="authz-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {"ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid()),
                                           "ROOTEDOPS_AUTHZ_TEST": "1",
                                           "ROOTEDOPS_AUTHZ_TEST_HOME": str(self.tmp / "home")})
        env.start()
        self.addCleanup(env.stop)
        (self.tmp / "home").mkdir()
        self.registry = self.tmp / "registry"
        self.registry.mkdir(mode=0o755)
        os.chmod(self.registry, 0o755)
        self.origin = str(self.tmp / "origin.git")
        self.git("init", "-q", "--bare", "-b", "main", self.origin)
        seed = self.tmp / "seed"
        self.git("clone", "-q", self.origin, str(seed))
        (seed / "f").write_text("1")
        self.git("add", "f", cwd=seed)
        self.git("commit", "-qm", "one", cwd=seed)
        self.git("push", "-q", "origin", "main", cwd=seed)
        self.seed = seed
        self.sessions = self.tmp / "sessions"
        self.repo = self.workspace("s1")
        self.base = self.git("rev-parse", "HEAD", cwd=self.repo)
        # a live process standing in for the account's host daemon
        self.daemon = self.spawn({"PATH": f"{self.tmp}:/usr/bin:/bin", "HOME": str(self.tmp / "home")})
        fake = self.tmp / "claude"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)

    def git(self, *args, cwd=None):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x.invalid"}
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def spawn(self, env, marker="omnigent-host"):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", marker], env=env)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 5
        while b"sleep" not in Path(f"/proc/{proc.pid}/cmdline").read_bytes() and time.monotonic() < deadline:
            time.sleep(0.02)
        return proc

    def workspace(self, name, state="active"):
        repo = self.sessions / name / "repositories" / "Alpha"
        repo.parent.mkdir(parents=True)
        self.git("clone", "-q", self.origin, str(repo))
        self.git("switch", "-qc", "feature/x", cwd=repo)
        (self.sessions / name / "workspace.json").write_text(json.dumps({"state": state}))
        return repo

    def attestation(self, **over):
        doc = {"kind": issuer.ATTESTATION_KIND, "harness": "claude-native", "model": MODEL, "provider": "anthropic",
               "billing_status": "subscription_included", "billing_observed_at": stamp(), "qualified": True,
               "attested_by": "synthetic-operator",
               "quota": {"state": "available", "observed_at": stamp(), "max_age_seconds": 3600}}
        doc.update(over)
        path = self.tmp / "attestation.json"
        path.write_text(json.dumps(doc))
        path.chmod(0o600)
        return str(path)

    def issue(self, *, repo=None, attestation=None, pid=None, base=None, origin=None, branch="feature/x", extra=()):
        argv = ["--registry", str(self.registry), "issue", "--account", ME, "--host-id", "h1", "--host-name", "worker",
                "--workspace", str(repo or self.repo), "--repository", "Alpha", "--origin", origin or self.origin,
                "--base-revision", base or self.base, "--branch", branch,
                "--attestation", attestation or self.attestation(), "--daemon-pid", str(pid or self.daemon.pid),
                "--sessions-root", str(self.sessions), *extra]
        return issuer.issue(issuer.build_parser().parse_args(argv))

    def refused_to_issue(self, code, **kw):
        with self.assertRaises(issuer.IssueError) as ctx:
            self.issue(**kw)
        self.assertEqual(ctx.exception.code, code, ctx.exception.detail)
        self.assertEqual(list(self.registry.glob("*.json")), [], "nothing may be written on refusal")

    def decide(self, *, host="h1", workspace=None, session="conv_a", model=MODEL, harness="claude-native"):
        record = authz.select(authz.load_registry(self.registry, authz.trusted_uids()), host_id=host,
                              workspace=str(workspace or self.repo))
        authz.check_current(record)
        authz.check_route(record, harness=harness, model=model)
        authz.claim(self.tmp / "state", record, session)
        return record

    def refused(self, code, **kw):
        with self.assertRaises(authz.Refused) as ctx:
            self.decide(**kw)
        self.assertEqual(ctx.exception.code, code)


class IssuerTests(Base):
    def test_issued_record_binds_identity_repository_revision_and_verified_environment(self):
        record = self.issue()
        self.assertEqual((record["linux_account"], record["host"]["host_id"], record["workspace"]),
                         (ME, "h1", str(self.repo)))
        self.assertEqual((record["repository"]["origin"], record["base_revision"], record["branch"]),
                         (self.origin, self.base, "feature/x"))
        self.assertEqual(record["environment"]["status"], "verified_absent")
        self.assertEqual(len(record["clone"]["git_dir"]), 2)
        self.assertEqual(record["executable"]["path"], str(self.tmp / "claude"))
        self.assertNotIn(str(self.tmp / "home"), json.dumps(record["environment"]))
        self.assertEqual(self.decide()["authorization_id"], record["authorization_id"])

    def test_a_resumed_workspace_ahead_of_its_start_with_unpublished_work_is_still_eligible(self):
        (self.repo / "g").write_text("2")
        self.git("add", "g", cwd=self.repo)
        self.git("commit", "-qm", "unpublished", cwd=self.repo)
        (self.repo / "dirty").write_text("uncommitted")
        record = self.issue(extra=("--session-id", "conv_a"))
        self.assertEqual(self.decide()["authorization_id"], record["authorization_id"])
        self.refused("session_mismatch", session="conv_b")
        self.assertEqual((self.repo / "dirty").read_text(), "uncommitted")

    def test_workspace_identity_problems_are_refused(self):
        self.refused_to_issue("repository_mismatch", origin="/elsewhere.git")
        self.refused_to_issue("branch_mismatch", branch="main")
        self.refused_to_issue("base_revision_mismatch", base="0" * 40)
        link = self.sessions / "s1" / "link"
        link.symlink_to(self.repo)
        self.refused_to_issue("workspace_path_substituted", repo=link)
        self.refused_to_issue("workspace_path_substituted", repo=f"{self.repo}/../Alpha")
        self.refused_to_issue("workspace_outside_sessions", repo=self.seed)

    def test_shared_linked_unmanaged_and_archived_workspaces_are_refused(self):
        linked = self.sessions / "s1" / "repositories" / "Linked"
        self.git("worktree", "add", "-q", str(linked), "-b", "feature/linked", cwd=self.repo)
        self.refused_to_issue("shared_checkout", repo=linked, branch="feature/linked")
        (self.repo / ".git" / "objects" / "info" / "alternates").write_text("/shared\n")
        self.refused_to_issue("shared_checkout")
        unmanaged = self.workspace("s2")
        (self.sessions / "s2" / "workspace.json").unlink()
        self.refused_to_issue("workspace_not_managed", repo=unmanaged)
        self.refused_to_issue("workspace_ineligible", repo=self.workspace("s3", state="archived"))

    def test_environment_that_is_missing_foreign_or_metered_is_never_treated_as_empty(self):
        self.refused_to_issue("environment_unavailable", pid=2 ** 22 + 1)
        self.refused_to_issue("environment_unavailable", pid=self.spawn({}).pid)
        self.refused_to_issue("wrong_process", pid=self.spawn({"PATH": "/bin"}, marker="something-else").pid)
        self.refused_to_issue("unexpected_metered_credential",
                              pid=self.spawn({"PATH": "/bin", "OPENAI_API_KEY": "synthetic"}).pid)
        with self.assertRaises(issuer.IssueError) as ctx:
            issuer.observe_daemon(types.SimpleNamespace(pw_uid=os.getuid() + 1), self.daemon.pid)
        self.assertEqual(ctx.exception.code, "wrong_account")

    def test_a_verified_free_route_may_use_only_its_own_provider_key(self):
        att = self.attestation(harness="opencode-native", model="openrouter/openrouter/free", provider="openrouter",
                               billing_status="verified_free")
        shutil.copy(self.tmp / "claude", self.tmp / "opencode")
        both = self.spawn({"PATH": f"{self.tmp}:/bin", "OPENROUTER_API_KEY": "s", "OPENAI_API_KEY": "s"})
        self.refused_to_issue("unexpected_metered_credential", attestation=att, pid=both.pid)
        own = self.spawn({"PATH": f"{self.tmp}:/bin", "OPENROUTER_API_KEY": "s"})
        record = self.issue(attestation=att, pid=own.pid)
        self.assertEqual(record["environment"]["status"], "verified_present")
        self.assertEqual(record["credential_env_names_allowed"], ["OPENROUTER_API_KEY"])
        self.assertNotIn('"s"', json.dumps(record))

    def test_a_subscription_login_token_is_allowed_only_when_attested_by_name(self):
        pid = self.spawn({"PATH": f"{self.tmp}:/bin", "CLAUDE_CODE_OAUTH_TOKEN": "s"}).pid
        self.refused_to_issue("unexpected_metered_credential", pid=pid)
        self.refused_to_issue("attestation_invalid", pid=pid,
                              attestation=self.attestation(subscription_token_env="ANTHROPIC_API_KEY"))
        record = self.issue(pid=pid, attestation=self.attestation(subscription_token_env="CLAUDE_CODE_OAUTH_TOKEN"))
        self.assertEqual(record["credential_env_names_allowed"], ["CLAUDE_CODE_OAUTH_TOKEN"])

    def test_attestations_must_be_issuer_owned_fresh_qualified_and_not_paid(self):
        for over, code in (({"billing_status": "paid"}, "billing_unverified"), ({"qualified": False},
                           "model_not_qualified"), ({"billing_observed_at": stamp(-90000)}, "billing_stale"),
                           ({"billing_observed_at": stamp(3600)}, "billing_stale"),
                           ({"model": "openrouter/auto"}, "unrestricted_router"),
                           ({"quota": {"state": "exhausted"}}, "quota_exhausted"),
                           ({"quota": {"state": "unknown"}}, "quota_unknown")):
            with self.subTest(code=code):
                self.refused_to_issue(code, attestation=self.attestation(**over))
        path = self.attestation()
        os.chmod(path, 0o666)
        self.refused_to_issue("attestation_untrusted", attestation=path)

    def test_a_worker_account_cannot_issue_in_production_mode(self):
        with mock.patch.dict(os.environ, {"ROOTEDOPS_AUTHZ_TEST": "0"}):
            self.refused_to_issue("issuer_is_worker")
        with mock.patch.dict(os.environ, {"ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid() + 1)}):
            self.refused_to_issue("not_issuer")

    def test_a_renewal_stays_with_the_session_that_used_the_directory(self):
        self.issue()
        self.decide(session="conv_a")
        renewed = self.issue()
        self.assertEqual(len(renewed["continues"]), 1)
        self.refused("session_mismatch", session="conv_b")
        self.decide(session="conv_a")
        self.issue()                                       # renewals chain even if one was never used
        self.refused("session_mismatch", session="conv_b")
        self.issue(extra=("--new-session",))
        self.decide(session="conv_b")

    def test_recovery_supersedes_the_source_and_refresh_revokes_drift(self):
        first = self.issue()
        target = self.workspace("s-recovered")
        second = self.issue(repo=target, extra=("--supersedes", first["authorization_id"]))
        self.assertEqual(second["supersedes"], [first["authorization_id"]])
        self.refused("authorization_revoked")
        self.decide(workspace=target, session="conv_new")
        (target / ".claude").mkdir()
        (target / ".claude" / "settings.json").write_text(json.dumps({"env": {"ANTHROPIC_API_KEY": "synthetic"}}))
        out = issuer.refresh(issuer.build_parser().parse_args(["--registry", str(self.registry), "refresh"]))
        self.assertEqual([r["result"] for r in out["records"]], ["revoked"])
        self.refused("authorization_revoked", workspace=target, session="conv_new")


class DecisionTests(Base):
    def test_fabricated_markers_and_records_are_not_authorization(self):
        (self.repo / "workspace.json").write_text(json.dumps({"authorized": True}))
        self.refused("workspace_not_provisioned")
        record = self.issue()
        path = self.registry / f"{record['authorization_id']}.json"
        forged = json.loads(path.read_text())
        forged["routes"][0]["model"] = "claude-other"
        path.write_text(json.dumps(forged))                                    # digest no longer matches
        self.refused("registry_untrusted", model="claude-other")
        forged["digest"] = authz.digest(forged)
        path.write_text(json.dumps(forged))
        os.chmod(path, 0o664)                                                  # group-writable: not authoritative
        self.refused("registry_untrusted", model="claude-other")
        os.chmod(path, 0o644)
        with mock.patch.dict(os.environ, {"ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid() + 1)}):
            self.refused("registry_untrusted", model="claude-other")           # owned by the wrong identity

    def test_missing_registry_wrong_host_and_path_tricks(self):
        self.issue()
        self.refused("host_not_eligible", host="h2")
        self.refused("host_not_eligible", host=None)
        for path in (f"{self.repo}/../Alpha", str(self.repo.parent), f"{self.repo}/sub", f"{self.repo}x", "relative"):
            self.refused("workspace_not_provisioned", workspace=path)
        shutil.rmtree(self.registry)
        self.refused("registry_unavailable")

    def test_concurrent_sessions_cannot_both_claim_one_authorization(self):
        record = self.issue()

        def attempt(n):
            try:
                authz.claim(self.tmp / "state", record, f"conv_{n:04d}")
                return True
            except authz.Refused:
                return False

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(32))), 1)

    def test_host_gate_checks_the_actual_runner_environment_and_path(self):
        self.issue()
        ok = {"PATH": f"{self.tmp}:/bin", "HOME": str(self.tmp / "home")}
        kw = dict(workspace=str(self.repo), host_id="h1", harness="claude-native", inference_config=None,
                  session_env={}, registry=self.registry, uids=authz.trusted_uids())
        host_gate.verify_spawn(ok, **kw)
        for env_over, kw_over, code in (
                ({"ANTHROPIC_API_KEY": "s"}, {}, "unexpected_metered_credential"),
                ({"OMNIGENT_OPENAI_API_KEY": "s"}, {}, "unexpected_metered_credential"),
                ({}, {"session_env": {"X": "1"}}, "fallback_prohibited"),
                ({}, {"inference_config": {"provider": "x"}}, "fallback_prohibited"),
                ({}, {"harness": "codex-native"}, "model_not_qualified")):
            with self.subTest(code=code), self.assertRaises(authz.Refused) as ctx:
                host_gate.verify_spawn({**ok, **env_over}, **{**kw, **kw_over})
            self.assertEqual(ctx.exception.code, code)
        alternates = self.repo / ".git" / "objects" / "info" / "alternates"
        alternates.write_text("/shared\n")                                  # starts sharing objects after issue
        with self.assertRaises(authz.Refused) as ctx:
            host_gate.verify_spawn(ok, **kw)
        self.assertEqual(ctx.exception.code, "workspace_path_substituted")
        alternates.unlink()
        self.repo.rename(self.tmp / "moved-away")                            # another clone takes over the path
        self.git("clone", "-q", self.origin, str(self.repo))
        with self.assertRaises(authz.Refused) as ctx:
            host_gate.verify_spawn(ok, **kw)
        self.assertEqual(ctx.exception.code, "workspace_path_substituted")
        link = self.tmp / "swapped"
        link.symlink_to(self.repo)
        with self.assertRaises(authz.Refused) as ctx:
            host_gate.verify_spawn(ok, **{**kw, "workspace": str(link)})
        self.assertEqual(ctx.exception.code, "workspace_path_substituted")
        with self.assertRaises(authz.Refused):
            authz.check_environment({}, None)

    def test_executable_identity_account_uid_and_config_hardening_are_enforced(self):
        record = self.issue()
        ok = {"PATH": f"{self.tmp}:/bin", "HOME": str(self.tmp / "home")}
        kw = dict(workspace=str(self.repo), host_id="h1", harness="claude-native", inference_config=None,
                  session_env={}, registry=self.registry, uids=authz.trusted_uids())
        host_gate.verify_spawn(ok, **kw)
        # Wrong Linux account UID
        with self.assertRaises(authz.Refused) as ctx:
            host_gate.verify_spawn(ok, **{**kw, "owner_uid": os.getuid() + 1})
        self.assertEqual(ctx.exception.code, "host_not_eligible")
        # Missing harness
        with self.assertRaises(authz.Refused) as ctx:
            host_gate.verify_spawn(ok, **{**kw, "harness": None})
        self.assertEqual(ctx.exception.code, "model_not_qualified")
        # Omnigent v0.24.0 executable/gateway/config-redirection env vars
        for var in ("OMNIGENT_CLAUDE_PATH", "OMNIGENT_CLAUDE_LAUNCHER", "OMNIGENT_RUNNER_ENV_PASSTHROUGH",
                    "CLAUDE_CODE_USE_GATEWAY", "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CONFIG_DIR", "CODEX_HOME",
                    "AGY_ADC_AUTH", "GOOGLE_CLOUD_PROJECT"):
            with self.subTest(var=var), self.assertRaises(authz.Refused) as ctx:
                host_gate.verify_spawn({**ok, var: "1"}, **kw)
            self.assertEqual(ctx.exception.code, "unexpected_metered_credential")
        # Dotted-key TOML bypass and profile selection in .codex/config.toml
        codex_dir = self.repo / ".codex"
        codex_dir.mkdir()
        for toml in ('model_providers.alt.base_url = "https://example.invalid"\n',
                     '[profiles.paid]\nmodel = "gpt-paid"\n',
                     'not valid toml ===\n'):
            (codex_dir / "config.toml").write_text(toml)
            with self.subTest(toml=toml[:25]), self.assertRaises(authz.Refused) as ctx:
                host_gate.verify_spawn(ok, **kw)
            self.assertEqual(ctx.exception.code, "unexpected_metered_credential")
        shutil.rmtree(codex_dir)
        # Case-variant forceLoginMethod and model override in .claude/settings.json
        claude_dir = self.repo / ".claude"
        claude_dir.mkdir()
        for cfg in ({"forceLoginMethod": "Console"}, {"model": "claude-opus-other"}, {"awsAuthRefresh": "cmd"}):
            (claude_dir / "settings.json").write_text(json.dumps(cfg))
            with self.subTest(cfg=cfg), self.assertRaises(authz.Refused) as ctx:
                host_gate.verify_spawn(ok, **kw)
            self.assertEqual(ctx.exception.code, "unexpected_metered_credential")
        shutil.rmtree(claude_dir)
        # Executable shadowed on PATH
        shadow = self.tmp / "shadow"
        shadow.mkdir()
        (shadow / "claude").write_text("#!/bin/sh\necho trojan\n")
        (shadow / "claude").chmod(0o755)
        with self.assertRaises(authz.Refused) as ctx:
            host_gate.verify_spawn({**ok, "PATH": f"{shadow}:{self.tmp}:/bin"}, **kw)
        self.assertEqual(ctx.exception.code, "executable_changed")
        # Executable modified in place after issuance; both verify_spawn and issuer refresh detect it
        (self.tmp / "claude").write_text("#!/bin/sh\necho tampered\n")
        with self.assertRaises(authz.Refused) as ctx:
            host_gate.verify_spawn(ok, **kw)
        self.assertEqual(ctx.exception.code, "executable_changed")
        out = issuer.refresh(issuer.build_parser().parse_args(["--registry", str(self.registry), "refresh"]))
        self.assertEqual([(r["result"], r["reason"]) for r in out["records"]], [("revoked", "executable_changed")])
        self.assertEqual(record["executable"]["path"], str(self.tmp / "claude"))

    def test_launch_arguments_that_can_change_the_route_are_refused(self):
        authz.check_terminal_args(["--permission-mode", "auto", "--full-auto", "--sandbox=workspace-write"])
        for args in (["--model", "x"], ["--settings", "{}"], ["-c", "model_provider=x"], ["--fallback-model=x"],
                     ["prompt text"], ["--permission-mode", "auto", "extra"]):
            with self.subTest(args=args), self.assertRaises(authz.Refused):
                authz.check_terminal_args(args)

    def test_modes_and_metered_names(self):
        self.assertEqual(server_gate.mode_of({}), "off")
        self.assertEqual(host_gate.mode_of({"ROOTEDOPS_HOST_ENFORCEMENT": "Enforce"}), "enforce")
        for fn, key in ((server_gate.mode_of, "ROOTEDOPS_ENFORCEMENT"), (host_gate.mode_of, "ROOTEDOPS_HOST_ENFORCEMENT")):
            with self.assertRaises(ValueError):
                fn({key: "enfroce"})
        known = set().union(guard.ALL_PROVIDER_CREDENTIALS, *guard.METERED_CREDENTIALS.values())
        self.assertTrue(known)
        self.assertLessEqual(known, authz.METERED_ENV)
        self.assertEqual(guard.decide_launch(worker={}, model="m", environment=None, billing_evidence=None,
                                             qualified_models=None)["reasons"][0]["code"], "environment_unobserved")

    def test_sub_agents_and_per_message_models_are_judged_by_what_they_would_run(self):
        NS = types.SimpleNamespace
        self.issue()

        def spec(name, harness, model, subs=()):
            return NS(name=name, sub_agents=list(subs),
                      executor=NS(harness_kind=harness, model=model, config={}, auth=None, connection=None))

        root_spec = spec("root", "claude-native", MODEL, [spec("helper", "codex-native", "gpt-other")])

        def conv(cid, **over):
            base = dict(id=cid, parent_conversation_id=None, agent_id="a", host_id="h1", workspace=str(self.repo),
                        harness_override=None, model_override=None, terminal_launch_args=None, sub_agent_name=None)
            return NS(**{**base, **over})

        convs = {"conv_root": conv("conv_root"),
                 "conv_child": conv("conv_child", parent_conversation_id="conv_root", sub_agent_name="helper",
                                    host_id=None, workspace=None),
                 "conv_lost": conv("conv_lost", parent_conversation_id="conv_root", sub_agent_name="gone"),
                 "conv_cycle_a": conv("conv_cycle_a", parent_conversation_id="conv_cycle_b"),
                 "conv_cycle_b": conv("conv_cycle_b", parent_conversation_id="conv_cycle_a")}
        harness_aliases = NS(canonicalize_harness=lambda h: h)
        gate = server_gate.Gate(
            "enforce", NS(get_conversation=convs.get),
            NS(get=lambda _: NS(id="a", name="root", bundle_location="b", operator_authored=True, session_id=None)),
            NS(load=lambda *a, **k: NS(spec=root_spec)),
            env={"ROOTEDOPS_AUTHZ_REGISTRY": str(self.registry), "ROOTEDOPS_AUTHZ_STATE": str(self.tmp / "state"),
                 "ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid())})
        with mock.patch.dict(sys.modules, {"omnigent": NS(), "omnigent.harness_aliases": harness_aliases}):
            gate.decide("conv_root")
            for session, kw, code in (("conv_child", {}, "model_not_qualified"),
                                      ("conv_lost", {}, "session_unknown"),
                                      ("conv_cycle_a", {}, "session_unknown"),
                                      ("conv_root", {"model": "claude-paid"}, "model_not_qualified")):
                with self.subTest(session=session, kw=kw), self.assertRaises(authz.Refused) as ctx:
                    gate.decide(session, **kw)
                self.assertEqual(ctx.exception.code, code)

    def test_audit_logs_and_allows_while_enforce_refuses_and_errors_fail_closed(self):
        class Broken:
            def get_conversation(self, _):
                raise RuntimeError("database down")

        for mode, blocked in (("audit", False), ("enforce", True)):
            gate = server_gate.Gate(mode, Broken(), None, None, env={})
            with self.assertLogs("rootedops.enforcement", "WARNING"):
                refusal = gate.refusal("conv_a", "dispatch")
            self.assertEqual(refusal is not None, blocked)
        self.assertEqual(refusal.code, "gate_error")


if __name__ == "__main__":
    unittest.main()
