"""Private OrgWorks credential delivery CLI. Output only sanitized state."""

import argparse
import hashlib
import json
import os
import ssl
import stat
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import UUID

import psycopg


class BrokerError(Exception):
    """A bounded, non-sensitive broker failure."""


def read_private(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or not 0 < info.st_size <= 16384):
            raise BrokerError("unsafe_private_file")
        data = source.read(16385)
    if not data or len(data) > 16384:
        raise BrokerError("unsafe_private_file")
    return data


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Destination:
    def __init__(self, origin, token, ca_file=None):
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path or url.query or url.fragment):
            raise BrokerError("invalid_destination_origin")
        self.origin = origin
        self.token = token
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)))

    def call(self, operation, payload=None):
        target = self.origin + "/v1/credential-operations/" + str(operation)
        request = Request(target, data=json.dumps(payload).encode() if payload is not None else None,
                          method="PUT" if payload is not None else "GET", headers={
                              "Authorization": "Bearer " + self.token,
                              "Content-Type": "application/json",
                              "Cache-Control": "no-store",
                          })
        try:
            with self.opener.open(request, timeout=5) as response:
                data = response.read(16385)
            if len(data) > 16384:
                raise ValueError
            return json.loads(data)
        except (OSError, ValueError):
            # Provider error bodies and exception messages can contain secrets.
            raise BrokerError("destination_unavailable") from None


class MailFlowMachine(Destination):
    BASE = "/api/machine/v1/managed-mailboxes"

    def __init__(self, origin, token, ca_file=None):
        super().__init__(origin, token, ca_file)
        if not token.startswith("mfam_"):
            raise BrokerError("invalid_machine_credential")

    def request(self, path, *, payload=None, operation=None):
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}
        if operation is not None:
            headers["Idempotency-Key"] = str(operation)
        request = Request(self.origin + self.BASE + path, headers=headers,
                          data=None if payload is None else json.dumps(payload).encode())
        try:
            with self.opener.open(request, timeout=5) as response:
                data = response.read(16385)
            if len(data) > 16384:
                raise ValueError
            result = json.loads(data)
            assignment = str(UUID(result["id"]))
            if result["status"] not in ("pending", "attached", "blocked", "revoked"):
                raise ValueError
            return assignment, result["email_address"], result["status"]
        except (OSError, ValueError, TypeError, KeyError):
            raise BrokerError("machine_operation_unavailable") from None

    def deliver(self, job, binding, credential):
        action = job["action"]
        if (binding["operation"] != job["id"] or binding["request_id"] != job["request_id"]
                or binding["mailbox"] != job["mailbox"]):
            raise BrokerError("machine_binding_conflict")
        configuration = binding.get("configuration", {})
        fields = {"name", "imap_host", "imap_port", "smtp_host", "smtp_port", "smtp_tls",
                  "auth_user", "smtp_auth_user"}
        if not isinstance(configuration, dict) or set(configuration) - fields:
            raise BrokerError("invalid_connection_configuration")
        if action == "issue":
            target = binding["target"]
            if set(target) not in ({"userId"}, {"inviteId"}, {"providerId", "subject"}):
                raise BrokerError("invalid_machine_target")
            path = ""
            payload = {"target": target, "configuration": {
                **configuration, "email_address": job["mailbox"], "auth_pass": credential}}
        else:
            assignment = str(UUID(binding["assignment_id"]))
            if self.request("/" + assignment)[:2] != (assignment, job["mailbox"]):
                raise BrokerError("unverified_assignment")
            path = "/" + assignment + "/" + action
            payload = ({"deleteCachedMail": True} if action == "revoke" else
                       {"configuration": {**configuration, "email_address": job["mailbox"],
                                          "auth_pass": credential}})
        assignment, mailbox, _ = self.request(path, payload=payload, operation=job["id"])
        current = self.request("/" + assignment)
        if mailbox != job["mailbox"] or current[:2] != (assignment, mailbox):
            raise BrokerError("unverified_assignment")
        if current[2] not in ({"revoked"} if action == "revoke" else {"pending", "attached"}):
            raise BrokerError("unverified_assignment_state")
        return assignment, current[2]


