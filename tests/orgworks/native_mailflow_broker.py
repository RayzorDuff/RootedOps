"""Deliver the approved synthetic browser-worker credential to native MailFlow."""
import json
import subprocess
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
    # Record the explicit synthetic identity association as the fixture
    # owner. The broker login cannot create or change this association.
    assert org.parent == Path("/tmp") and org.name.startswith("orgworks-authentik.")
    assert (org / "appsmith.sock").is_socket()
    db = read_private(org / "machine-broker-db").decode().strip()
    target = payload["target"]
    issuer = "https://orgworks-fixture.invalid/issuer"
    query = """
        INSERT INTO orgworks.identity (issuer, subject, person)
        SELECT :'issuer', 'orgworks-recipient', person FROM orgworks.request
        WHERE organization = 'dank' AND email = 'browser@dankmushrooms.net'
            AND approved_at IS NOT NULL;
        INSERT INTO orgworks.mailflow_recipient
        VALUES ('dank', :'issuer', 'orgworks-recipient', :'provider', :'subject');
    """
    subprocess.run(["sudo", "-n", "docker", "exec", "-i", db, "psql", "-Xq",
                    "-d", "orgworks", "-U", "postgres", "-v", "ON_ERROR_STOP=1",
                    "-v", f"issuer={issuer}", "-v", f"provider={UUID(target['providerId'])}",
                    "-v", f"subject={target['subject']}"],
                   input=query, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    policy = {"issuer": issuer, "provider_id": target["providerId"],
              "configuration": payload["configuration"]}
    envelope = mail / "synthetic-machine-import"
    with envelope.open("x") as handle:
        envelope.chmod(0o600)
        json.dump({"operation": job["id"], "credential": payload["credential"],
                   "prior_revoked": False}, handle)
    try:
        destination = MailFlowMachine("https://mailflow.orgworks.test:18445", payload["token"], mail / "tls.pem")
        dsn = read_private(org / "machine-broker-dsn").decode().strip()
        with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as connection:
            outcome = run_mailflow(connection, destination, UUID(job["id"]), "dank", None, envelope, policy=policy)
        print(json.dumps(outcome))
    finally:
        envelope.unlink()
except Exception:
    sys.exit("Synthetic OrgWorks broker delivery did not confirm")
