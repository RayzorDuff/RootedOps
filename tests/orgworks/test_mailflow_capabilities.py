import io
import json
import unittest
from unittest.mock import Mock

from mailflow_capabilities import MailFlowUnavailable, discover


class MailFlowDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.origin = "https://mailflow.test.invalid"
        self.sha = "a" * 40

    def discover(self, responses, expected=None):
        client = Mock()
        client.open.side_effect = [io.BytesIO(json.dumps(item).encode()) for item in responses]
        result = discover(self.origin, expected or self.sha, "authentik", opener=client)
        self.assertEqual([call.args[0].full_url.removeprefix(self.origin) for call in client.open.call_args_list],
                         ["/api/health", "/api/version", "/api/auth/oidc/providers"])
        self.assertTrue(all(call.args[0].get_header("Authorization") is None for call in client.open.call_args_list))
        return result

    def test_reports_supported_identity_and_holds_managed_mailbox(self):
        result = self.discover([{"status": "ok"}, {"version": "4.5.2", "sha": self.sha},
                                {"providers": [{"slug": "authentik", "id": "hidden"}]}])
        self.assertEqual(result["identity"], "individual_oidc_login_available")
        self.assertEqual(result["managed_entitlement"], "unsupported_by_reviewed_interface")
        self.assertNotIn("hidden", str(result))

    def test_reviewed_compatibility_build_allows_only_interactive_management(self):
        revision = "34b1bf92db532cd56eb2a220f3f8bcd7eedbc360"
        result = self.discover([{"status": "ok"}, {"version": "4.5.2", "sha": revision},
                                {"providers": [{"slug": "authentik"}]}], expected=revision)
        self.assertEqual(result["interactive_managed_mailbox"], "reviewed_browser_admin")
        self.assertEqual(result["external_machine_api"], "unavailable")

    def test_final_revision_reports_machine_support_without_claiming_policy_enabled(self):
        for version, revision in (
            ("4.5.2", "8afaffc37a99958085f1278a541eab5a25f76975"),
            ("4.5.3", "35ba0433968ee42cefa4c4bed6601169a428908c"),
            ("4.5.3-rootedops.1", "5556e8246899263cec5be0e02c79a97ec7fbe701"),
            ("4.5.3-rootedops.2", "627631f0ad471b57e5f1af0a0cbec82e2f8e3cd9"),
        ):
            with self.subTest(version=version, revision=revision):
                result = self.discover([{"status": "ok"}, {"version": version, "sha": revision},
                                        {"providers": [{"slug": "authentik"}]}], expected=revision)
                self.assertEqual(result["managed_entitlement"], "reviewed_machine_api_requires_scoped_grant")
                self.assertEqual(result["external_machine_api"], "reviewed_v1_requires_scoped_credential")

    def test_refuses_unmatched_deployment_and_provider(self):
        with self.assertRaisesRegex(MailFlowUnavailable, "revision_mismatch"):
            self.discover([{"status": "ok"}, {"version": "4.5.2", "sha": "b" * 40}])
        with self.assertRaisesRegex(MailFlowUnavailable, "provider_unavailable"):
            self.discover([{"status": "ok"}, {"version": "4.5.2", "sha": self.sha}, {"providers": []}])
