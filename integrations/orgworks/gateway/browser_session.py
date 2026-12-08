"""Confidential OAuth client and server-side OrgWorks browser sessions."""

import hashlib
import json
import secrets
import time
from base64 import urlsafe_b64encode
from threading import Lock
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

import jwt
from flask import Blueprint, abort, current_app, make_response, redirect, render_template, request

COOKIE = "__Host-orgworks-session"
LIFETIME = 300


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def https_origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or
            parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("Expected an exact HTTPS origin")
    return value


def access_subject(claims, audience):
    scope = claims.get("scope")
    uid = claims.get("uid")
    if (claims.get("azp") == audience and isinstance(uid, str) and uid
            and isinstance(scope, str) and "openid" in scope.split()):
        return claims["sub"]
    return None


class BrowserSession:
    def __init__(self, issuer, audience, secret, origin, parent, tls_context=None, return_url=None, synthetic=False, check_revocation=False, native_origin=None, native_return_url=None):
        self.issuer = issuer
        self.audience = audience
        self.secret = secret
        self.origin = https_origin(origin)
        self.parent = https_origin(parent)
        self.native_origin = https_origin(native_origin) if native_origin else None
        if self.native_origin == self.origin:
            raise ValueError("Use separate viewer and gateway origins")
        self.return_url = return_url
        self.native_return_url = native_return_url
        self.synthetic = synthetic
        self.check_revocation = check_revocation
        if return_url and not callable(return_url):
            self.appsmith_target()
        if urlsplit(self.origin).hostname == urlsplit(self.parent).hostname:
            raise ValueError("Use a dedicated panel hostname for host-only cookies")
        issuer_parts = urlsplit(issuer)
        authority = https_origin(f"{issuer_parts.scheme}://{issuer_parts.netloc}")
        self.authorize = authority + "/application/o/authorize/"
        self.exchange = authority + "/application/o/token/"
        self.introspection = authority + "/application/o/introspect/"
        self.revocation = authority + "/application/o/revoke/"
        self.callback = self.origin + "/panel/callback"
        self.opener = build_opener(NoRedirect(), HTTPSHandler(context=tls_context))
        self.entries = {}
        self.lock = Lock()

    def appsmith_target(self, *, native=False):
        configured = self.native_return_url if native else self.return_url
        origin = self.native_origin if native else self.parent
        value = configured() if callable(configured) else configured
        if not value:
            return None
        target = urlsplit(value)
        if f"{target.scheme}://{target.netloc}" != origin or not target.path.startswith("/app/"):
            raise ValueError("Panel return must target the configured Appsmith application")
        return value

    def _get(self, key, remove=False):
        with self.lock:
            item = self.entries.pop(key, None) if remove else self.entries.get(key)
            if item and item["expiry"] > time.time():
                return item
        return None

    def _consume_pending(self, key, state):
        with self.lock:
            item = self.entries.get(key)
            if (not item or item["expiry"] <= time.time() or "state" not in item
                    or not state.isascii() or not secrets.compare_digest(state, item["state"])):
                return None
            return self.entries.pop(key)

    def _save(self, **values):
        with self.lock:
            now = time.time()
            self.entries = {key: value for key, value in self.entries.items() if value["expiry"] > now}
            if len(self.entries) >= 4096:
                abort(503)
            key = secrets.token_urlsafe(32)
            self.entries[key] = values
        return key

    def current(self):
        key = request.cookies.get(COOKIE, "")
        item = self._get(key)
        return item if item and "subject" in item else None

    def token_request(self, url, **fields):
        return self.opener.open(Request(url, data=urlencode({
            "client_id": self.audience, "client_secret": self.secret, **fields,
        }).encode(), headers={"Content-Type": "application/x-www-form-urlencoded"}), timeout=5)

    def authorized(self):
        item = self.current()
        if not item or not self.check_revocation:
            return item
        try:
            with self.token_request(self.introspection, token=item["access_token"],
                                    token_type_hint="access_token") as response:
                claims = json.loads(response.read(65536))
        except (OSError, ValueError):
            abort(503)
        if not isinstance(claims, dict):
            abort(503)
        if claims.get("active") is not True:
            self._get(request.cookies[COOKIE], remove=True)
            return None
        # Recheck after the provider call in case another request logged out.
        return self.current()

    def csrf(self, item):
        supplied = request.headers.get("X-OrgWorks-CSRF", "")
        return (request.headers.get("Origin") == self.origin and supplied.isascii()
                and secrets.compare_digest(supplied, item["csrf"]))

    def cookie(self, response, key):
        response.set_cookie(COOKIE, key, secure=True, httponly=True, samesite="Lax",
                            path="/", max_age=LIFETIME)
        return response

    def routes(self, validate):
        panel = Blueprint("browser", __name__)

        @panel.before_request
        def check_origin():
            if request.host_url.rstrip("/") != self.origin:
                abort(400)

        @panel.get("/panel/")
        def home():
            item = self.current()
            return render_template("panel.html", csrf=item["csrf"] if item else None, synthetic=self.synthetic,
                                   embedded_return=bool(self.appsmith_target()))

        @panel.get("/panel/native-transport")
        def native_transport():
            if not self.native_origin:
                abort(404)
            item = self.authorized()
            return render_template("native_transport.html", parent=self.native_origin,
                                   csrf=item["csrf"] if item else "")

        @panel.get("/panel/login")
        def login():
            # Complete sign-in in a top-level tab. The IdP need not allow framing.
            destination = request.args.get("return")
            target = self.appsmith_target(native=destination == "native") if destination in {"app", "native"} else None
            if self.current():
                return redirect(target or "/panel/")
            state, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(3))
            key = self._save(expiry=time.time() + LIFETIME, state=state, verifier=verifier, nonce=nonce,
                             return_target=target)
            challenge = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            url = self.authorize + "?" + urlencode({
                "client_id": self.audience, "redirect_uri": self.callback, "response_type": "code",
                "scope": "openid", "state": state, "nonce": nonce, "code_challenge": challenge,
                "code_challenge_method": "S256",
            })
            return self.cookie(redirect(url), key)

        @panel.get("/panel/callback")
        def callback():
            key = request.cookies.get(COOKIE, "")
            pending = self._consume_pending(key, request.args.get("state", ""))
            if not pending:
                abort(400)
            code = request.args.get("code")
            if not code:
                abort(400)
            try:
                with self.token_request(self.exchange, grant_type="authorization_code",
                                        redirect_uri=self.callback, code=code,
                                        code_verifier=pending["verifier"]) as response:
                    tokens = json.loads(response.read(65536))
                identity = validate(tokens["id_token"])
                access = validate(tokens["access_token"])
                if (identity.get("nonce") != pending["nonce"] or identity["sub"] != access["sub"]
                        or not access_subject(access, self.audience)):
                    abort(401)
            except (OSError, ValueError, KeyError, TypeError, jwt.PyJWTError):
                abort(401)
            key = self._save(subject=access["sub"], csrf=secrets.token_urlsafe(32),
                             expiry=min(access["exp"], time.time() + LIFETIME),
                             **({"access_token": tokens["access_token"]} if self.check_revocation else {}))
            target = pending["return_target"] or "/panel/"
            return self.cookie(redirect(target), key)

        @panel.post("/panel/logout")
        def logout():
            item = self.current()
            if not item or not self.csrf(item):
                abort(403)
            removed = self._get(request.cookies[COOKIE], remove=True)
            if removed and self.check_revocation:
                try:
                    with self.token_request(self.revocation, token=removed["access_token"],
                                            token_type_hint="access_token"):
                        pass
                except OSError:
                    # Local termination is immediate even when the provider is unavailable.
                    current_app.logger.warning("OrgWorks OAuth token revocation request failed")
            response = make_response("", 204)
            response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
            return response

        return panel
