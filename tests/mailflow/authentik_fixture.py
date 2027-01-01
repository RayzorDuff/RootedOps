"""Private Authentik fixture for the disposable MailFlow OIDC evaluation."""
import json
import os
import secrets
import ssl
import sys
from pathlib import Path
from urllib.request import Request, urlopen


def main(mode, fixture, evaluation):
    context = ssl.create_default_context(cafile=str(evaluation / "certificate.pem"))
    context.check_hostname = False  # Pinned disposable Authentik default certificate.
    token = (evaluation / "token").read_text()
    record = fixture / "authentik-resources.json"

    def api(path, method="GET", payload=None):
        req = Request("https://127.0.0.1:9443/api/v3/" + path, method=method,
                      data=json.dumps(payload).encode() if payload is not None else None,
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with urlopen(req, context=context, timeout=10) as response:
            return None if response.status == 204 else json.load(response)

    if mode == "cleanup":
        if record.exists():
            for resource in reversed(json.loads(record.read_text())):
                api(resource, "DELETE")
        return

    resources = []
    suffix = secrets.token_hex(4)

    def create(path, data, key="pk"):
        result = api(path, "POST", data)
        resources.append(path + str(result[key]) + "/")
        record.write_text(json.dumps(resources))
        return result[key]

    users = {}
    for label in ("existing", "new", "denied", "pending", "machine"):
        username = f"mf-fixture-{suffix}-{label}"
        domain = "outside.invalid" if label == "denied" else "mailflow-fixture.invalid"
        email = f"{username}@{domain}"
        password = secrets.token_urlsafe(24)
        user = create("core/users/", {"username": username, "name": username, "email": email,
                                       "type": "internal", "is_active": True})
        api(f"core/users/{user}/set_password/", "POST", {"password": password})
        users[label] = {"username": username, "email": email, "password": password, "subject": str(user)}
    approved = [user["username"] for user in users.values()]
    scope = create("propertymappings/provider/scope/", {
        "name": f"MailFlow isolated email assertion {suffix}", "scope_name": "email",
        "expression": f'return {{"email": request.user.email, "email_verified": request.user.username in {approved!r}}}',
    })
    flows = {entry["slug"]: entry["pk"] for entry in api("flows/instances/?page_size=100")["results"]}
    signing_key = api("crypto/certificatekeypairs/")["results"][0]["pk"]
    app_slug = f"mailflow-test-{suffix}"
    client = f"mailflow-test-{suffix}"
    secret = secrets.token_urlsafe(32)
    provider = create("providers/oauth2/", {
        "name": client, "client_id": client, "client_secret": secret, "client_type": "confidential",
        "authentication_flow": flows["default-authentication-flow"],
        "authorization_flow": flows["default-provider-authorization-explicit-consent"],
        "invalidation_flow": flows["default-provider-invalidation-flow"],
        "grant_types": ["authorization_code"], "property_mappings": [scope],
        "signing_key": signing_key, "issuer_mode": "per_provider", "sub_mode": "user_id",
        "redirect_uris": [{"matching_mode": "strict",
                           "url": "https://mailflow.orgworks.test:18445/auth/oidc/authentik/callback"}],
    })
    create("core/applications/", {"name": client, "slug": app_slug, "provider": provider}, key="slug")
    (fixture / "oidc.json").write_text(json.dumps({
        "issuer": f"https://auth-mailflow.orgworks.test:19443/application/o/{app_slug}/",
        "client": client, "secret": secret, "users": users,
    }))


if __name__ == "__main__":
    os.umask(0o077)
    main(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
