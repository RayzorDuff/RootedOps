"""Narrow Authentik adapter for approved, already linked principals."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID


class ReconciliationRequired(RuntimeError):
    """Provider outcome must be read again before another mutation."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


class AuthentikMembership:
    def __init__(self, origin, token, bindings):
        url = urlsplit(origin)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment:
            raise ValueError("Expected a configured HTTPS origin")
        self.origin = origin.rstrip("/")
        self.token = token
        self.groups = {binding: str(UUID(group_id)) for binding, group_id in bindings.items()}
        if len(set(self.groups.values())) != len(self.groups):
            raise ValueError("OrgWorks group mappings must be distinct")
        self.opener = build_opener(NoRedirect())

    def _call(self, path, payload=None):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        request = Request(self.origin + path, data=body, headers=headers)
        try:
            with self.opener.open(request, timeout=5) as response:
                if response.status == 204:
                    return None
                return json.load(response)
        except (HTTPError, URLError, TimeoutError, ValueError):
            # The response and error body may contain provider data. Callers
            # receive a fixed error and must reconcile on the next attempt.
            raise ReconciliationRequired("Authentik group state needs reconciliation") from None

    def reconcile(self, organization, grant, linked_user_pk, active):
        """Reconcile one configured organization membership or role group.

        The caller supplies the provider PK resolved from the explicitly
        linked person record. Never derive it from a mailbox address.
        """
        if type(linked_user_pk) is not int or linked_user_pk < 1 or type(active) is not bool:
            raise ValueError("Expected an approved Authentik user PK and state")
        group_id = self.groups[(organization, grant)]
        path = f"/api/v3/core/groups/{group_id}/"

        def present():
            group = self._call(path)
            if not isinstance(group, dict) or group.get("pk") != group_id or not isinstance(group.get("users"), list):
                raise ReconciliationRequired("Configured Authentik group unavailable")
            if group.get("is_superuser") is not False:
                raise ReconciliationRequired("Configured Authentik group is privileged")
            return linked_user_pk in group["users"]

        if present() != active:
            action = "add_user" if active else "remove_user"
            self._call(f"{path}{action}/", {"pk": linked_user_pk})
            if present() != active:
                raise ReconciliationRequired("Authentik membership change unconfirmed")
        return {"group_id": group_id, "active": active}