def verify_receipt(receipt, job):
    if not isinstance(receipt, dict) or receipt.get("operation") != job["id"]:
        raise BrokerError("invalid_destination_receipt")
    state = receipt.get("state")
    if state == "missing":
        return False
    if (state != "confirmed" or receipt.get("request_id") != job["request_id"]
            or receipt.get("organization") != job["organization"] or receipt.get("action") != job["action"]):
        raise BrokerError("unverified_destination_receipt")
    return True


def locked_action(connection, operation, organization):
    job = connection.execute("SELECT orgworks.broker_action(%s)", (operation,)).fetchone()[0]
    if job["organization"] != organization:
        raise BrokerError("credential_scope_mismatch")
    return job


def confirm(connection, operation, job):
    reference = None if job["action"] == "revoke" else operation
    result = connection.execute("SELECT orgworks.broker_confirm(%s, %s)", (operation, reference)).fetchone()[0]
    if result is not True:
        raise BrokerError("credential_receipt_conflict")


def operator_envelope(import_file, operation, job):
    envelope = json.loads(read_private(import_file))
    if (not isinstance(envelope, dict) or set(envelope) != {"operation", "credential", "prior_revoked"}
            or envelope["operation"] != str(operation)
            or type(envelope["prior_revoked"]) is not bool
            or envelope["prior_revoked"] != (job["action"] in ("rotate", "revoke"))
            or (job["action"] == "revoke" and envelope["credential"] is not None)
            or (job["action"] != "revoke" and
                (not isinstance(envelope["credential"], str) or not envelope["credential"]))):
        raise BrokerError("invalid_operator_import")
    return envelope


def run(connection, destination, operation, organization, import_file=None):
    job = locked_action(connection, operation, organization)
    if job["state"] == "confirmed":
        return "confirmed"
    receipt = destination.call(operation)
    if verify_receipt(receipt, job):
        with connection.transaction():
            locked_action(connection, operation, organization)
            confirm(connection, operation, job)
        return "confirmed"
    if job["state"] == "ambiguous":
        return "ambiguous"
    if import_file is None:
        return "awaiting_admin"

    # The protected import is an operator-confirmed capability for this exact
    # operation. The broker never invokes a provider password creation API.
    envelope = operator_envelope(import_file, operation, job)

    # Commit the attempt marker before the network call. After a crash or a
    # lost response, every later invocation is read-only reconciliation.
    if not connection.execute("SELECT orgworks.broker_begin(%s)", (operation,)).fetchone()[0]:
        return "ambiguous"
    with connection.transaction():
        job = locked_action(connection, operation, organization)
        if job["state"] == "confirmed":
            return "confirmed"
        receipt = destination.call(operation, {
            "operation": job["id"], "request_id": job["request_id"], "organization": job["organization"],
            "mailbox": job["mailbox"], "action": job["action"], "previous_reference": job["previous_reference"],
            "credential": envelope["credential"],
        })
        if not verify_receipt(receipt, job):
            return "ambiguous"
        confirm(connection, operation, job)
    return "confirmed"


def derive_mailflow_binding(connection, operation, job, policy, origin):
    if set(policy) != {"issuer", "provider_id", "configuration"}:
        raise BrokerError("invalid_mailflow_policy")
    provider_id = UUID(policy["provider_id"])
    route = connection.execute("SELECT orgworks.broker_mailflow_route(%s,%s,%s,%s)",
                               (operation, policy["issuer"], provider_id, origin)).fetchone()[0]
    return {"operation": job["id"], "request_id": job["request_id"], "mailbox": job["mailbox"],
            "configuration": {**policy["configuration"], "auth_user": job["mailbox"]}, **route}


