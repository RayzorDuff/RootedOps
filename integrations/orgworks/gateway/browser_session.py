"""OIDC browser session for the OrgWorks panel embedded by Appsmith CE."""

import hashlib
import json
import secrets
import time
from base64 import urlsafe_b64encode
from threading import Lock
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

import jwt
from flask import Blueprint, abort, make_response, redirect, render_template, request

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


class BrowserSession:
    def __init__(self, issuer, audience, secret, origin, parent, tls_context=None, return_url=None, synthetic=False):
        self.issuer = issuer
        self.audience = audience
        self.secret = secret
        self.origin = https_origin(origin)
        self.parent = https_origin(parent)
        self.return_url = return_url
        self.synthetic = synthetic
        if return_url and not callable(return_url):
            self.appsmith_target()
        if urlsplit(self.origin).hostname == urlsplit(self.parent).hostname:
            raise ValueError("Use a dedicated panel hostname for host-only cookies")
        issuer_parts = urlsplit(issuer)
        authority = https_origin(f"{issuer_parts.scheme}://{issuer_parts.netloc}")
        self.authorize = authority + "/application/o/authorize/"
        self.exchange = authority + "/application/o/token/"
        self.callback = self.origin + "/panel/callback"
        self.opener = build_opener(NoRedirect(), HTTPSHandler(context=tls_context))
        self.entries = {}
        self.lock = Lock()

    def appsmith_target(self):
        value = self.return_url() if callable(self.return_url) else self.return_url
        if not value:
            return None
        target = urlsplit(value)
        if f"{target.scheme}://{target.netloc}" != self.parent or not target.path.startswith("/app/"):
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

        @panel.get("/panel/login")
        def login():
            # Complete sign-in in a top-level tab. The IdP need not allow framing.
            target = self.appsmith_target() if request.args.get("return") == "app" else None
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
            exchange = Request(self.exchange, data=urlencode({
                "grant_type": "authorization_code", "client_id": self.audience,
                "client_secret": self.secret, "redirect_uri": self.callback, "code": code,
                "code_verifier": pending["verifier"],
            }).encode(), headers={"Content-Type": "application/x-www-form-urlencoded"})
            try:
                with self.opener.open(exchange, timeout=8) as response:
                    tokens = json.loads(response.read(65536))
                identity = validate(tokens["id_token"])
                access = validate(tokens["access_token"])
                if (identity.get("nonce") != pending["nonce"] or identity["sub"] != access["sub"]
                        or access.get("azp") != self.audience or not access.get("uid")):
                    abort(401)
            except (OSError, ValueError, KeyError, jwt.PyJWTError):
                abort(401)
            key = self._save(subject=access["sub"], csrf=secrets.token_urlsafe(32),
                             expiry=min(access["exp"], time.time() + LIFETIME))
            target = pending["return_target"] or "/panel/"
            return self.cookie(redirect(target), key)

        @panel.post("/panel/logout")
        def logout():
            item = self.current()
            if not item or not self.csrf(item):
                abort(403)
            self._get(request.cookies[COOKIE], remove=True)
            response = make_response("", 204)
            response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
            return response

        return panel
