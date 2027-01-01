"""OrgWorks ledger and private broker against the real MailFlow machine API."""

import json
import os
import secrets
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import UUID, uuid4

import psycopg

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "integrations/orgworks/providers"))
from mailflow_capabilities import discover

BACKEND = "http://127.0.0.1:3000"
IDENTITY_ISSUER = "https://identity.fixture.invalid/orgworks"
MAILFLOW_ISSUER = "https://identity.fixture.invalid/mailflow"
SERVICES = ["mailbox", "mailbox_access", "collaboration", "activation", "identity", "credential_scope", "mailflow"]


class Proxy(BaseHTTPRequestHandler):
    """TLS in front of MailFlow. It can lose one response after delivery."""

    lose_next_mutation = False
    mutations = 0

    def log_message(self, *args):
        pass

    def forward(self):
        length = int(self.headers.get("Content-Length") or 0)
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() in ("authorization", "content-type", "idempotency-key", "accept")}
        headers.update({"X-Forwarded-Proto": "https", "X-Forwarded-For": "127.0.0.1"})
        request = urllib.request.Request(BACKEND + self.path, method=self.command, headers=headers,
                                         data=self.rfile.read(length) if length else None)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                status, body = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, body = error.code, error.read()
        if self.command == "POST":
            Proxy.mutations += 1
            if Proxy.lose_next_mutation:
                Proxy.lose_next_mutation = False
                assert status == 201, "the lost response must follow a committed mutation"
                self.close_connection = True
                return
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = forward