def run_mailflow(connection, destination, operation, organization, binding, import_file, *, policy=None):
    job = locked_action(connection, operation, organization)
    if job["state"] == "confirmed":
        return {"state": "confirmed"}
    if import_file is None:
        return {"state": job["state"]}
    envelope = operator_envelope(import_file, operation, job)

    def derived_and_pinned(current):
        derived = derive_mailflow_binding(connection, operation, current, policy, destination.origin)
        intent = json.dumps({"origin": destination.origin, "binding": derived}, sort_keys=True,
                            separators=(",", ":"))
        digest = hashlib.sha256(intent.encode()).hexdigest()
        if not connection.execute("SELECT orgworks.broker_mailflow_pin(%s,%s,%s,%s)",
                                  (operation, digest, UUID(policy["provider_id"]), destination.origin)).fetchone()[0]:
            raise BrokerError("machine_binding_changed")
        return derived

    with connection.transaction():
        job = locked_action(connection, operation, organization)
        if job["state"] == "confirmed":
            return {"state": "confirmed"}
        if policy is not None:
            derived_and_pinned(job)
        connection.execute("SELECT orgworks.broker_begin(%s)", (operation,))
    with connection.transaction():
        job = locked_action(connection, operation, organization)
        if job["state"] == "confirmed":
            return {"state": "confirmed"}
        if job["state"] != "ambiguous":
            raise BrokerError("credential_receipt_conflict")
        # MailFlow persists a keyed fingerprint and receipt. Supplying the exact
        # protected import again may replay the same operation, but changed
        # intent conflicts and current status is checked before confirmation.
        if policy is not None:
            binding = derived_and_pinned(job)
        assignment, status = destination.deliver(job, binding, envelope["credential"])
        if policy is None:
            confirm(connection, operation, job)
        elif not connection.execute("SELECT orgworks.broker_mailflow_confirm(%s,%s)",
                                    (operation, UUID(assignment))).fetchone()[0]:
            raise BrokerError("credential_receipt_conflict")
        return {"state": "confirmed", "assignment": assignment, "assignment_state": status}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("operation", type=UUID)
    parser.add_argument("--operator-import", type=Path)
    args = parser.parse_args()
    try:
        config = json.loads(read_private(args.config))
        if (set(config) - {"database_file", "destination_token_file", "organization", "destination_origin", "ca_file", "mailflow_binding_file", "mailflow_policy_file"}
                or config["organization"] != "dank"):
            raise BrokerError("unsupported_broker_configuration")
        token = read_private(config["destination_token_file"]).decode().strip()
        if not token or not token.isascii() or any(char.isspace() for char in token):
            raise BrokerError("invalid_destination_token")
        binding_file = config.get("mailflow_binding_file")
        policy_file = config.get("mailflow_policy_file")
        if binding_file and policy_file:
            raise BrokerError("conflicting_mailflow_configuration")
        if binding_file or policy_file:
            destination = MailFlowMachine(config["destination_origin"], token, config.get("ca_file"))
            binding = json.loads(read_private(binding_file)) if binding_file else None
            policy = json.loads(read_private(policy_file)) if policy_file else None
            if policy_file and not isinstance(policy, dict):
                raise BrokerError("invalid_mailflow_policy")
        else:
            destination = Destination(config["destination_origin"], token, config.get("ca_file"))
        dsn = read_private(config["database_file"]).decode().strip()
        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as connection:
            if binding_file or policy_file:
                result = run_mailflow(connection, destination, args.operation, config["organization"],
                                      binding, args.operator_import, policy=policy)
            else:
                result = {"state": run(connection, destination, args.operation, config["organization"],
                                       args.operator_import)}
        print(json.dumps({"operation": str(args.operation), **result}))
    except (BrokerError, OSError, ValueError, TypeError, KeyError, psycopg.Error):
        print(json.dumps({"operation": str(args.operation), "state": "review_required"}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
