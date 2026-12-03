"""Private OrgWorks credential delivery CLI. Output only sanitized state."""

import argparse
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
    envelope = json.loads(read_private(import_file))
    if (not isinstance(envelope, dict) or set(envelope) != {"operation", "credential", "prior_revoked"}
            or envelope["operation"] != str(operation)
            or type(envelope["prior_revoked"]) is not bool
            or envelope["prior_revoked"] != (job["action"] in ("rotate", "revoke"))
            or (job["action"] == "revoke" and envelope["credential"] is not None)
            or (job["action"] != "revoke" and
                (not isinstance(envelope["credential"], str) or not envelope["credential"]))):
        raise BrokerError("invalid_operator_import")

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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("operation", type=UUID)
    parser.add_argument("--operator-import", type=Path)
    args = parser.parse_args()
    try:
        config = json.loads(read_private(args.config))
        if (set(config) - {"database_file", "destination_token_file", "organization", "destination_origin", "ca_file"}
                or config["organization"] != "dank"):
            raise BrokerError("unsupported_broker_configuration")
        token = read_private(config["destination_token_file"]).decode().strip()
        if not token or not token.isascii() or any(char.isspace() for char in token):
            raise BrokerError("invalid_destination_token")
        destination = Destination(config["destination_origin"], token, config.get("ca_file"))
        dsn = read_private(config["database_file"]).decode().strip()
        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as connection:
            result = run(connection, destination, args.operation, config["organization"], args.operator_import)
        print(json.dumps({"operation": str(args.operation), "state": result}))
    except (BrokerError, OSError, ValueError, TypeError, KeyError, psycopg.Error):
        print(json.dumps({"operation": str(args.operation), "state": "review_required"}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
