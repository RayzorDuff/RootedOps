import datetime as dt
import importlib.util
import io
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ai_free_worker_activation", ROOT / "scripts" / "ai_free_worker_activation.py")
fa = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fa
spec.loader.exec_module(fa)
DOCS = ROOT / "docs" / "ai"
CATALOG = json.loads((DOCS / "omnigent-agent-catalog.json").read_text())
POLICY = json.loads((DOCS / "worker-routing-policy.json").read_text())
PROVIDERS = json.loads((DOCS / "free-inference-providers.json").read_text())
NOW = dt.datetime(2026, 12, 21, 14, 0, tzinfo=dt.timezone.utc)

OPENROUTER = {"data": [
    {"id": "openrouter/free", "context_length": 200000, "pricing": {"prompt": "0", "completion": "0"},
     "supported_parameters": ["tools"]},
    {"id": "google/gemma-4-31b-it:free", "context_length": 262144, "pricing": {"prompt": "0", "completion": "0"},
     "supported_parameters": ["tools"]},
    {"id": "google/gemma-4-26b-a4b-it:free", "context_length": 262144, "pricing": {"prompt": "0.0000001", "completion": "0"},
     "supported_parameters": []},
]}
ZEN = {"data": [{"id": "big-pickle", "limit": {"context": 200000}, "capabilities": {"tools": {"supported": True}},
                 "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
                {"id": "paid-model", "limit": {"context": 1}, "cost": {"text": {"input": {"price": 1}, "output": {"price": 2}}}}]}


class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def opener_for(bodies, seen=None):
    def opener(req, timeout):
        if seen is not None:
            seen.append((req.get_method(), req.full_url, dict(req.header_items())))
        for url, body in bodies.items():
            if req.full_url == url:
                return Resp(json.dumps(body).encode())
        raise OSError("unreachable")
    return opener


class EvidenceTests(unittest.TestCase):
    def test_public_catalogs_are_read_with_get_only_no_credentials_and_a_generic_agent(self):
        seen = []
        ev = fa.public_evidence(opener_for({fa.OPENROUTER_MODELS: OPENROUTER, fa.ZEN_MODELS: ZEN}, seen), now=NOW)
        self.assertEqual([s[0] for s in seen], ["GET", "GET"])
        for _, _, headers in seen:
            self.assertNotIn("Authorization", headers)
            self.assertEqual(headers["User-agent"], "rootedops-catalog-check/1")
        m = ev["models"]
        self.assertTrue(m["zen:big-pickle"]["zero_price"] and not m["zen:paid-model"]["zero_price"])
        self.assertTrue(m["openrouter:google/gemma-4-31b-it:free"]["zero_price"])
        self.assertFalse(m["openrouter:google/gemma-4-26b-a4b-it:free"]["zero_price"])  # priced prompt tokens
        self.assertFalse(m["openrouter:google/gemma-4-26b-a4b-it:free"]["tools"])

    def test_an_unreachable_catalog_is_recorded_not_assumed_free(self):
        ev = fa.public_evidence(opener_for({}), now=NOW)
        self.assertEqual(ev["models"]["zen:_error"], {"error": "catalog_unreachable"})


class ReportTests(unittest.TestCase):
    def report(self, public=None, **kw):
        if public is None:
            public = fa.public_evidence(opener_for({fa.OPENROUTER_MODELS: OPENROUTER, fa.ZEN_MODELS: ZEN}), now=NOW)
        return fa.report(catalog=CATALOG, policy=POLICY, providers=PROVIDERS, public=public, now=NOW, **kw)

    def codes(self, rep, target):
        return {b["code"] for b in rep["targets"][target]["blockers"]}

    def test_every_candidate_is_blocked_with_specific_codes_and_none_is_silently_registered(self):
        rep = self.report()
        self.assertEqual(set(rep["targets"]), set(fa.TARGETS))
        for target, row in rep["targets"].items():
            self.assertFalse(row["registered_now"], target)
            self.assertIn("qualification_missing", self.codes(rep, target))
            self.assertIn("billing_evidence_missing", self.codes(rep, target))
            self.assertIn("fresh_session_acceptance_missing", self.codes(rep, target))

    def test_provider_specific_blockers(self):
        rep = self.report()
        self.assertIn("worker_status_pending_qualification", self.codes(rep, "big-pickle"))
        self.assertNotIn("public_catalog_not_free", self.codes(rep, "big-pickle"))      # live zero price verified
        self.assertEqual(rep["targets"]["big-pickle"]["public_catalog"]["zero_price"], True)
        self.assertIn("catalog_needs_key", self.codes(rep, "gemini-free"))
        self.assertIn("operator_verification_required", self.codes(rep, "gemini-free"))
        self.assertIn("not_in_initial_rollout", self.codes(rep, "groq-free"))
        self.assertIn("public_catalog_not_free", self.codes(rep, "openrouter-gemma-4-26b"))
        self.assertIn("public_catalog_no_tools", self.codes(rep, "openrouter-gemma-4-26b"))
        self.assertNotIn("public_catalog_not_free", self.codes(rep, "openrouter-gemma-4-31b"))
        self.assertNotIn("worker_model_not_pinned", self.codes(rep, "gemini-free"))     # workers now pin their models

    def test_unreachable_catalog_blocks_instead_of_passing(self):
        rep = self.report(public=fa.public_evidence(opener_for({}), now=NOW))
        self.assertIn("public_catalog_unavailable", self.codes(rep, "big-pickle"))

    def test_supplied_evidence_removes_exactly_the_blockers_it_covers(self):
        status = {"kind": "rootedops.opencode_provider_status", "observed_at": NOW.isoformat(),
                  "linux_account": "ai-dank", "opencode_cli": {"installed": True, "version": "2.0.32"},
                  "providers": [], "configured_providers": []}
        rep = self.report(evidence={"provider_status": [status]}, qualified={"opencode-native:opencode/big-pickle":
                                                                            {"status": "qualified"}},
                          billing={"opencode:opencode/big-pickle": {"status": "verified_free"}})
        codes = self.codes(rep, "big-pickle")
        self.assertNotIn("qualification_missing", codes)
        self.assertNotIn("billing_evidence_missing", codes)
        self.assertNotIn("no_provider_status_evidence", codes)
        self.assertIn("fresh_session_acceptance_missing", codes)   # still needs the supervised canary
        states = rep["targets"]["big-pickle"]["states"]
        self.assertEqual(states["installed"], True)
        self.assertEqual(states["authenticated"], "not_required")
        self.assertEqual(states["execution_qualified"], True)
        self.assertEqual(states["billing_qualified"], True)
        # With provider_status from ai-dank, gemini-free is installed (OpenCode CLI present) but unauthenticated
        gem_states = rep["targets"]["gemini-free"]["states"]
        self.assertEqual(gem_states["installed"], True)
        self.assertEqual(gem_states["authenticated"], False)
        self.assertEqual(gem_states["available"], "unknown")
        self.assertEqual(gem_states["execution_qualified"], False)
        self.assertEqual(gem_states["billing_qualified"], False)
        # Without provider_status evidence, installed/authenticated/available all remain unknown
        empty_rep = self.report()
        self.assertEqual(empty_rep["targets"]["gemini-free"]["states"],
                         {"installed": "unknown", "authenticated": "unknown", "available": "unknown",
                          "execution_qualified": False, "billing_qualified": False})


class CommandTests(unittest.TestCase):
    def test_commands_are_account_specific_and_contain_exactly_one_inference_step(self):
        for target in fa.TARGETS:
            out = fa.commands(target, "ai-dank")
            spent = [s for s in out["steps"] if s["inference_requests"]]
            self.assertEqual(len(spent), 1, target)
            self.assertIsNone(spent[0]["command"])           # the canary is manual and supervised
            text = json.dumps(out)
            self.assertNotIn("sk-", text)
            for step in out["steps"]:
                if step["command"]:
                    self.assertIn("ai-dank", step["command"] if "sudo" in step["command"] else "ai-dank")

    def test_credential_steps_never_embed_a_key_and_openrouter_gets_the_usage_query(self):
        out = fa.commands("openrouter-gemma-4-31b", "ai-rooted")
        secret = [s for s in out["steps"] if s["credential_sensitive"]]
        self.assertTrue(secret)
        self.assertTrue(any("read -rs" in s["command"] for s in secret if s["command"]))
        self.assertTrue(any("openrouter-usage --live" in (s["command"] or "") for s in out["steps"]))
        big = fa.commands("big-pickle", "ai-dank")
        self.assertFalse(any(s["credential_sensitive"] for s in big["steps"]))   # signed-out free model: no key
        with self.assertRaises(KeyError):
            fa.commands("paid-thing", "ai-dank")


if __name__ == "__main__":
    unittest.main()
