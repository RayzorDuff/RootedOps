"""Authenticated HTTP transport for the OrgWorks SQL interfaces."""

import os
from uuid import UUID

import jwt
import psycopg
from flask import Flask, g, jsonify, request
from psycopg.rows import dict_row
from werkzeug.exceptions import BadRequest


def create_app(issuer, audience, jwks_url, dsn, *, tls_context=None):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 16384
    for url in (issuer, jwks_url):
        if not url.startswith("https://"):
            raise ValueError("OIDC issuer and JWKS must use HTTPS")
    keys = jwt.PyJWKClient(jwks_url, timeout=5, ssl_context=tls_context)

    @app.before_request
    def authenticate():
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 8192:
            return jsonify(error="authentication_required"), 401
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                return jsonify(error="invalid_token"), 401
            claims = jwt.decode(
                token,
                keys.get_signing_key_from_jwt(token).key,
                algorithms=["RS256"],
                audience=audience,
                issuer=issuer,
                options={"require": ["iss", "aud", "sub", "exp", "iat"], "strict_aud": True},
            )
        except (jwt.InvalidTokenError, jwt.PyJWKClientError):
            return jsonify(error="invalid_token"), 401
        # Authentik inserts uid, azp and scope when encoding an access token.
        # A signed ID token from the same client does not authorize API access.
        scope = claims.get("scope")
        if (
            claims.get("azp") != audience
            or not isinstance(claims.get("uid"), str)
            or not claims["uid"]
            or not isinstance(scope, str)
            or "openid" not in scope.split()
        ):
            return jsonify(error="invalid_token"), 401
        g.db = psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row)
        g.actor = g.db.execute(
            "SELECT orgworks.resolve_actor(%s, %s) AS actor", (issuer, claims["sub"])
        ).fetchone()["actor"]
        if g.actor is None:
            return jsonify(error="organization_access_denied"), 403

    @app.teardown_request
    def close_database(error):
        database = g.pop("db", None)
        if database is not None:
            database.close()

    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    def data(required, optional=()):
        body = request.get_json()
        if not isinstance(body, dict) or not set(required) <= body.keys() <= set(required) | set(optional):
            raise BadRequest
        return body

    def intent(body):
        email, services = body["email"], body["services"]
        if not isinstance(email, str) or len(email) > 254:
            raise BadRequest
        if not isinstance(services, list) or not 1 <= len(services) <= 20 or any(
            not isinstance(service, str) or not 1 <= len(service) <= 64 for service in services
        ):
            raise BadRequest
        return email, services

    def uuid_value(value):
        try:
            return UUID(value)
        except (ValueError, AttributeError, TypeError) as exc:
            raise BadRequest from exc

    @app.errorhandler(BadRequest)
    def malformed(_error):
        return jsonify(error="invalid_request"), 400

    @app.errorhandler(psycopg.Error)
    def database_error(error):
        if error.sqlstate == "42501":
            return jsonify(error="organization_access_denied"), 403
        if error.sqlstate in {"23505", "P0001", "23514"}:
            return jsonify(error="request_conflict_or_invalid_intent"), 409
        return jsonify(error="ledger_unavailable"), 503

    @app.post("/v1/organizations/<org>/preview")
    def preview(org):
        email, services = intent(data(("email", "services")))
        plan = g.db.execute(
            "SELECT * FROM orgworks.plan(%s, %s, %s, %s)", (g.actor, org, email, services)
        ).fetchall()
        return jsonify(steps=plan)

    @app.post("/v1/organizations/<org>/requests")
    def submit(org):
        body = data(("email", "services", "display_name", "idempotency_key"), ("existing_person",))
        email, services = intent(body)
        name = body["display_name"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 160:
            raise BadRequest
        linked = body.get("existing_person")
        row = g.db.execute(
            "SELECT orgworks.submit(%s, %s, %s, %s, %s, %s, %s) AS id",
            (g.actor, org, email, name, None if linked is None else uuid_value(linked),
             uuid_value(body["idempotency_key"]), services),
        ).fetchone()
        g.db.commit()
        return jsonify(id=str(row["id"])), 201

    def detail(org, request_id):
        return g.db.execute(
            "SELECT orgworks.request_detail(%s, %s, %s) AS detail", (g.actor, org, request_id)
        ).fetchone()["detail"]

    @app.get("/v1/organizations/<org>/requests/<uuid:request_id>")
    def status(org, request_id):
        result = detail(org, request_id)
        return (jsonify(error="request_not_found"), 404) if result is None else jsonify(result)

    @app.post("/v1/organizations/<org>/requests/<uuid:request_id>/approve")
    def approve(org, request_id):
        if detail(org, request_id) is None:
            return jsonify(error="request_not_found"), 404
        g.db.execute("SELECT orgworks.approve(%s, %s)", (g.actor, request_id))
        g.db.commit()
        return "", 204

    @app.post("/v1/organizations/<org>/requests/<uuid:request_id>/steps/<step>/acknowledge")
    def acknowledge(org, request_id, step):
        row = g.db.execute(
            "SELECT orgworks.acknowledge_admin(%s, %s, %s, %s) AS done",
            (g.actor, org, request_id, step),
        ).fetchone()
        if not row["done"]:
            return jsonify(error="checkpoint_unavailable"), 409
        g.db.commit()
        return "", 204

    return app


def from_environment():
    return create_app(
        os.environ["ORGWORKS_OIDC_ISSUER"],
        os.environ["ORGWORKS_OIDC_AUDIENCE"],
        os.environ["ORGWORKS_OIDC_JWKS_URL"],
        os.environ["ORGWORKS_GATEWAY_DSN"],
    )
