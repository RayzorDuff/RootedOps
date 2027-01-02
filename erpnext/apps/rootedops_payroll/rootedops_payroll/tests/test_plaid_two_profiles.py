"""Two Plaid credential contexts at once, from profile to HTTP request (RootedOps #7). Nothing here contacts Plaid."""
from contextlib import ExitStack
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import requests

from rootedops_payroll.services import plaid_client, plaid_item, plaid_link, plaid_profile, plaid_sync

CONFIG = {"PLAID_A_ID": "client-alpha", "PLAID_A_SECRET": "hidden-alpha", "PLAID_B_ID": "client-beta", "PLAID_B_SECRET": "hidden-beta"}
ITEMS = {"Alpha Bank": ("alpha", "access-alpha", "account-alpha"), "Beta Bank": ("beta", "access-beta", "account-beta")}


def profile(name, letter, **changes):
    return SimpleNamespace(**{**dict(name=name, profile_name=name, display_name=name.title(), enabled=1, is_default=0,
                                     environment="sandbox", client_id_secret_ref=f"PLAID_{letter}_ID",
                                     secret_secret_ref=f"PLAID_{letter}_SECRET"), **changes})


class TwoProfiles(TestCase):
    def setUp(self):
        self.profiles = {"alpha": profile("alpha", "A", is_default=1), "beta": profile("beta", "B", environment="production")}
        self.config = dict(CONFIG)
        self.calls = []
        self.broken = set()
        fake = MagicMock()
        fake.get_doc.side_effect = lambda doctype, name: self.profiles[name]
        fake.db.exists.side_effect = lambda doctype, name: name if isinstance(name, str) and name in self.profiles else None
        fake.throw.side_effect = lambda message, *a: (_ for _ in ()).throw(plaid_profile.PlaidProfileError(message))
        stack = ExitStack()
        self.addCleanup(stack.close)
        for target, name, value in (
            (plaid_profile, "frappe", fake), (plaid_item, "frappe", fake),
            (plaid_profile, "_config_value", lambda reference: self.config.get(reference)),
            (plaid_client, "get_plaid_profile_for_bank", lambda bank: ITEMS[bank][0]),
            (plaid_sync, "get_plaid_profile_for_bank", lambda bank: ITEMS[bank][0]),
            (plaid_sync, "_require_item_model", lambda: None),
            (plaid_sync, "_read_bank_access_token", lambda bank: ITEMS[bank][1]),
            (plaid_sync, "_read_sync_checkpoint", lambda bank: (None, None)),
            (plaid_sync, "_all_enabled_mapped_bank_accounts", lambda: [
                dict(name=f"{bank} Checking", bank=bank, integration_id=item[2], disabled=0) for bank, item in ITEMS.items()]),
            (plaid_client.requests, "post", self.post),
        ):
            stack.enter_context(patch.object(target, name, value))

    def post(self, url, json, timeout):
        """The provider: a token is valid only with the client that issued it, in its own environment."""
        self.calls.append((url, json))
        owner = {"client-alpha": "alpha", "client-beta": "beta"}[json["client_id"]]
        token = json.get("access_token") or json.get("public_token")
        reply = MagicMock(status_code=200)
        if owner in self.broken or (token and not token.endswith(owner)) or json["secret"] != f"hidden-{owner}":
            reply.status_code = 400
            reply.json.return_value = dict(error_type="INVALID_INPUT", error_code="INVALID_ACCESS_TOKEN", request_id="r")
            return reply
        reply.json.return_value = dict(
            item={"item_id": f"item-{owner}"}, item_id=f"item-{owner}", accounts=[{"account_id": f"account-{owner}"}],
            link_token=f"link-{owner}", access_token=f"access-{owner}", request_id="r")
        return reply

    def plan(self):
        plan = plaid_sync.build_protected_sync_plan()
        text = json.dumps(plan)
        for private in (*CONFIG.values(), "access-alpha", "access-beta"):
            self.assertNotIn(private, text)
        return {c["bank"]: c["profile"] for c in plan["candidates"]}, {s["bank"]: s["reason"] for s in plan["skipped"]}

    def test_each_item_uses_only_its_own_client_and_environment(self):
        self.assertEqual(self.plan(), ({"Alpha Bank": "alpha", "Beta Bank": "beta"}, {}))
        used = {(url.split("/")[2], body["client_id"], body["access_token"]) for url, body in self.calls}
        self.assertEqual(used, {("sandbox.plaid.com", "client-alpha", "access-alpha"),
                                ("production.plaid.com", "client-beta", "access-beta")})

    def test_one_failing_profile_leaves_the_other_synchronizing(self):
        def unset(name):
            return lambda: self.config.pop(name)

        for case, break_beta in (("provider", lambda: self.broken.add("beta")),
                                 ("disabled", lambda: setattr(self.profiles["beta"], "enabled", 0)),
                                 ("no client id", unset("PLAID_B_ID")), ("no secret", unset("PLAID_B_SECRET"))):
            with self.subTest(case=case):
                self.broken.clear()
                self.config = dict(CONFIG)
                self.profiles["beta"].enabled = 1
                break_beta()
                planned, skipped = self.plan()
                self.assertEqual(planned, {"Alpha Bank": "alpha"})
                self.assertEqual(list(skipped), ["Beta Bank"])

    def test_changing_the_default_changes_no_item(self):
        before = self.plan()
        self.profiles["alpha"].is_default, self.profiles["beta"].is_default = 0, 1
        self.assertEqual(self.plan(), before)

    def test_an_error_names_the_profile_and_no_credential(self):
        self.broken.add("beta")
        with self.assertRaises(plaid_client.PlaidClientError) as caught:
            plaid_client.get_plaid_client("beta").post("/item/get", {"access_token": "access-beta"})
        self.assertIn("beta", str(caught.exception))
        with patch.object(plaid_client.requests, "post", side_effect=requests.ConnectionError("unreachable")):
            with self.assertRaises(plaid_client.PlaidClientError) as offline:
                plaid_client.get_plaid_client("beta").post("/item/get", {"access_token": "access-beta"})
        text = str(caught.exception) + str(offline.exception) + repr(plaid_client.get_plaid_client("beta"))
        for private in ("client-beta", "hidden-beta", "access-beta"):
            self.assertNotIn(private, text)

    def test_link_and_exchange_stay_in_the_selected_profile(self):
        self.assertEqual(plaid_link.create_link_token("beta")["link_token"], "link-beta")
        self.assertEqual(plaid_link.exchange_public_token("beta", "public-beta")["item_id"], "item-beta")
        with self.assertRaises(plaid_link.PlaidLinkError):
            plaid_link.exchange_public_token("alpha", "public-beta")
        self.assertEqual([body["client_id"] for _, body in self.calls], ["client-beta", "client-beta", "client-alpha"])

    def test_a_token_sent_with_the_other_profile_is_refused_by_the_provider(self):
        """Why an Item is relinked, never reassigned: the field alone does not move the token."""
        with patch.dict(ITEMS, {"Beta Bank": ("alpha", "access-beta", "account-beta")}):
            planned, skipped = self.plan()
        self.assertEqual(planned, {"Alpha Bank": "alpha"})
        self.assertIn("Beta Bank", skipped)
