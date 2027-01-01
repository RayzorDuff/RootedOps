"""Authenticated on-demand catalog endpoint for n8n (MushroomProcess 099); no network or database."""
import fcntl
import hashlib
import importlib.util
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("commerce_catalog_endpoint", ROOT / "scripts/commerce_catalog_endpoint.py")
ep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ep)

REQUESTS_TOKEN = "r" * 48
METADATA_TOKEN = "m" * 48


def projection(service="requests", **override):
    values = {
        "COMMERCE_CATALOG_MP_DSN": '"host=/run/postgresql dbname=mp user=mp_catalog_worker password=a\\\\b"',
        "COMMERCE_CATALOG_ERP_ORIGIN": "https://erp.example.test",
        "COMMERCE_PRODUCTION_ORDER_PILOT": "1",
    }
    if service == "requests":
        values.update({"COMMERCE_CATALOG_WOO_ORIGIN": "https://shop.example.test", "ERP_AUTHORIZATION": "token a:b",
                       "WOO_AUTHORIZATION": "Basic c3ludGhldGlj", "COMMERCE_CATALOG_REQUESTS_TOKEN": REQUESTS_TOKEN})
    else:
        values.update({"COMMERCE_CATALOG_ERP_READ_AUTHORIZATION": "token r:o",
                       "COMMERCE_CATALOG_METADATA_TOKEN": METADATA_TOKEN})
    values.update(override)
    return "".join(f"{k}={v}\n" for k, v in sorted(values.items()) if v is not None).encode()


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.creds = Path(self.tmp.name) / "credentials"
        self.state = Path(self.tmp.name) / "state"
        self.creds.mkdir()
        self.state.mkdir()
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, service="requests", authorize=True, marker=None, **override):
        raw = projection(service, **override)
        (self.creds / "catalog.env").write_bytes(raw)
        if authorize:
            (self.creds / "authorized").write_text(marker or f"catalog-{service}:{hashlib.sha256(raw).hexdigest()}\n")
        return raw

    def endpoint(self, service="requests", result=None):
        def runner(options):
            self.calls.append(options)
            return result or {"status": "idle", "component": "catalog_" + service}
        return ep.Endpoint(service, self.creds, self.state, runner=runner)

    @staticmethod
    def auth(token=REQUESTS_TOKEN, **extra):
        return dict({"Authorization": "Bearer " + token}, **extra)

    def test_authorized_run_passes_bounded_options_and_correlation(self):
        self.install()
        status, body = self.endpoint().handle("POST", "/v1/run", self.auth(**{"X-Correlation-Id": "n8n-4711"}),
                                              b'{"interval_seconds": 60, "limit": 3}')
        self.assertEqual((200, "idle"), (status, body["status"]))
        self.assertEqual([{"interval_seconds": 60, "limit": 3, "max_age_hours": 12, "correlation_id": "n8n-4711"}],
                         self.calls)

    def test_projection_values_are_read_like_systemd(self):
        self.install()
        endpoint = self.endpoint()
        self.assertEqual("host=/run/postgresql dbname=mp user=mp_catalog_worker password=a\\b",
                         endpoint.environ["COMMERCE_CATALOG_MP_DSN"])
        self.assertEqual("danks.store", endpoint.site())

    def test_token_is_required_and_compared_exactly(self):
        self.install()
        endpoint = self.endpoint()
        for headers in ({}, {"Authorization": REQUESTS_TOKEN}, self.auth("x" * 48), self.auth(METADATA_TOKEN)):
            self.assertEqual(401, endpoint.handle("POST", "/v1/run", headers, b"")[0])
        self.assertEqual([], self.calls)

    def test_restored_or_unauthorized_environment_makes_no_call(self):
        self.install(authorize=False)
        endpoint = self.endpoint()
        status, body = endpoint.handle("POST", "/v1/run", self.auth(), b"")
        self.assertEqual((503, "disabled"), (status, body["status"]))
        self.assertIn("not authorized", body["detail"])
        health = endpoint.handle("GET", "/v1/health", self.auth(), b"")[1]
        self.assertEqual((False, True), (health["authorized"], health["configured"]))
        self.assertEqual([], self.calls)

    def test_changed_projection_needs_new_authorization(self):
        old = projection()
        self.install(marker=f"catalog-requests:{hashlib.sha256(old).hexdigest()}", WOO_AUTHORIZATION="Basic cm90YXRlZA==")
        status, body = self.endpoint().handle("POST", "/v1/run", self.auth(), b"")
        self.assertEqual(503, status)
        self.assertIn("does not match the installed configuration", body["detail"])
        # A marker for the other service never authorizes this one.
        raw = self.install()
        (self.creds / "authorized").write_text(f"catalog-metadata:{hashlib.sha256(raw).hexdigest()}")
        self.assertEqual(503, self.endpoint().handle("POST", "/v1/run", self.auth(), b"")[0])
        self.assertEqual([], self.calls)

    def test_missing_projection_rejects_every_request(self):
        endpoint = self.endpoint()
        self.assertEqual(401, endpoint.handle("GET", "/v1/health", self.auth(), b"")[0])

    def test_routes_methods_and_input_limits(self):
        self.install()
        endpoint = self.endpoint()
        self.assertEqual(404, endpoint.handle("POST", "/v1/exec", self.auth(), b"")[0])
        self.assertEqual(405, endpoint.handle("GET", "/v1/run", self.auth(), b"")[0])
        self.assertEqual(405, endpoint.handle("POST", "/v1/health", self.auth(), b"")[0])
        self.assertEqual(413, endpoint.handle("POST", "/v1/run", self.auth(), b" " * 5000)[0])
        for body in (b"[1]", b'{"limit": 99}', b'{"limit": true}', b'{"command": "id"}', b'{"request_id": "x"}',
                     b"not json"):
            self.assertEqual(400, endpoint.handle("POST", "/v1/run", self.auth(), body)[0], body)
        self.assertEqual([], self.calls)

    def test_misconfiguration_is_reported_without_values(self):
        self.install(COMMERCE_CATALOG_WOO_ORIGIN="http://shop.example.test")
        status, body = self.endpoint().handle("POST", "/v1/run", self.auth(), b"")
        self.assertEqual((500, "misconfigured"), (status, body["status"]))
        self.assertNotIn("Basic", json.dumps(body))
        self.install(WOO_AUTHORIZATION=None)
        status, body = self.endpoint().handle("POST", "/v1/run", self.auth(), b"")
        self.assertEqual(["WOO_AUTHORIZATION"], body["missing"])
        self.install(COMMERCE_CATALOG_REQUESTS_TOKEN="short")
        self.assertEqual(401, self.endpoint().handle("POST", "/v1/run", self.auth(), b"")[0])
        self.assertEqual(500, self.endpoint().handle("POST", "/v1/run", self.auth("short"), b"")[0])

    def test_concurrent_run_of_the_same_service_is_refused(self):
        self.install()
        with open(self.state / "requests.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            status, body = self.endpoint().handle("POST", "/v1/run", self.auth(), b"")
        self.assertEqual((409, "busy"), (status, body["status"]))
        self.assertEqual([], self.calls)
        self.assertEqual(200, self.endpoint().handle("POST", "/v1/run", self.auth(), b"")[0])

    def categories(self, result, service="requests"):
        def read():
            self.calls.append("categories")
            if isinstance(result, Exception):
                raise result
            return result
        return ep.Endpoint(service, self.creds, self.state, categories=read,
                           runner=lambda options: self.fail("the lookup must not execute catalog requests"))

    def test_category_lookup_reads_only_categories(self):
        self.install()
        status, body = self.categories(4).handle("POST", "/v1/categories", self.auth(), b"{}")
        self.assertEqual((200, "ok", True, 4), (status, body["status"], body["refreshed"], body["category_count"]))
        status, body = self.categories(None).handle("POST", "/v1/categories", self.auth(), b"")
        self.assertEqual((200, "idle", False), (status, body["status"], body["refreshed"]))
        status, body = self.categories(RuntimeError("token=abc123 refused")).handle(
            "POST", "/v1/categories", self.auth(), b"")
        self.assertEqual(502, status)
        self.assertNotIn("abc123", json.dumps(body))

    def test_category_lookup_does_not_wait_for_a_running_request_run(self):
        self.install()
        with open(self.state / "requests.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(200, self.categories(1).handle("POST", "/v1/categories", self.auth(), b"")[0])

    def test_category_lookup_keeps_authentication_authorization_and_input_limits(self):
        self.install()
        endpoint = self.categories(1)
        self.assertEqual(401, endpoint.handle("POST", "/v1/categories", self.auth("x" * 48), b"")[0])
        self.assertEqual(405, endpoint.handle("GET", "/v1/categories", self.auth(), b"")[0])
        for body in (b'{"limit": 1}', b'{"site_key": "other"}', b"[]"):
            self.assertEqual(400, endpoint.handle("POST", "/v1/categories", self.auth(), body)[0])
        self.install(authorize=False)
        (self.creds / "authorized").unlink()
        self.assertEqual(503, self.categories(1).handle("POST", "/v1/categories", self.auth(), b"")[0])
        self.assertEqual([], self.calls)
        # The read-only ERPNext service has no WooCommerce credential and no such route.
        self.install("metadata")
        self.assertEqual(404, self.categories(1, "metadata").handle(
            "POST", "/v1/categories", self.auth(METADATA_TOKEN), b"")[0])

    def test_failed_run_is_a_gateway_error(self):
        self.install()
        status, body = self.endpoint(result={"status": "error", "error": "OperationalError"}).handle(
            "POST", "/v1/run", self.auth(), b"")
        self.assertEqual((502, "error"), (status, body["status"]))

    def test_metadata_service_needs_only_read_credentials(self):
        self.install("metadata")
        endpoint = self.endpoint("metadata")
        self.assertIsNone(endpoint.configuration_problem())
        self.assertNotIn("WOO_AUTHORIZATION", endpoint.environ)
        status, _ = endpoint.handle("POST", "/v1/run", self.auth(METADATA_TOKEN), b'{"max_age_hours": 6}')
        self.assertEqual(200, status)
        self.assertEqual(6, self.calls[0]["max_age_hours"])
        self.assertEqual(401, endpoint.handle("POST", "/v1/run", self.auth(), b"")[0])

    def test_one_http_request_over_an_accepted_socket(self):
        self.install()
        server, client = socket.socketpair()
        thread = threading.Thread(target=ep.serve_connection, args=(server, self.endpoint()))
        thread.start()
        body = b'{"limit": 2}'
        client.sendall(b"POST /v1/run HTTP/1.1\r\nHost: catalog\r\nAuthorization: Bearer " + REQUESTS_TOKEN.encode()
                       + b"\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode()
                       + b"\r\nX-Correlation-Id: n8n-9\r\n\r\n" + body)
        response = b""
        while chunk := client.recv(65536):
            response += chunk
        thread.join(5)
        server.close()
        client.close()
        head, _, payload = response.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 200"), head)
        self.assertIn(b"Cache-Control: no-store", head)
        self.assertEqual("idle", json.loads(payload)["status"])
        self.assertEqual(2, self.calls[0]["limit"])


class UnitFileTests(unittest.TestCase):
    def test_units_are_socket_activated_hardened_and_never_enabled(self):
        for service, port in (("requests", 8104), ("metadata", 8105)):
            sock = (ROOT / f"config/systemd/rootedops-catalog-{service}.socket").read_text()
            unit = (ROOT / f"config/systemd/rootedops-catalog-{service}@.service").read_text()
            self.assertIn("Accept=yes", sock)
            self.assertIn(f"ListenStream=127.0.0.1:{port}", sock)
            for text in (sock, unit):
                self.assertNotIn("WantedBy=", text)
                self.assertNotIn("OnCalendar", text)
            for setting in ("StandardInput=socket", "NoNewPrivileges=yes", "ProtectSystem=strict",
                            "CapabilityBoundingSet=", f"--service {service}",
                            f"LoadCredential=catalog.env:/run/rootedops/commerce-catalog-{service}.env",
                            f"LoadCredential=authorized:/run/rootedops/catalog-{service}-authorized",
                            "RuntimeMaxSec="):
                self.assertIn(setting, unit)
            self.assertNotIn("Restart=", unit)


if __name__ == "__main__":
    unittest.main()
