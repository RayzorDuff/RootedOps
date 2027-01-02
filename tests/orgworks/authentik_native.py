import json
import os
import secrets
import ssl
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPSHandler, Request, build_opener

import jwt

from authentik_membership import AuthentikMembership, NoRedirect
from orgworks_gateway import create_app

fixture = Path(sys.argv[1])
token = (fixture / "token").read_text()
origin = "https://127.0.0.1:9443"
context = ssl.create_default_context(cafile=str(fixture / "certificate.pem"))
# Only the certificate from the isolated namespace is trusted here. The
# disposable default Authentik certificate has no loopback IP SAN.
context.check_hostname = False
opener = build_opener(NoRedirect(), HTTPSHandler(context=context))


def api(endpoint, body=None):
    request = Request(f"{origin}/api/v3/{endpoint}",
                      data=None if body is None else json.dumps(body).encode(),
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with opener.open(request, timeout=8) as response:
        if response.status == 204:
            return None
        return json.load(response)


def wait_for_bootstrap():
    for _ in range(45):
        try:
            api("core/users/me/")
            return
        except HTTPError as error:
            if error.code not in (401, 403, 503):
                raise
        time.sleep(2)
    raise RuntimeError("Isolated Authentik bootstrap token never became usable")


def membership():
    user = api("core/users/", {"username":"orgworks-linked-test", "name":"Synthetic Linked User",
                              "type":"internal", "is_active": True})["pk"]
    groups = {name: api("core/groups/", {"name": name})["pk"]
              for name in ("orgworks-test-dank", "orgworks-test-dank-role", "orgworks-test-psyche", "orgworks-test-personal")}
    bindings = {("dank", "member"):groups["orgworks-test-dank"],
                ("dank", "role"):groups["orgworks-test-dank-role"],
                ("psyche", "member"):groups["orgworks-test-psyche"]}
    api(f'core/groups/{groups["orgworks-test-personal"]}/add_user/', {"pk": user})
    adapter = AuthentikMembership(origin, token, bindings)
    adapter.opener = opener
    assert adapter.reconcile("dank", "member", user, True)["active"]
    assert adapter.reconcile("dank", "role", user, True)["active"]
    assert adapter.reconcile("psyche", "member", user, True)["active"]
    assert adapter.reconcile("dank", "role", user, True)["active"]
    assert not adapter.reconcile("dank", "role", user, False)["active"]
    assert not adapter.reconcile("dank", "member", user, False)["active"]
    assert user in api(f'core/groups/{groups["orgworks-test-personal"]}/')["users"]
    assert user in api(f'core/groups/{groups["orgworks-test-psyche"]}/')["users"]
    assert api(f"core/users/{user}/")["is_active"]
    print("Native Authentik group membership, role reconciliation and organization-scoped removal passed")


def prepare_oauth(panel=False):
    username = "orgworks-oidc-operator"
    password = secrets.token_urlsafe(24)
    user = api("core/users/", {"username": username, "name": "Native OIDC Operator",
                              "type": "internal", "is_active": True})["pk"]
    api(f"core/users/{user}/set_password/", {"password": password})
    required_flows = {
        "default-authentication-flow", "default-provider-authorization-explicit-consent",
        "default-provider-invalidation-flow",
    }
    for _ in range(60):
        flows = {entry["slug"]: entry["pk"] for entry in api("flows/instances/?page_size=100")["results"]}
        mappings = api("propertymappings/provider/scope/")["results"]
        openid = next((entry["pk"] for entry in mappings if entry.get("scope_name") == "openid"), None)
        certificates = api("crypto/certificatekeypairs/")["results"]
        if openid and required_flows <= flows.keys() and certificates:
            break
        time.sleep(2)
    else:
        raise RuntimeError("Authentik default blueprints did not finish installing")
    cert = certificates[0]["pk"]
    client_secret = secrets.token_urlsafe(32)
    client_id = "orgworks-oidc-fixture"
    callback = "https://panel.orgworks.test:18443/panel/callback" if panel else "https://127.0.0.1:9443/orgworks-fixture-callback/"
    provider = api("providers/oauth2/", {
        "name": "OrgWorks isolated OAuth",
        "authentication_flow": flows["default-authentication-flow"],
        "authorization_flow": flows["default-provider-authorization-explicit-consent"],
        "invalidation_flow": flows["default-provider-invalidation-flow"],
        "client_type":"confidential", "client_id":client_id, "client_secret":client_secret,
        "grant_types":["authorization_code"], "property_mappings":[openid],
        "signing_key":cert, "issuer_mode":"per_provider", "sub_mode":"user_id" if panel else "hashed_user_id",
        "access_token_validity":"minutes=5", "redirect_uris":[{"matching_mode":"strict","url":callback}],
    })
    api("core/applications/", {"name":"OrgWorks OIDC fixture","slug":"orgworks-oidc","provider":provider["pk"]})
    (fixture/"oidc.json").write_text(json.dumps(dict(username=username,password=password,client_id=client_id,
        client_secret=client_secret,callback=callback,origin=origin)))
    if panel:
        users = {"global": (user, username, password)}
        for role in ("restricted", "employee"):
            name = f"orgworks-{role}"
            passwd = secrets.token_urlsafe(24)
            pk = api("core/users/", {"username": name, "name": name, "type": "internal", "is_active": True})["pk"]
            api(f"core/users/{pk}/set_password/", {"password": passwd})
            users[role] = (pk, name, passwd)
        (fixture / "users.json").write_text(json.dumps({role: values[1:] for role, values in users.items()}))
        statements = []
        for index, (role, (pk, _, _)) in enumerate(users.items(), 1):
            actor = f"10000000-0000-4000-8000-{index:012d}"
            statements.append(f"INSERT INTO orgworks.person VALUES ('{actor}', 'Synthetic {role}');")
            statements.append(f"INSERT INTO orgworks.identity VALUES ('{origin}/application/o/orgworks-oidc/', '{int(pk)}', '{actor}');")
            for org in {"global": ("dank", "psyche"), "restricted": ("dank",), "employee": ()}[role]:
                statements.append(f"INSERT INTO orgworks.administrator VALUES ('{org}', '{actor}');")
        (fixture / "actors.sql").write_text("\n".join(statements))
    print("Native Authentik OAuth client configured")


def exchange_code():
    client = json.loads((fixture / "oidc.json").read_text())
    authorization = json.loads((fixture / "code.json").read_text())
    issuer = origin + "/application/o/orgworks-oidc/"
    exchange = Request(origin + "/application/o/token/", data=urlencode({
        "grant_type":"authorization_code", "code":authorization["code"],
        "code_verifier":authorization["verifier"], "redirect_uri":client["callback"],
        "client_id":client["client_id"], "client_secret":client["client_secret"],
    }).encode(), headers={"Content-Type":"application/x-www-form-urlencoded"})
    with opener.open(exchange, timeout=8) as response:
        tokens = json.load(response)
    jwt_client = jwt.PyJWKClient(issuer + "jwks/", ssl_context=context)

    def validate(token):
        key = jwt_client.get_signing_key_from_jwt(token)
        return jwt.decode(token, key.key, algorithms=["RS256"], audience=client["client_id"], issuer=issuer,
                          options={"require":["exp","iat","sub","aud","iss"],"strict_aud":True})

    identity = validate(tokens["id_token"])
    assert identity["nonce"] == authorization["nonce"]
    access = validate(tokens["access_token"])
    assert identity["sub"] == access["sub"]
    (fixture/"access.json").write_text(json.dumps({"subject":access["sub"],"access":tokens["access_token"]}))
    print("Native Authentik JWT signature, dedicated audience, issuer, subject and nonce verified")


def authorize_gateway():
    client = json.loads((fixture / "oidc.json").read_text())
    access = json.loads((fixture / "access.json").read_text())["access"]
    issuer = origin + "/application/o/orgworks-oidc/"
    password = (fixture / "gateway-password").read_text()
    host = (fixture / "db-address").read_text().strip()
    dsn = f"host={host} dbname=orgworks user=gateway_login password={password}"
    app = create_app(issuer, client["client_id"], issuer + "jwks/", dsn, tls_context=context)
    with app.test_client() as http:
        auth = {"Authorization":"Bearer "+access}
        url = "/v1/organizations/dank/preview"
        assert http.post(url, json={"email":"native@dankmushrooms.net","services":["mailbox"]}).status_code == 401
        response = http.post(url, headers=auth, json={"email":"native@dankmushrooms.net","services":["mailbox"]})
        assert response.status_code == 200, (response.status_code, response.json)
        assert http.post("/v1/organizations/psyche/preview", headers=auth,
                         json={"email":"native@rootedpsyche.org","services":["mailbox"]}).status_code == 403
    print("Gateway verified browser-issued Authentik bearer over native JWKS and enforced organization scope")


def serve_panel():
    from werkzeug.serving import WSGIRequestHandler, make_server

    class QuietRequests(WSGIRequestHandler):
        def log_request(self, code="-", size="-"):
            pass

    client = json.loads((fixture / "oidc.json").read_text())
    issuer = origin + "/application/o/orgworks-oidc/"
    password = (fixture / "gateway-password").read_text()
    host = (fixture / "db-address").read_text().strip()
    dsn = f"host={host} dbname=orgworks user=gateway_login password={password}"
    def appsmith_target(name):
        try:
            return (fixture / name).read_text().strip()
        except FileNotFoundError:
            return None

    app = create_app(issuer, client["client_id"], issuer + "jwks/", dsn, tls_context=context,
                     panel={"secret": client["client_secret"], "origin": "https://panel.orgworks.test:18443",
                            "parent": "https://appsmith.orgworks.test:18444",
                            "return_url": lambda: appsmith_target("appsmith-return"),
                            "synthetic": True, "check_revocation": True,
                            "native_origin": os.getenv("ORGWORKS_NATIVE_ORIGIN"),
                            "native_return_url": lambda: appsmith_target("native-return")},
                     browser_only=True)
    server = make_server("127.0.0.1", 18443, app, ssl_context=(
        str(fixture / "server.crt"), str(fixture / "server.key")
    ), threaded=True, request_handler=QuietRequests)
    (fixture / "gateway.pid").write_text(str(os.getpid()))
    server.serve_forever()


if __name__ == "__main__":
    stages = {"ready": wait_for_bootstrap, "membership": membership, "setup": prepare_oauth,
              "exchange": exchange_code, "gateway": authorize_gateway,
              "panel_setup": lambda: prepare_oauth(panel=True), "panel_serve": serve_panel}
    stages[sys.argv[2]]()