def run(directory, container, revision):
    password, first, changed, replacement = (secrets.token_urlsafe(24) for _ in range(4))
    private = [password, first, changed, replacement]

    def mailflow_admin(command, **values):
        environment = {**os.environ, "CONTRACT_INPUT": json.dumps({"command": command, **values})}
        result = subprocess.run(
            ["sudo", "-n", "--preserve-env=CONTRACT_INPUT", "docker", "exec", "-i", "-e", "CONTRACT_INPUT",
             container, "node", "--input-type=module", "-"],
            input=(ROOT / "tests/orgworks/mailflow_contract_fixture.mjs").read_text(),
            capture_output=True, text=True, env=environment, timeout=30)
        if result.returncode:
            sys.exit("MailFlow fixture command failed: " + command)
        line = next(x for x in result.stdout.splitlines() if x.startswith("CONTRACT "))
        answer = json.loads(line.removeprefix("CONTRACT "))
        private.append(answer["token"])
        return answer

    for attempt in range(60):
        try:
            urllib.request.urlopen(BACKEND + "/api/health", timeout=2).close()
            break
        except OSError:
            time.sleep(1)
    else:
        sys.exit("MailFlow did not become healthy")

    setup = mailflow_admin("setup", password=password, issuer=MAILFLOW_ISSUER, subject="mailflow-approved")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / "server.pem", directory / "server.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    Thread(target=server.serve_forever, daemon=True).start()
    origin = f"https://127.0.0.1:{server.server_port}"

    found = discover(origin, revision, "authentik", ca_file=str(directory / "server.pem"))
    assert found["external_machine_api"] == "reviewed_v1_requires_scoped_credential", found

    def save(name, value):
        path = directory / name
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        return str(path)

    config = save("config.json", {
        "organization": "dank", "destination_origin": origin, "ca_file": str(directory / "server.pem"),
        "database_file": str(directory / "broker-dsn"),
        "destination_token_file": save("machine-token", setup["token"]),
        "mailflow_policy_file": save("policy.json", {
            "issuer": IDENTITY_ISSUER, "provider_id": setup["provider"],
            # MailFlow rejects reserved ranges, so this is a public literal. Nothing
            # contacts it: the assignment stays pending and the namespace has no route.
            "configuration": {"name": "Organization mailbox", "imap_host": "93.184.216.34", "imap_port": 993,
                              "smtp_host": "93.184.216.34", "smtp_port": 587, "smtp_tls": "STARTTLS"},
        }),
    })

    ledger = psycopg.connect((directory / "ledger-dsn").read_text(), autocommit=True)
    gateway = psycopg.connect((directory / "gateway-dsn").read_text(), autocommit=True)
    mailflow = psycopg.connect((directory / "mailflow-dsn").read_text(), autocommit=True)
    actor = uuid4()
    ledger.execute("INSERT INTO orgworks.person VALUES (%s, 'Contract operator')", (actor,))
    ledger.execute("INSERT INTO orgworks.administrator VALUES ('dank', %s)", (actor,))

    def approved_request(address, subject, mailflow_subject):
        person = uuid4()
        ledger.execute("INSERT INTO orgworks.person VALUES (%s, 'Contract recipient')", (person,))
        ledger.execute("INSERT INTO orgworks.membership VALUES ('dank', %s, NULL)", (person,))
        ledger.execute("INSERT INTO orgworks.identity (issuer, subject, person) VALUES (%s,%s,%s)",
                       (IDENTITY_ISSUER, subject, person))
        ledger.execute("INSERT INTO orgworks.mailflow_recipient VALUES ('dank',%s,%s,%s,%s)",
                       (IDENTITY_ISSUER, subject, setup["provider"], mailflow_subject))
        request = gateway.execute("SELECT orgworks.submit(%s,'dank',%s,'Contract recipient',%s,%s,%s)",
                                  (actor, address, person, uuid4(), SERVICES)).fetchone()[0]
        gateway.execute("SELECT orgworks.approve(%s,%s)", (actor, request))
        # Earlier requests can surface human checkpoints, which carry no lease.
        while True:
            job = ledger.execute("SELECT request_id, name, lease FROM orgworks.claim()").fetchone()
            assert job, "the approved mailbox step was not claimable"
            if job[2] is not None:
                break
        assert job[:2] == (request, "mailbox"), job
        assert ledger.execute("SELECT orgworks.finish(%s,%s,%s,'completed',%s)", (*job, uuid4())).fetchone()[0]
        return request

    def plan(request, action):
        operation = uuid4()
        gateway.execute("SELECT orgworks.plan_credential(%s,'dank',%s,%s,%s)", (actor, request, operation, action))
        return operation

    def deliver(operation, credential, expected, *, prior=False):
        envelope = save(f"{operation}.json",
                        {"operation": str(operation), "credential": credential, "prior_revoked": prior})
        result = subprocess.run(
            [sys.executable, "integrations/orgworks/broker/credential_broker.py", config, str(operation),
             "--operator-import", envelope], capture_output=True, text=True, timeout=30, cwd=ROOT)
        assert not any(secret in result.stdout + result.stderr for secret in private), "secret in broker output"
        answer = json.loads(result.stdout)
        assert answer["state"] == expected, answer
        assert (result.returncode == 0) == (expected == "confirmed")
        return answer

    def ledger_state(operation):
        return ledger.execute("SELECT state FROM orgworks.credential_action WHERE id=%s", (operation,)).fetchone()[0]

    def assignments():
        return mailflow.execute("SELECT id, email_address, subject, state, configuration FROM managed_mailboxes").fetchall()

    request = approved_request("contract@dankmushrooms.net", "person-approved", "mailflow-approved")
    outside = approved_request("outside@dankmushrooms.net", "person-outside", "mailflow-outside")

    # MailFlow commits the assignment, but the response never arrives.
    issue = plan(request, "issue")
    Proxy.lose_next_mutation = True
    deliver(issue, first, "review_required")
    assert Proxy.mutations == 1 and not Proxy.lose_next_mutation
    assert ledger_state(issue) == "ambiguous" and len(assignments()) == 1
    # The same operation with another credential is a conflict, not a second mutation.
    deliver(issue, changed, "review_required")
    assert ledger_state(issue) == "ambiguous" and len(assignments()) == 1
    # Repeating the exact import reconciles the original assignment.
    delivered = deliver(issue, first, "confirmed")
    (assignment, address, subject, state, stored), = assignments()
    assert (str(assignment), delivered["assignment_state"]) == (delivered["assignment"], "pending")
    assert (address, subject, state) == ("contract@dankmushrooms.net", "mailflow-approved", "active")
    assert stored["auth_pass"].startswith("enc:") and first not in json.dumps(stored)
    settled = Proxy.mutations
    deliver(issue, first, "confirmed")
    assert Proxy.mutations == settled, "a confirmed operation was sent again"

    # MailFlow refuses a recipient the administrator did not grant.
    denied = plan(outside, "issue")
    deliver(denied, changed, "review_required")
    assert ledger_state(denied) == "ambiguous" and len(assignments()) == 1

    # Replacing the machine credential stops the old one and keeps the grants.
    rotation = plan(request, "rotate")
    token = mailflow_admin("replace", client=setup["client"])["token"]
    deliver(rotation, replacement, "review_required", prior=True)
    assert assignments()[0][4] == stored, "a revoked machine credential changed an assignment"
    save("machine-token", token)
    assert deliver(rotation, replacement, "confirmed", prior=True)["assignment"] == str(assignment)
    rotated = assignments()[0][4]
    assert rotated["auth_pass"] != stored["auth_pass"] and replacement not in json.dumps(rotated)

    gateway.execute("SELECT orgworks.begin_offboarding(%s,'dank',%s)", (actor, request))
    try:
        plan(request, "rotate")
    except psycopg.errors.RaiseException:
        pass
    else:
        raise AssertionError("an offboarded member could receive a credential")
    revoke = plan(request, "revoke")
    assert deliver(revoke, None, "confirmed", prior=True)["assignment_state"] == "revoked"
    assert assignments()[0][3:] == ("revoked", None), "stored connection settings remain"

    receipts = mailflow.execute("SELECT request_id, response::text FROM admin_machine_requests").fetchall()
    assert {UUID(row[0]) for row in receipts} == {issue, rotation, revoke}
    records = json.dumps([receipts, *(ledger.execute(
        f"SELECT coalesce(jsonb_agg(to_jsonb(t)), '[]') FROM orgworks.{table} t").fetchone()[0]
        for table in ("credential_action", "credential_binding", "mailflow_delivery", "audit", "offboarding"))])
    assert not any(secret in records for secret in private), "secret in a receipt or the ledger"
    save("secrets", "\n".join(private) + "\n")
    server.shutdown()
    print("OrgWorks broker and MailFlow machine API contract passed: lost response, replay, conflicting replay, "
          "ungranted recipient, credential replacement, rotation, offboarding and revocation")


if __name__ == "__main__":
    os.umask(0o077)
    run(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
