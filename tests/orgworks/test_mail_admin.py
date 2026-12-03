import io
import json
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from mail_admin import ProviderReviewRequired, PurelyMail, WorkspaceDirectory, WorkspaceGroup


class MailAdministrationTests(unittest.TestCase):
    def test_mailbox_lookup_and_scope(self):
        adapter = PurelyMail("synthetic")
        with patch.object(adapter.api, "request", return_value={
                "result": {"users": ["sample@dankmushrooms.net"]}}) as call:
            self.assertEqual(adapter.lookup("sample@dankmushrooms.net"), "present_unverified_owner")
            with self.assertRaises(ProviderReviewRequired):
                adapter.lookup("sample@rootedpsyche.org")
        call.assert_called_once_with("POST", "/api/v0/listUser", {})

    def test_purelymail_revocation_requires_confirmation(self):
        adapter = PurelyMail("synthetic")
        with patch.object(adapter.api, "request", side_effect=ProviderReviewRequired("uncertain")) as call:
            with self.assertRaises(ProviderReviewRequired):
                adapter.revoke_app_password("sample@dankmushrooms.net", "fixture-password")
        call.assert_called_once()
        self.assertFalse(hasattr(adapter, "create_app_password"))

    def test_provider_http_boundary_uses_documented_header_and_hides_errors(self):
        adapter = PurelyMail("test-provider-token")
        body = io.BytesIO(b'{"result":{"users":["sample@dankmushrooms.net"]}}')
        body.status = 200
        with patch.object(adapter.api.opener, "open", return_value=body) as call:
            self.assertEqual(adapter.lookup("sample@dankmushrooms.net"), "present_unverified_owner")
        outgoing = call.call_args.args[0]
        self.assertEqual(outgoing.full_url, "https://purelymail.com/api/v0/listUser")
        self.assertEqual(outgoing.get_header("Purelymail-api-token"), "test-provider-token")
        self.assertEqual(json.loads(outgoing.data), {})
        failure = HTTPError("https://purelymail.com", 503, "fixture-secret", {}, io.BytesIO(b"fixture-secret"))
        with patch.object(adapter.api.opener, "open", side_effect=failure):
            with self.assertRaisesRegex(ProviderReviewRequired, "^provider_review_required$"):
                adapter.revoke_app_password("sample@dankmushrooms.net", "fixture-secret")

    def test_workspace_read_checks_tenant_and_stable_user(self):
        adapter = WorkspaceDirectory("synthetic", "expected-customer")
        record = {"id": "user-id", "customerId": "expected-customer",
                  "primaryEmail": "member@rootedpsyche.org", "suspended": False}
        with patch.object(adapter.api, "request", return_value=record) as call:
            self.assertEqual(adapter.lookup("user-id", "member@rootedpsyche.org"), "active")
        call.assert_called_once_with("GET", "/admin/directory/v1/users/user-id", allow_missing=True)
        with patch.object(adapter.api, "request", return_value=record | {"customerId": "other"}):
            with self.assertRaises(ProviderReviewRequired):
                adapter.lookup("user-id", "member@rootedpsyche.org")

    def test_workspace_removes_only_the_bound_member(self):
        adapter = WorkspaceGroup("synthetic", "group-id", "staff@rootedpsyche.org")
        group = {"id": "group-id", "email": "staff@rootedpsyche.org"}
        member = {"id": "user-id", "role": "MEMBER"}
        with patch.object(adapter.api, "request", side_effect=[group, member, None, None]) as call:
            self.assertEqual(adapter.remove_member("user-id"), "removed")
        self.assertEqual(call.call_args_list[2].args,
                         ("DELETE", "/admin/directory/v1/groups/group-id/members/user-id"))
        with patch.object(adapter.api, "request", side_effect=[group, member | {"role": "OWNER"}]) as call:
            with self.assertRaises(ProviderReviewRequired):
                adapter.remove_member("user-id")
        self.assertFalse(any(item.args[0] == "DELETE" for item in call.call_args_list))


if __name__ == "__main__":
    unittest.main()
