"""HTTP authorization and lifecycle checks against a disposable ledger."""

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from orgworks_gateway import create_app


issuer = "https://orgworks.test.invalid/application/o/orgworks/"
audience = "orgworks-synthetic"
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
now = datetime.now(timezone.utc)


def token(subject, **overrides):
    claims = dict(iss=issuer, aud=audience, sub=subject, iat=now, exp=now + timedelta(minutes=3),
                  azp=audience, uid="synthetic-access", scope="openid")
    claims.update(overrides)
    return {"Authorization": "Bearer " + jwt.encode(claims, key, algorithm="RS256", headers={"kid": "fixture"})}


def run(stage, fixture_dir):
    password = (fixture_dir / "gateway-password").read_text().strip()
    app = create_app(issuer, audience, issuer + "jwks/",
                     f"host=127.0.0.1 dbname=orgworks user=gateway_login password={password}")
    client = app.test_client()
    global_operator = token("global")
    dank_operator = token("dank")
    base = "/v1/organizations"
    fixture = {
        "dank": ("employee@dankmushrooms.net", ["mailbox", "mailbox_access", "collaboration", "activation"]),
        "psyche": ("employee@rootedpsyche.org", ["mailbox", "activation", "identity", "contacts"]),
    }

    def preview(org, headers, **extra):
        email, services = fixture[org]
        return client.post(f"{base}/{org}/preview", headers=headers, json=dict(email=email, services=services, **extra))

    def submit(org):
        email, services = fixture[org]
        intent = dict(email=email, services=services, display_name="Synthetic Employee", idempotency_key=str(uuid4()))
        path = f"{base}/{org}/requests"
        created = client.post(path, headers=global_operator, json=intent)
        assert created.status_code == 201, created.status_code
        assert client.post(path, headers=global_operator, json=intent).json == created.json
        request_path = f"{path}/{created.json['id']}"
        assert client.post(request_path + "/approve", headers=token("employee")).status_code == 403
        assert client.post(request_path + "/approve", headers=global_operator).status_code == 204
        (fixture_dir / org).write_text(created.json["id"])

    def path(org):
        return f"{base}/{org}/requests/{(fixture_dir / org).read_text().strip()}"

    def steps(org):
        response = client.get(path(org), headers=global_operator)
        assert response.status_code == 200, response.status_code
        return {step["name"]: step for step in response.json["steps"]}

    # Replace only signing-key retrieval. The real gateway verifies the RSA
    # signature, issuer, audience and claims and uses actual PostgreSQL roles.
    with patch.object(jwt.PyJWKClient, "get_signing_key_from_jwt", return_value=SimpleNamespace(key=key.public_key())):
        if stage == "submit":
            assert preview("dank", {}).status_code == 401
            assert preview("dank", token("global", aud="different-app")).status_code == 401
            assert preview("dank", token("global", iss="https://other.test.invalid/")).status_code == 401
            assert preview("dank", token("global", exp=now - timedelta(seconds=1))).status_code == 401
            invalid_key = jwt.encode(dict(iss=issuer, aud=audience, sub="global", iat=now,
                                         exp=now + timedelta(minutes=1)),
                                     rsa.generate_private_key(public_exponent=65537, key_size=2048),
                                     algorithm="RS256", headers={"kid": "fixture"})
            assert preview("dank", {"Authorization": f"Bearer {invalid_key}"}).status_code == 401
            assert preview("dank", token("global", uid=None)).status_code == 401
            assert preview("dank", token("unknown")).status_code == 403
            assert preview("dank", token("employee", groups=["orgworks-admin"])).status_code == 403
            assert preview("psyche", dank_operator).status_code == 403
            assert preview("dank", dank_operator, actor="global").status_code == 400
            assert preview("dank", dank_operator).status_code == 200
            assert preview("psyche", global_operator).status_code == 200
            submit("dank")
            submit("psyche")
            assert client.get(path("psyche"), headers=dank_operator).status_code == 403
        elif stage == "acknowledge":
            before = steps("dank")
            assert before["collaboration"]["state"] == "awaiting_admin"
            assert before["activation"]["state"] == "blocked"
            assert before["mailbox"]["attempts"] == 2
            assert before["mailbox"]["reference"]
            (fixture_dir / "reference").write_text(before["mailbox"]["reference"])
            endpoint = path("dank") + "/steps/collaboration/acknowledge"
            assert client.post(endpoint, headers=token("employee")).status_code == 403
            assert client.post(endpoint, headers=dank_operator).status_code == 204
            assert client.post(endpoint, headers=dank_operator).status_code == 409
        elif stage == "verify":
            dank, psyche = steps("dank"), steps("psyche")
            assert dank["mailbox"]["attempts"] == 2
            assert dank["mailbox"]["reference"] == (fixture_dir / "reference").read_text()
            assert dank["collaboration"]["state"] == "completed"
            assert dank["activation"]["state"] == "awaiting_user"
            assert dank["credential_scope"]["state"] == "skipped"
            assert dank["mailflow"]["state"] == "skipped"
            assert psyche["mailbox"]["state"] == "completed"
            assert psyche["activation"]["state"] == "awaiting_user"
            assert psyche["contacts"]["state"] == "blocked"
        else:
            raise ValueError("Unknown acceptance stage")
    print(f"OrgWorks gateway acceptance stage passed: {stage}")


if __name__ == "__main__":
    run(sys.argv[1], Path(os.environ["ORGWORKS_FIXTURE_DIR"]))
