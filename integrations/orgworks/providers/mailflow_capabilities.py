"""Inspect the supported, public surface of a pinned MailFlow deployment."""

import argparse
import json
import re
import ssl
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


# Exact reviewed compatibility builds. Public endpoints establish deployment
# identity but cannot inspect administrator or machine API permissions.
MACHINE_REVISIONS = frozenset({
    "627631f0ad471b57e5f1af0a0cbec82e2f8e3cd9",
    "5556e8246899263cec5be0e02c79a97ec7fbe701",
    "35ba0433968ee42cefa4c4bed6601169a428908c",
    "f306f2341924cb80600a358d92691bf8a26bbd8a",
    "8afaffc37a99958085f1278a541eab5a25f76975",
    "eed0af83bf660966f3a899bcd3cba05acb982fce",
})
INTERACTIVE_REVISIONS = MACHINE_REVISIONS | frozenset({
    "9d07647a9bc1dfefae8edbcda15e97ccc68c6e79",
    "153b6225110f5922cd09c69ea67d325522a5c86d",
    "34b1bf92db532cd56eb2a220f3f8bcd7eedbc360",
    "06a7d4397578e6a8c98ab5ee00195757e22faf27",
})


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
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(-[a-z0-9]+(\.[a-z0-9]+)*)?", version):
        raise MailFlowUnavailable("invalid_mailflow_version")
    providers = get("/api/auth/oidc/providers").get("providers")
    if not isinstance(providers, list) or sum(
        isinstance(provider, dict) and provider.get("slug") == oidc_slug for provider in providers
    ) != 1:
        raise MailFlowUnavailable("approved_oidc_provider_unavailable")
    return {"version": version, "revision": expected_revision,
            "identity": "individual_oidc_login_available",
            "google_mailbox": "user_authorization_required",
            "managed_entitlement": ("reviewed_machine_api_requires_scoped_grant" if expected_revision in MACHINE_REVISIONS
                                    else "unsupported_by_reviewed_interface"),
            "interactive_managed_mailbox": ("reviewed_browser_admin" if expected_revision in INTERACTIVE_REVISIONS
                                            else "unverified"),
            "external_machine_api": ("reviewed_v1_requires_scoped_credential" if expected_revision in MACHINE_REVISIONS
                                     else "unavailable")}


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
