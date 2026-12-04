"""Deliver the approved synthetic browser-worker credential to native MailFlow."""
import json
import sys
from pathlib import Path
from uuid import UUID

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integrations/orgworks/broker"))
from credential_broker import MailFlowMachine, read_private, run_mailflow

try:
    org, mail = map(Path, sys.argv[1:3])
    job = json.loads(read_private(org / "machine-broker-job"))
    payload = json.load(sys.stdin)
    binding = {"operation": job["id"], "request_id": job["request_id"], "mailbox": job["mailbox"],
               "target": payload["target"], "configuration": payload["configuration"]}
    envelope = mail / "synthetic-machine-import"
    with envelope.open("x") as handle:
        envelope.chmod(0o600)
        json.dump({"operation": job["id"], "credential": payload["credential"],
                   "prior_revoked": False}, handle)
    try:
        destination = MailFlowMachine("https://mailflow.orgworks.test:18445", payload["token"], mail / "tls.pem")
        dsn = read_private(org / "machine-broker-dsn").decode().strip()
        with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as connection:
            outcome = run_mailflow(connection, destination, UUID(job["id"]), "dank", binding, envelope)
        print(json.dumps(outcome))
    finally:
        envelope.unlink()
except Exception:
    sys.exit("Synthetic OrgWorks broker delivery did not confirm")
