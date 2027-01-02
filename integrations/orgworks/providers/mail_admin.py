"""Narrow supported mail-provider operations for a private operator worker."""

import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class ProviderReviewRequired(RuntimeError):
    """Keep pending for reconciliation without surfacing raw provider data."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AdminAPI:
    def __init__(self, origin, token_header, token):
        self.origin = origin
        self.authorization = {token_header: token}
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, method, path, data=None, *, allow_missing=False):
        headers = self.authorization | {"Accept": "application/json", "Content-Type": "application/json"}
        req = Request(self.origin + path, method=method, headers=headers,
                      data=json.dumps(data).encode() if data is not None else None)
        try:
            with self.opener.open(req, timeout=5) as response:
                if response.status == 204:
                    if method == "DELETE":
                        return None
                    raise ProviderReviewRequired("unexpected_empty_provider_reply")
                body = response.read(262145)
                if len(body) > 262144:
                    raise ValueError
                return json.loads(body)
        except HTTPError as error:
            if allow_missing and error.code == 404:
                return None
            raise ProviderReviewRequired("provider_review_required") from None
        except (URLError, TimeoutError, ValueError):
            raise ProviderReviewRequired("provider_outcome_uncertain") from None


class PurelyMail:
    def __init__(self, token, domain="dankmushrooms.net"):
        self.api = AdminAPI("https://purelymail.com", "Purelymail-Api-Token", token)
        self.domain = domain

    def _mailbox(self, mailbox):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.+-]{0,63}@" + re.escape(self.domain), mailbox):
            raise ProviderReviewRequired("mailbox_outside_approved_domain")

    def lookup(self, mailbox):
        self._mailbox(mailbox)
        reply = self.api.request("POST", "/api/v0/listUser", {})
        result = reply.get("result") if isinstance(reply, dict) else None
        users = result.get("users") if isinstance(result, dict) else None
        if not isinstance(users, list) or not all(isinstance(user, str) for user in users):
            raise ProviderReviewRequired("unverified_mailbox_listing")
        if mailbox in users:
            return "present_unverified_owner"
        return "incomplete_listing" if len(users) >= 1000 else "absent"

    def revoke_app_password(self, mailbox, original_secret):
        self._mailbox(mailbox)
        if not original_secret:
            raise ProviderReviewRequired("original_credential_unavailable")
        reply = self.api.request("POST", "/api/v0/deleteAppPassword", {
            "userName": mailbox, "appPassword": original_secret,
        })
        if not isinstance(reply, dict) or reply.get("result") != {}:
            raise ProviderReviewRequired("unverified_revocation")
        return "revoked"


class WorkspaceGroup:
    def __init__(self, token, group_id, approved_group_email):
        if not group_id or "@" in group_id or not approved_group_email.endswith("@rootedpsyche.org"):
            raise ProviderReviewRequired("invalid_approved_group")
        self.api = AdminAPI("https://admin.googleapis.com", "Authorization", "Bearer " + token)
        self.group_id = group_id
        self.email = approved_group_email

    def remove_member(self, user_id):
        if not user_id or "@" in user_id:
            raise ProviderReviewRequired("immutable_member_required")
        group = "/admin/directory/v1/groups/" + quote(self.group_id, safe="")
        found = self.api.request("GET", group)
        if not isinstance(found, dict) or found.get("id") != self.group_id or found.get("email") != self.email:
            raise ProviderReviewRequired("group_binding_mismatch")
        membership = group + "/members/" + quote(user_id, safe="")
        current = self.api.request("GET", membership, allow_missing=True)
        if current is None:
            return "absent"
        if not isinstance(current, dict) or current.get("id") != user_id or current.get("role") != "MEMBER":
            raise ProviderReviewRequired("member_binding_mismatch")
        self.api.request("DELETE", membership)
        if self.api.request("GET", membership, allow_missing=True) is not None:
            raise ProviderReviewRequired("membership_removal_unconfirmed")
        return "removed"


class WorkspaceDirectory:
    def __init__(self, token, customer_id):
        if not customer_id:
            raise ProviderReviewRequired("workspace_customer_required")
        self.api = AdminAPI("https://admin.googleapis.com", "Authorization", "Bearer " + token)
        self.customer_id = customer_id

    def lookup(self, user_id, expected_primary):
        if not user_id or "@" in user_id or not expected_primary.endswith("@rootedpsyche.org"):
            raise ProviderReviewRequired("invalid_workspace_binding")
        target = "/admin/directory/v1/users/" + quote(user_id, safe="")
        found = self.api.request("GET", target, allow_missing=True)
        if found is None:
            return "missing"
        if (not isinstance(found, dict) or found.get("id") != user_id
                or found.get("customerId") != self.customer_id
                or found.get("primaryEmail") != expected_primary or type(found.get("suspended")) is not bool):
            raise ProviderReviewRequired("workspace_binding_mismatch")
        return "suspended" if found["suspended"] else "active"
