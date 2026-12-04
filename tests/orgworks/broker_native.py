"""HTTPS destination simulator and real ledger broker acceptance."""

import json
import os
import secrets
import ssl
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import UUID, uuid4

import psycopg


def run(directory):
    records = {}
    effects = []
    token = secrets.token_urlsafe(32)
    issue_secret, replacement = (secrets.token_urlsafe(32) for _ in range(2))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, body):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def operation(self):
            assert self.headers["Authorization"] == "Bearer " + token
            return str(UUID(self.path.removeprefix("/v1/credential-operations/")))

        def do_GET(self):
            key = self.operation()
            self.respond(200, records.get(key, {"operation": key, "state": "missing"}))

        def do_PUT(self):
            key = self.operation()
            assert key not in records, "Duplicate provider mutation"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["mailbox"] == "synthetic@dankmushrooms.net"
            assert body["organization"] == "dank"
            expected = {"issue": issue_secret, "rotate": replacement, "revoke": None}
            assert body["credential"] == expected[body["action"]]
            effects.append(body["action"])
            records[key] = {k: body[k] for k in ("operation", "request_id", "organization", "action")}
            records[key]["state"] = "confirmed"
            if body["action"] == "issue":
                # Commit the operation, then return an ambiguous transport
                # result with a canary to prove error bodies are suppressed.
                self.respond(503, {"diagnostic": body["credential"]})
            else:
                self.respond(200, records[key])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / "server.pem", directory / "server.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    token_file = directory / "destination-token"
    token_file.write_text(token)
    config = directory / "config.json"
    config.write_text(json.dumps({
        "database_file": str(directory / "broker-dsn"), "destination_token_file": str(token_file),
        "organization": "dank", "destination_origin": f"https://127.0.0.1:{server.server_port}",
        "ca_file": str(directory / "server.pem"),
    }))

    def invoke(operation, expected, import_path=None):
        arguments = [sys.executable, "integrations/orgworks/broker/credential_broker.py", str(config), str(operation)]
        if import_path:
            arguments.extend(["--operator-import", str(import_path)])
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=20)
        for secret in (token, issue_secret, replacement):
            assert secret not in result.stdout + result.stderr
        assert "{}" != result.stdout
        assert json.loads(result.stdout)["state"] == expected
        assert (result.returncode == 0) == (expected != "review_required")

    with psycopg.connect((directory / "gateway-dsn").read_text(), autocommit=True) as gateway:
        request_id, actor = (directory / "request-id").read_text().strip(), "00000000-0000-4000-8000-000000000001"

        def plan(action):
            operation = uuid4()
            gateway.execute("SELECT orgworks.plan_credential(%s,%s,%s,%s,%s)",
                            (actor, "dank", request_id, operation, action))
            return operation

        def envelope(operation, secret, prior):
            path = directory / (str(operation) + ".json")
            path.write_text(json.dumps({"operation": str(operation), "credential": secret, "prior_revoked": prior}))
            return path

        issue = plan("issue")
        invoke(issue, "awaiting_admin")
        invoke(issue, "review_required", envelope(issue, issue_secret, False))
        # A second plan cannot evade the outstanding issuance hold.
        try:
            plan("issue")
        except psycopg.errors.UniqueViolation:
            pass
        else:
            raise AssertionError("Duplicate issuance plan was accepted")
        invoke(issue, "confirmed")
        invoke(issue, "confirmed")
        rotation = plan("rotate")
        invoke(rotation, "confirmed", envelope(rotation, replacement, True))
        gateway.execute("SELECT orgworks.begin_offboarding(%s,%s,%s)", (actor, "dank", request_id))
        revoke = plan("revoke")
        invoke(revoke, "confirmed", envelope(revoke, None, True))
        assert effects == ["issue", "rotate", "revoke"]
        status = gateway.execute("SELECT orgworks.lifecycle_status(%s,%s,%s)",
                                 (actor, "dank", request_id)).fetchone()[0]
        assert all(action["state"] == "confirmed" for action in status["credential_actions"])
        assert issue_secret not in json.dumps(status) and replacement not in json.dumps(status)
    with psycopg.connect((directory / "broker-dsn").read_text(), autocommit=True) as broker:
        try:
            broker.execute("SELECT * FROM orgworks.credential_binding")
        except psycopg.errors.InsufficientPrivilege:
            pass
        else:
            raise AssertionError("Broker could read the underlying ledger table")
    server.shutdown()
    print("OrgWorks broker HTTPS delivery, ambiguous replay, rotation and scoped revocation passed")


if __name__ == "__main__":
    os.umask(0o077)
    run(Path(sys.argv[1]))
