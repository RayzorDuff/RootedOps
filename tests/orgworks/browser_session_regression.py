import io
import json
import time
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from flask import Flask
from werkzeug.exceptions import ServiceUnavailable
from browser_session import BrowserSession, COOKIE
from orgworks_gateway import create_app


ORIGIN = "https://panel.orgworks.test"
PARENT = "https://appsmith.orgworks.test"


class BrowserSessionTests(unittest.TestCase):
    def setUp(self):
        self.browser = BrowserSession("https://auth.orgworks.test/application/o/orgworks/",
                                      "orgworks", "synthetic-client-secret", ORIGIN, PARENT)
        self.app = Flask(__name__, template_folder="../../integrations/orgworks/gateway/templates")
        self.app.register_blueprint(self.browser.routes(self.validate))
        self.client = self.app.test_client()
        self.nonce = None

    def validate(self, token):
        claims = {"sub": "synthetic-subject", "exp": int(time.time()) + 30}
        if token == "fixture-id":
            return dict(claims, nonce=self.nonce)
        assert token == "fixture-access"
        return dict(claims, azp="orgworks", uid="fixture", scope="openid")

    def login(self, query_string="", target="/panel/"):
        redirect = self.client.get("/panel/login" + query_string, base_url=ORIGIN)
        query = parse_qs(urlsplit(redirect.location).query)
        self.nonce = query["nonce"][0]
        state = query["state"][0]
        tokens = json.dumps({"id_token": "fixture-id", "access_token": "fixture-access"}).encode()
        with patch.object(self.browser.opener, "open", return_value=io.BytesIO(tokens)):
            callback = self.client.get(f"/panel/callback?code=fixture-code&state={state}", base_url=ORIGIN)
        self.assertEqual(callback.status_code, 302)
        self.assertEqual(callback.location, target)
        self.assertNotIn("fixture-access", str(callback.headers))
        return state

    def test_login_state_is_one_time_and_cookie_expires(self):
        state = self.login()
        replay = self.client.get(f"/panel/callback?code=fixture-code&state={state}", base_url=ORIGIN)
        self.assertEqual(replay.status_code, 400)
        self.assertIn(b"Dry run", self.client.get("/panel/", base_url=ORIGIN).data)
        with patch("browser_session.time.time", return_value=time.time() + 31):
            self.assertIn(b"Sign in with Authentik", self.client.get("/panel/", base_url=ORIGIN).data)

    def test_logout_requires_csrf_and_revokes_replay(self):
        self.login()
        cookie = self.client.get_cookie(COOKIE, domain="panel.orgworks.test")
        self.assertTrue(cookie.http_only and cookie.secure)
        session = self.browser._get(cookie.value)
        with self.app.test_request_context("/panel/logout", method="POST", base_url=ORIGIN,
                                           headers={"Origin": PARENT, "X-OrgWorks-CSRF": session["csrf"]}):
            self.assertFalse(self.browser.csrf(session))
        response = self.client.post("/panel/logout", base_url=ORIGIN,
                                    headers={"Origin": ORIGIN, "X-OrgWorks-CSRF": session["csrf"]})
        self.assertEqual(response.status_code, 204)
        self.client.set_cookie(COOKIE, cookie.value, domain="panel.orgworks.test")
        self.assertIn(b"Sign in with Authentik", self.client.get("/panel/", base_url=ORIGIN).data)

    def test_provider_revocation_and_outage(self):
        self.browser.check_revocation = True
        self.login()
        cookie = self.client.get_cookie(COOKIE, domain="panel.orgworks.test")
        with self.app.test_request_context("/", base_url=ORIGIN, headers={"Cookie": f"{COOKIE}={cookie.value}"}):
            with patch.object(self.browser, "token_request", return_value=io.BytesIO(b'{"active":true}')) as check:
                self.assertEqual(self.browser.authorized()["subject"], "synthetic-subject")
                check.assert_called_once_with(self.browser.introspection, token="fixture-access",
                                              token_type_hint="access_token")
            with patch.object(self.browser, "token_request", side_effect=OSError):
                with self.assertRaises(ServiceUnavailable):
                    self.browser.authorized()
            self.assertIsNotNone(self.browser.current())
            with patch.object(self.browser, "token_request", return_value=io.BytesIO(b'{"active":false}')):
                self.assertIsNone(self.browser.authorized())
            self.assertIsNone(self.browser.current())

    def test_logout_revokes_provider_token_and_keeps_termination_on_failure(self):
        self.browser.check_revocation = True
        self.login()
        cookie = self.client.get_cookie(COOKIE, domain="panel.orgworks.test")
        session = self.browser._get(cookie.value)
        with self.assertLogs(self.app.logger, level="WARNING") as logs:
            with patch.object(self.browser, "token_request", side_effect=OSError("sensitive detail")) as revoke:
                response = self.client.post("/panel/logout", base_url=ORIGIN,
                    headers={"Origin": ORIGIN, "X-OrgWorks-CSRF": session["csrf"]})
                self.assertEqual(response.status_code, 204)
                revoke.assert_called_once_with(self.browser.revocation, token="fixture-access",
                                               token_type_hint="access_token")
            self.assertNotIn("sensitive detail", str(logs.output))
        self.assertIsNone(self.browser._get(cookie.value))

    def test_browser_only_never_falls_back_to_bearer(self):
        issuer = "https://auth.orgworks.test/application/o/orgworks/"
        with self.assertRaises(ValueError):
            create_app(issuer, "orgworks", issuer + "jwks/", "", browser_only=True)
        app = create_app(issuer, "orgworks", issuer + "jwks/", "", browser_only=True,
            panel={"secret": "fixture", "origin": ORIGIN, "parent": PARENT, "check_revocation": True})
        with app.test_client() as client:
            response = client.get("/v1/organizations/dank/workspace", base_url=ORIGIN,
                                  headers={"Authorization": "Bearer fixture"})
            self.assertEqual(response.status_code, 401)

    def test_native_transport_is_opt_in_and_has_a_dedicated_frame_origin(self):
        issuer = "https://auth.orgworks.test/application/o/orgworks/"
        viewer = "https://viewer.orgworks.test"
        settings = {"secret": "fixture", "origin": ORIGIN, "parent": PARENT,
                    "native_origin": viewer, "check_revocation": True}
        with self.assertRaises(ValueError):
            create_app(issuer, "orgworks", issuer + "jwks/", "", panel=settings)
        app = create_app(issuer, "orgworks", issuer + "jwks/", "",
                         panel=settings, browser_only=True)
        with app.test_client() as http:
            response = http.get("/panel/native-transport", base_url=ORIGIN)
            self.assertEqual(response.status_code, 200)
            self.assertIn(f"frame-ancestors {viewer}", response.headers["Content-Security-Policy"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIn(b'name="orgworks-csrf" content=""', response.data)
            self.assertNotIn(PARENT, response.headers["Content-Security-Policy"])
        self.assertEqual(self.client.get("/panel/native-transport", base_url=ORIGIN).status_code, 404)

    def test_return_uses_only_the_configured_appsmith_application(self):
        target = PARENT + "/app/orgworks/workspace"
        self.browser.return_url = target
        self.login("?return=app&next=https://untrusted.invalid/", target)
        for invalid in ("https://untrusted.invalid/app/orgworks", PARENT + "/unrelated"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                BrowserSession("https://auth.orgworks.test", "orgworks", "fixture",
                               ORIGIN, PARENT, return_url=invalid)

    def test_same_host_different_port_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "dedicated panel hostname"):
            BrowserSession("https://auth.orgworks.test", "orgworks", "fixture", ORIGIN, ORIGIN + ":444")
        self.assertEqual(self.client.get("/panel/login", base_url=PARENT).status_code, 400)


if __name__ == "__main__":
    unittest.main()
