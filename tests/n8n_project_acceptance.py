#!/usr/bin/env python3
"""Project-mode workflow updates against a disposable n8n container (#303).

Needs Docker and a SignatureGate checkout (SG_REPO). Creates and removes the
container sg-accept-n8n. Synthetic credentials only; no workflow is executed
except a local synthetic webhook.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import install_n8n_workflows as base  # noqa: E402

SG = Path(os.environ["SG_REPO"]).resolve()
NAME = "sg-accept-n8n"
IMAGE = os.environ.get("N8N_IMAGE", "n8nio/n8n:latest")
PROBE = "SyntheticProbe01"
DATABASE = "sg-accept-n8n-db"


def sh(*command, data=None, check=True):
    result = subprocess.run(command, input=data, capture_output=True, text=True)
    if check and result.returncode:
        raise SystemExit(f"{' '.join(command[:4])} failed: {result.stderr[-800:]} {result.stdout[-800:]}")
    return result.stdout


def expect(condition, label):
    if not condition:
        raise SystemExit(f"FAILED: {label}")
    print(f"PASS: {label}", flush=True)


def cli(*arguments, data=None):
    if data is not None:
        sh("docker", "exec", "-i", NAME, "sh", "-c", "cat > /tmp/in.json", data=data)
        arguments = (*arguments, "--input=/tmp/in.json")
    return sh("docker", "exec", NAME, "n8n", *arguments)


def webhook():
    """HTTP status class of the synthetic webhook as served by the running instance."""
    script = ("fetch('http://127.0.0.1:5678/webhook/synthetic-probe').then(r=>console.log(r.status))"
              ".catch(()=>console.log(0))")
    return int(sh("docker", "exec", NAME, "node", "-e", script).strip() or 0)


def settles(wanted, seconds=60):
    for _ in range(seconds):
        if (webhook() == 200) is wanted:
            return True
        time.sleep(1)
    return False


def installer(*arguments):
    result = subprocess.run([sys.executable, str(ROOT / "scripts/install_n8n_workflows.py"), *arguments,
                             "--container", NAME], capture_output=True, text=True)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise SystemExit(f"installer: {result.stderr[-800:]}")


def main():
    work = Path(tempfile.mkdtemp())
    project = work / "workflows"
    shutil.copytree(SG / "n8n/workflows", project)
    probe = {"id": PROBE, "name": "Synthetic - Probe", "active": False, "settings": {}, "connections": {},
             "nodes": [{"id": "1", "name": "Hook", "type": "n8n-nodes-base.webhook", "typeVersion": 2,
                        "position": [0, 0], "webhookId": "synthetic-probe",
                        "parameters": {"path": "synthetic-probe", "options": {}}}]}
    (project / "zz_probe.json").write_text(json.dumps(probe))
    exports = [json.loads(p.read_text()) for p in sorted(project.glob("*.json"))]

    sh("docker", "run", "-d", "--name", NAME, "-e", "N8N_ENCRYPTION_KEY=synthetic-only",
       "-e", "N8N_DIAGNOSTICS_ENABLED=false", IMAGE)
    for _ in range(120):
        if subprocess.run(["docker", "exec", NAME, "wget", "-qO-", "http://127.0.0.1:5678/healthz/readiness"],
                          capture_output=True).returncode == 0:
            break
        time.sleep(1)
    else:
        raise SystemExit("n8n did not become ready")
    print(f"N8N_VERSION={cli('--version').strip()}", flush=True)

    # The "installation": its own credential IDs and an older definition of one workflow.
    references = sorted({(kind, ref["name"]) for w in exports for n in w["nodes"]
                         for kind, ref in (n.get("credentials") or {}).items()})
    live_ids = {pair: f"live{index:012d}" for index, pair in enumerate(references)}
    cli("import:credentials", data=json.dumps(
        [{"id": live_ids[pair], "name": pair[1], "type": pair[0], "data": {}} for pair in references]))
    old_id = "s5EiVIoUS5FcdY7w"
    for workflow in json.loads(json.dumps(exports)):
        workflow["active"] = False
        for node in workflow["nodes"]:
            if node.get("credentials"):
                node["credentials"] = {k: {"id": live_ids[(k, v["name"])], "name": v["name"]}
                                       for k, v in node["credentials"].items()}
        if workflow["id"] == old_id:
            next(n for n in workflow["nodes"] if n["type"].endswith("respondToWebhook"))["name"] += " (old)"
            text = json.dumps(workflow["connections"])
            responder = next(n["name"] for n in workflow["nodes"] if n["type"].endswith("respondToWebhook"))
            workflow["connections"] = json.loads(text.replace(json.dumps(responder[:-6]), json.dumps(responder)))
        cli("import:workflow", data=json.dumps([workflow]))
    n8n = base.N8n(NAME)
    for wid in (PROBE, old_id):
        n8n.publish(wid)
    before = {wid: n8n.export(wid) for wid in (old_id, PROBE)}
    expect(all(base.published(w) for w in before.values()), "the installation has published workflows")
    expect(settles(True), "publishing takes effect in the running instance")

    n8n.unpublish(PROBE)
    expect(settles(False), "unpublishing takes effect in the running instance")
    n8n.publish(PROBE, before[PROBE]["activeVersionId"])
    expect(settles(True) and n8n.export(PROBE)["activeVersionId"] == before[PROBE]["activeVersionId"],
           "the previously published version can be published again")

    report = installer("plan", "--project-workflows", str(project))
    actions = {w["id"]: w["action"] for w in report["workflows"]}
    expect(report["ok"], f"plan is accepted: {[w['problems'] for w in report['workflows'] if w['problems']]}")
    changed = {wid for wid, action in actions.items() if action != "unchanged"}
    expect(changed == {old_id}, f"only the older workflow needs an update (got {actions})")

    private = work / "private"
    report = installer("install", "--project-workflows", str(project), "--state-dir", str(private),
                       "--backup-dir", str(private / "rollback"))
    expect(report["ok"], f"install succeeds: {report}")
    after = n8n.export(old_id)
    expect(base.published(after) and after["activeVersionId"] != before[old_id]["activeVersionId"],
           "the updated workflow is published again with the new version")
    expect({n["name"]: n.get("credentials") for n in after["nodes"] if n.get("credentials")}
           == {n["name"].replace(" (old)", ""): n.get("credentials") for n in before[old_id]["nodes"] if n.get("credentials")},
           "installed credential bindings are preserved")
    expect({n.get("webhookId") for n in after["nodes"]} == {n.get("webhookId") for n in before[old_id]["nodes"]},
           "webhook identities are preserved")
    others = [w["id"] for w in exports if w["id"] not in (old_id, PROBE)]
    expect(not any(base.published(n8n.export(wid)) for wid in others), "nothing unpublished became published")
    again = installer("install", "--project-workflows", str(project), "--state-dir", str(private),
                      "--backup-dir", str(private / "rollback"))
    expect(again["ok"] and all(w["action"] == "unchanged" for w in again["workflows"]), "a second run changes nothing")
    print("N8N_PROJECT_ACCEPTANCE=ok")
    coordinated(n8n, old_id, before[old_id], work)


def coordinated(n8n, old_id, older, work):
    """One sealed deployment of schema and workflows, with writers fenced and resumed automatically."""
    import deployment_component as dc
    import deployment_orchestrator as orchestrator

    sh("docker", "run", "-d", "--name", DATABASE, "-e", "POSTGRES_USER=signaturegate",
       "-e", "POSTGRES_DB=signaturegate", "-e", "POSTGRES_PASSWORD=synthetic-only", "postgres:16")
    for _ in range(60):
        if subprocess.run(["docker", "exec", DATABASE, "pg_isready", "-h", "127.0.0.1"], capture_output=True).returncode == 0:
            break
        time.sleep(1)
    sh("docker", "exec", "-i", DATABASE, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", "signaturegate",
       "-d", "signaturegate", data=sh("git", "-C", str(SG), "show", "v1.2.0:db/schema.sql"))

    # Put the older definition back and publish two SignatureGate workflows.
    older = {k: v for k, v in older.items() if k != "activeVersionId"}
    n8n.import_workflow(old_id, json.dumps(dict(older, active=False)).encode())
    listing = "0mAHXDGhAjdlllrO"
    for wid in (old_id, listing):
        n8n.publish(wid)
    served = {wid: n8n.export(wid)["activeVersionId"] for wid in (listing, PROBE)}

    deployment = work / "deploy"
    deployment.mkdir(mode=0o700)
    (deployment / "receipt.json").write_text('{"mode": "isolated-full-test"}\n')
    (deployment / "TEST_ENVIRONMENT").write_text("rootedops-full-test\n")
    (deployment / ".env").write_text("SIG_DB_NAME=signaturegate\nSIG_DB_USER=signaturegate\n")
    (work / "backup.json").write_text('{"ok": true, "synthetic": true}\n')
    repos = {"RootedOps": ROOT, "SignatureGate": SG}
    options = {"sg_container": DATABASE, "sg_n8n_container": NAME, "sg_maintenance_window": "synthetic-window",
               "sg_drain_seconds": 30}

    class Core(dc.DeploymentComponent):
        descriptor = dc.CoreComposeComponent.descriptor

        def preflight(self, ctx):
            return dc.ComponentResult(ok=True, status="verified")

        apply = verify = preflight

    coordinator = orchestrator.DeploymentOrchestrator(
        components=[Core(), dc.SignatureGateDbComponent(docker_cmd=["docker"]),
                    dc.SignatureGateWorkflowsComponent(docker_cmd=["docker"])],
        state_dir=work / "state", unrelated_services_probe=lambda: [NAME])
    document = coordinator.plan(
        mode="in-place-upgrade", deployment_dir=deployment, environment_id="ci", hostname_suffix="-test3", repos=repos,
        backup_receipt=work / "backup.json", db_identities={"signaturegate": "signaturegate"}, options=options,
        runtime_binding=dict(options))
    result = coordinator.apply(document, repos=repos, options=options)
    expect(result["ok"], f"the coordinated deployment applies: {result}")
    expect(coordinator.verify(document, repos=repos, options=options)["ok"], "the coordinated deployment verifies")
    expect(not (work / "state/signaturegate-fence.json").exists(), "writers were resumed")
    expect(n8n.export(listing)["activeVersionId"] == served[listing]
           and n8n.export(PROBE)["activeVersionId"] == served[PROBE], "unchanged workflows serve their recorded version")
    expect(base.published(n8n.export(old_id)), "the updated workflow is published")
    others = set(n8n.names()) - {old_id, listing, PROBE}
    expect(not any(base.published(n8n.export(wid)) for wid in others), "nothing else became published")
    expect(settles(True), "webhooks are served again")
    repeated = coordinator.apply(document, repos=repos, options=options)
    expect(repeated["ok"] and all(s["action"] == "skipped_verified" for s in repeated["stages"][1:]),
           f"repeating the apply changes nothing: {repeated}")
    print("SIGNATUREGATE_COORDINATED_WRITERS_ACCEPTANCE=ok")


if __name__ == "__main__":
    try:
        main()
    finally:
        subprocess.run(["docker", "rm", "-f", NAME, DATABASE], capture_output=True)
