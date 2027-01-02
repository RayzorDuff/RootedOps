"""Authenticated HTTP transport for the OrgWorks SQL interfaces."""

import os
from uuid import UUID

import jwt
import psycopg
from flask import Flask, g, jsonify, request
from psycopg.rows import dict_row
from werkzeug.exceptions import BadRequest

from browser_session import BrowserSession, access_subject


def create_app(issuer, audience, jwks_url, dsn, *, tls_context=None, panel=None, browser_only=False):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 16384
    for url in (issuer, jwks_url):
        if not url.startswith("https://"):
            raise ValueError("OIDC issuer and JWKS must use HTTPS")
    keys = jwt.PyJWKClient(jwks_url, timeout=5, ssl_context=tls_context)

    def validate_token(token):
        if not isinstance(token, str) or len(token) > 8192:
            raise jwt.InvalidTokenError()
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise jwt.InvalidTokenError()
        return jwt.decode(
            token, keys.get_signing_key_from_jwt(token).key,
            algorithms=["RS256"], audience=audience, issuer=issuer,
            options={"require": ["iss", "aud", "sub", "exp", "iat"], "strict_aud": True},
        )

    browser = BrowserSession(issuer, audience, tls_context=tls_context, **panel) if panel else None
    if browser_only and (not browser or not browser.check_revocation):
        raise ValueError("Browser-only transport requires an OAuth session with revocation checks")
    if browser and browser.native_origin and not browser_only:
        raise ValueError("Native transport requires browser-only authorization")
    if browser:
        app.register_blueprint(browser.routes(validate_token))

    @app.before_request
    def authenticate():
        if request.blueprint == "browser" or request.endpoint == "static":
            return None
        if browser_only and "Authorization" in request.headers:
            return jsonify(error="authentication_required"), 401
        if browser and not request.headers.get("Authorization"):
            if request.host_url.rstrip("/") != browser.origin:
                return jsonify(error="invalid_origin"), 400
            item = browser.authorized()
            if not item:
                return jsonify(error="authentication_required"), 401
            if request.method != "GET" and not browser.csrf(item):
                return jsonify(error="invalid_csrf"), 403
            return resolve(item["subject"])
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            return jsonify(error="authentication_required"), 401
        try:
            claims = validate_token(token)
        except jwt.PyJWTError:
            return jsonify(error="invalid_token"), 401
        # Authentik inserts uid, azp and scope when encoding an access token.
        # A signed ID token from the same client does not authorize API access.
        subject = access_subject(claims, audience)
        if not subject:
            return jsonify(error="invalid_token"), 401
        return resolve(subject)

    def resolve(subject):
        g.db = psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row)
        g.actor = g.db.execute(
            "SELECT orgworks.resolve_actor(%s, %s) AS actor", (issuer, subject)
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
        response.headers["Referrer-Policy"] = "no-referrer"
        if browser:
            parent = (browser.native_origin or "'none'") if request.endpoint == "browser.native_transport" else browser.parent
            response.headers["Content-Security-Policy"] = (
                f"default-src 'none'; script-src 'self'; connect-src 'self'; "
                f"style-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors {parent}"
            )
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
        if error.sqlstate in {"23505", "P0001", "23514", "P0002"}:
            return jsonify(error="request_conflict_or_invalid_intent"), 409
        return jsonify(error="ledger_unavailable"), 503

    @app.get("/v1/viewer/admission")
    def viewer_admission():
        if not browser or not browser.native_origin:
            return "", 404
        allowed = g.db.execute("SELECT orgworks.has_organization_access(%s) AS allowed",
                               (g.actor,)).fetchone()["allowed"]
        return ("", 204) if allowed else ("", 403)

    @app.get("/v1/operator")
    def operator():
        result = g.db.execute(
            "SELECT orgworks.operator_context(%s) AS operator", (g.actor,)
        ).fetchone()["operator"]
        if result is None:
            return jsonify(error="organization_access_denied"), 403
        return jsonify(result)

    @app.get("/v1/organizations/<org>/workspace")
    def workspace(org):
        before = request.args.get("before")
        if before is not None and (not before.isascii() or not before.isdecimal() or len(before) > 18):
            raise BadRequest
        return jsonify(g.db.execute("SELECT orgworks.workspace(%s, %s, %s) AS result",
                                    (g.actor, org, before)).fetchone()["result"])

    @app.post("/v1/organizations/<org>/people/search")
    def people(org):
        query = data(("query",))["query"]
        if not isinstance(query, str) or not 2 <= len(query.strip()) <= 160:
            raise BadRequest
        return jsonify(people=g.db.execute("SELECT * FROM orgworks.lookup_member(%s, %s, %s)",
                                           (g.actor, org, query.strip())).fetchall())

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
        if result is None:
            return jsonify(error="request_not_found"), 404
        lifecycle = g.db.execute(
            "SELECT orgworks.lifecycle_status(%s, %s, %s) AS lifecycle", (g.actor, org, request_id)
        ).fetchone()["lifecycle"]
        inventory = g.db.execute(
            "SELECT orgworks.request_inventory(%s, %s, %s) AS inventory", (g.actor, org, request_id)
        ).fetchone()["inventory"]
        return jsonify(result | lifecycle | inventory)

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

    @app.post("/v1/organizations/<org>/requests/<uuid:request_id>/credential-actions")
    def credential_action(org, request_id):
        body = data(("operation", "idempotency_key"))
        if not isinstance(body["operation"], str):
            raise BadRequest
        if detail(org, request_id) is None:
            return jsonify(error="request_not_found"), 404
        row = g.db.execute(
            "SELECT orgworks.plan_credential(%s, %s, %s, %s, %s) AS id",
            (g.actor, org, request_id, uuid_value(body["idempotency_key"]), body["operation"]),
        ).fetchone()
        g.db.commit()
        return jsonify(id=str(row["id"])), 202

    @app.post("/v1/organizations/<org>/requests/<uuid:request_id>/offboard")
    def offboard(org, request_id):
        if detail(org, request_id) is None:
            return jsonify(error="request_not_found"), 404
        g.db.execute("SELECT orgworks.begin_offboarding(%s, %s, %s)", (g.actor, org, request_id))
        g.db.commit()
        return "", 202

    return app


def from_environment():
    panel = None
    browser_only = os.environ.get("ORGWORKS_BROWSER_ONLY") == "1"
    if os.environ.get("ORGWORKS_PANEL_ORIGIN"):
        panel = {
            "origin": os.environ["ORGWORKS_PANEL_ORIGIN"],
            "parent": os.environ["ORGWORKS_APPSMITH_ORIGIN"],
            "secret": os.environ["ORGWORKS_OIDC_CLIENT_SECRET"],
            "check_revocation": browser_only,
            "native_origin": os.environ.get("ORGWORKS_NATIVE_ORIGIN"),
            "native_return_url": os.environ.get("ORGWORKS_NATIVE_RETURN_URL"),
            "return_url": os.environ.get("ORGWORKS_APPSMITH_RETURN_URL"),
        }
    return create_app(
        os.environ["ORGWORKS_OIDC_ISSUER"],
        os.environ["ORGWORKS_OIDC_AUDIENCE"],
        os.environ["ORGWORKS_OIDC_JWKS_URL"],
        os.environ["ORGWORKS_GATEWAY_DSN"],
        panel=panel, browser_only=browser_only,
    )
