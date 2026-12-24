"""Bounded local-model authorization: issuance, host checks, runner confinement and refusal of any other route."""
import json
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_ollama import FakeOllama  # noqa: E402
import test_rootedops_authz as base  # noqa: E402
from test_rootedops_authz import authz, issuer, host_gate, ME  # noqa: E402
import rootedops_runner_gate as runner_gate  # noqa: E402

NAME, DIGEST = "synthetic:7b", "a" * 64
MODEL = f"ollama-dell/{NAME}"


class LocalInference(base.Base):
    def setUp(self):
        super().setUp()
        self.ollama = FakeOllama({NAME: DIGEST})
        self.addCleanup(self.ollama.close)
        fake = self.tmp / "opencode"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)

    def campaign(self, **cell):
        doc = {"kind": issuer.CAMPAIGN_KIND, "campaign_id": "c1", "endpoint": self.ollama.url,
               "sessions_root": str(self.sessions),
               "cells": [dict({"cell_id": "cell-1", "state": "pending", "model": NAME, "digest": DIGEST,
                               "context": 16384, "workspace": str(self.repo), "repository": "Alpha",
                               "origin": self.origin, "base_revision": self.base, "branch": "feature/x"}, **cell)]}
        path = self.tmp / "campaign.json"
        path.write_text(json.dumps(doc))
        return str(path)

    def issue_campaign(self, path=None, confirm=None):
        argv = ["--registry", str(self.registry), "issue-campaign", "--campaign", path or self.campaign(),
                "--account", ME, "--host-id", "h1", "--host-name", "worker", "--attested-by", "op",
                "--daemon-pid", str(self.daemon.pid)]
        return issuer.issue_campaign(issuer.build_parser().parse_args(argv + (["--confirm", confirm] if confirm else [])))

    def grant(self):
        path = self.campaign()
        token = self.issue_campaign(path)["confirm"]
        self.assertEqual(list(self.registry.glob("*.json")), [], "nothing is issued without confirmation")
        self.assertEqual(self.issue_campaign(path, token)["issued"], 1)
        return authz.load_registry(self.registry, authz.trusted_uids())[0]

    def spawn_env(self, record_env=None):
        return dict({"PATH": f"{self.tmp}:/usr/bin", "HOME": str(self.tmp / "home")}, **(record_env or {}))

    def verify(self, env=None, *, allow_qualification=True):
        return host_gate.verify_spawn(env or self.spawn_env(), workspace=str(self.repo), host_id="h1",
                                      harness="opencode-native", inference_config=None, session_env=None,
                                      registry=self.registry, uids=authz.trusted_uids(), home=str(self.tmp / "home"),
                                      allow_qualification=allow_qualification)

    def code(self, call):
        with self.assertRaises((authz.Refused, issuer.IssueError)) as ctx:
            call()
        return ctx.exception.code

    def test_an_unqualified_local_model_runs_only_as_its_own_bounded_qualification(self):
        record = self.grant()
        self.assertEqual((record["purpose"], record["routes"][0]["qualified"]), ("qualification", False))
        self.assertEqual(record["local_provider"]["digest"], DIGEST)
        # Ordinary servers and host gates (allow_qualification=False) refuse qualification grants.
        self.refused("model_not_qualified", harness="opencode-native", model=MODEL)
        self.assertEqual(self.code(lambda: self.verify(allow_qualification=False)), "model_not_qualified")
        # Isolated qualification stack explicitly sets allow_qualification=True.
        authz.check_route(record, harness="opencode-native", model=MODEL, allow_qualification=True)
        authz.claim(self.tmp / "state", record, "conv_a")
        self.assertEqual(
            self.code(lambda: authz.check_route(record, harness="opencode-native",
                                                model="openrouter/openrouter/free", allow_qualification=True)),
            "model_not_qualified",
        )
        self.assertEqual(
            self.code(lambda: authz.check_route(record, harness="opencode-native",
                                                model="opencode/big-pickle", allow_qualification=True)),
            "model_not_qualified",
        )
        self.assertEqual(self.code(lambda: authz.claim(self.tmp / "state", record, "conv_other")), "session_mismatch")
        plain = dict(record, purpose=None)
        self.assertEqual(
            self.code(lambda: authz.check_route(plain, harness="opencode-native", model=MODEL,
                                                allow_qualification=True)),
            "model_not_qualified",
        )

    def test_a_qualification_grant_never_authorizes_ordinary_dispatch(self):
        import ai_worker_orchestration as orchestration
        record = self.grant()
        with patch.dict(os.environ, {"ROOTEDOPS_AUTHZ_REGISTRY": str(self.registry),
                                     "ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid())}):
            with self.assertRaises(orchestration.authz.Refused) as refused:
                orchestration._trusted_authorization({}, {}, {"authorization_id": record["authorization_id"]}, None)
        self.assertEqual(refused.exception.code, "model_not_qualified")

    def test_issuance_refuses_cloud_enabled_servers_other_endpoints_and_changed_or_unknown_models(self):
        self.ollama.cloud_disabled = False
        self.assertEqual(self.code(self.issue_campaign), "local_provider_unverified")
        self.ollama.cloud_disabled = True
        self.assertEqual(self.code(lambda: self.issue_campaign(self.campaign(digest="b" * 64))), "model_changed")
        self.assertEqual(self.code(lambda: self.issue_campaign(self.campaign(model="absent:1b"))),
                         "local_provider_unverified")
        public = json.loads(Path(self.campaign()).read_text())
        public["endpoint"] = "http://8.8.8.8:11434"
        (self.tmp / "public.json").write_text(json.dumps(public))
        self.assertEqual(self.code(lambda: self.issue_campaign(str(self.tmp / "public.json"))),
                         "local_provider_unverified")
        self.assertEqual(list(self.registry.glob("*.json")), [])

    def test_host_refuses_project_config_stored_credentials_metered_names_and_a_replaced_model(self):
        self.grant()
        self.verify()
        for name in ("OPENROUTER_API_KEY", "OPENCODE_API_KEY", "OPENCODE_CONFIG_CONTENT"):
            self.assertEqual(self.code(lambda: self.verify(self.spawn_env({name: "x"}))),
                             "unexpected_metered_credential")
        (self.repo / "opencode.json").write_text("{}")
        self.assertEqual(self.code(self.verify), "unexpected_metered_credential")
        (self.repo / "opencode.json").unlink()
        store = self.tmp / "home" / ".local" / "share" / "opencode"
        store.mkdir(parents=True)
        (store / "auth.json").write_text("{}")
        self.assertEqual(self.code(self.verify), "unexpected_metered_credential")
        (store / "auth.json").unlink()
        self.ollama.models[NAME] = "c" * 64
        self.assertEqual(self.code(self.verify), "local_provider_unverified")
        self.ollama.close()
        self.assertEqual(self.code(self.verify), "local_provider_unverified")

    def test_confinement_leaves_one_provider_one_model_and_denies_the_rest(self):
        record = self.grant()
        env = host_gate.lockdown_env(record, "opencode-native", {"ROOTEDOPS_EGRESS_PROXY": "http://127.0.0.1:9"})
        self.assertEqual((env["HTTPS_PROXY"], env["OPENCODE_DISABLE_PROJECT_CONFIG"]), ("http://127.0.0.1:9", "1"))
        lock = runner_gate.lock_from(env)
        written = []
        module = types.SimpleNamespace(write_opencode_provider_config=lambda home, config: written.append(config))
        runner_gate._apply(module)        # patched before any session exists, as in the pre-warmed runner process
        with mock.patch.dict(os.environ, {runner_gate.LOCKDOWN_ENV: env[runner_gate.LOCKDOWN_ENV]}):
            module.write_opencode_provider_config(self.tmp / "bridge" / "xdg", {"model": "opencode/big-pickle"})
        self.assertEqual(written[0]["model"], MODEL)
        bridge = str(self.tmp / "bridge")
        hostile = {"providers": {"openrouter": {"settings": {"apiKey": "k"}},
                                 "ollama-dell": {"settings": {"baseURL": "https://elsewhere.invalid/v1"}}},
                   "model": "opencode/big-pickle", "plugins": ["/home/x/.config/opencode/evil", bridge + "/plugin"],
                   "policies": [{"action": "provider.use", "resource": "*", "effect": "allow"}]}
        hostile["mcp"] = {"servers": {"omnigent": {}}}
        out = runner_gate.lockdown_config(hostile, lock, bridge)
        self.assertNotIn("mcp", out, "no orchestration tools for a model under qualification")
        self.assertEqual(list(out["providers"]), ["ollama-dell"])
        self.assertEqual(out["providers"]["ollama-dell"]["settings"]["baseURL"], self.ollama.url + "/v1")
        self.assertEqual(out["model"], MODEL)
        self.assertEqual(out["plugins"], [bridge + "/plugin"])
        self.assertEqual([(p["resource"], p["effect"]) for p in out["policies"]],
                         [("*", "deny"), ("ollama-dell", "allow")])
        self.assertEqual(out["providers"]["ollama-dell"]["models"][NAME]["limit"]["context"], 16384)


if __name__ == "__main__":
    unittest.main()
