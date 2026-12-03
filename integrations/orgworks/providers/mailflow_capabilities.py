"""Inspect the supported, public surface of a pinned MailFlow deployment."""

import argparse
import json
import re
import ssl
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class MailFlowUnavailable(RuntimeError):
    """A sanitized deployment or contract mismatch."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def discover(origin, expected_revision, oidc_slug, *, ca_file=None, opener=None):
    uri = urlsplit(origin)
    if (uri.scheme != "https" or not uri.hostname or uri.username or uri.password
            or uri.path or uri.query or uri.fragment):
        raise MailFlowUnavailable("expected_exact_https_origin")
    if not re.fullmatch(r"[0-9a-f]{40}", expected_revision) or not re.fullmatch(r"[a-z0-9-]+", oidc_slug):
        raise MailFlowUnavailable("invalid_release_binding")
    if opener is None:
        opener = build_opener(ProxyHandler({}), NoRedirect(),
                              HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)))

    def get(path):
        try:
            request = Request(origin + path, headers={"Accept": "application/json", "Cache-Control": "no-store"})
            with opener.open(request, timeout=5) as response:
                payload = response.read(32769)
            if len(payload) > 32768:
                raise ValueError
            answer = json.loads(payload)
            if not isinstance(answer, dict):
                raise ValueError
            return answer
        except (OSError, ValueError):
            raise MailFlowUnavailable("public_mailflow_probe_failed") from None

    if get("/api/health").get("status") != "ok":
        raise MailFlowUnavailable("mailflow_unhealthy")
    release = get("/api/version")
    # The application exposes a build identifier; the pinned container pair
    # remains an independently verified RootedOps deployment prerequisite.
    if release.get("sha") != expected_revision:
        raise MailFlowUnavailable("mailflow_revision_mismatch")
    version = release.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise MailFlowUnavailable("invalid_mailflow_version")
    providers = get("/api/auth/oidc/providers").get("providers")
    if not isinstance(providers, list) or sum(
        isinstance(provider, dict) and provider.get("slug") == oidc_slug for provider in providers
    ) != 1:
        raise MailFlowUnavailable("approved_oidc_provider_unavailable")
    return {"version": version, "revision": expected_revision,
            "identity": "individual_oidc_login_available",
            "google_mailbox": "user_authorization_required",
            "managed_entitlement": "unsupported_by_reviewed_interface"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    parser.add_argument("revision")
    parser.add_argument("oidc_slug")
    parser.add_argument("--ca-file")
    args = parser.parse_args()
    try:
        print(json.dumps(discover(args.origin, args.revision, args.oidc_slug, ca_file=args.ca_file), sort_keys=True))
    except (MailFlowUnavailable, OSError, ValueError):
        print(json.dumps({"status": "review_required"}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
