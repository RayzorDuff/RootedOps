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
SLOW = "SyntheticSlow001"
CUT = "SyntheticCut0001"
DB_IMAGE = os.environ.get("SG_DB_IMAGE", "postgres:16")
DATABASE = "sg-accept-n8n-db"
SCHEDULED = "SyntheticTimer01"
EXPECTED_VERSION = os.environ.get("N8N_EXPECTED_VERSION")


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


def webhook(path="synthetic-probe"):
    """HTTP status class of the synthetic webhook as served by the running instance."""
    script = (f"fetch('http://127.0.0.1:5678/webhook/{path}').then(r=>console.log(r.status))"
              ".catch(()=>console.log(0))")
    return int(sh("docker", "exec", NAME, "node", "-e", script).strip() or 0)


def settles(wanted, seconds=60, path="synthetic-probe"):
    for _ in range(seconds):
        if (webhook(path) == 200) is wanted:
            return True
        time.sleep(1)
    return False


def record(label, value):
    """Evidence line, also kept in the job summary."""
    print(f"{label}={value}", flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            summary.write(f"- `{label}={value}`\n")


def image_identity(label, image):
    sh("docker", "pull", "-q", image)
    identity = sh("docker", "image", "inspect", image, "--format", "{{.Id}} {{join .RepoDigests \",\"}}").strip()
    record(label, f"{image} id_and_digests={identity}")


def apply_publication(n8n, expected_served, label):
    """Make a CLI publication change effective, proving whether this version needs the restart."""
    if n8n.publication_needs_restart():
        time.sleep(5)
        status = webhook()
        record(f"WEBHOOK_STATUS_BEFORE_RESTART[{label}]", status)
        # Only a first publication is certain to be unserved: webhooks registered earlier
        # stay registered and answer again as soon as the database says published.
        if label == "publishing":
            expect(status != 200, f"without a restart the running instance does not serve it: {label}")
        n8n.restart()
    expect(settles(expected_served), f"{label} takes effect in the running instance")


def execution_count(workflow_id):
    script = ("const {DatabaseSync}=require('node:sqlite');"
              "const db=new DatabaseSync('/home/node/.n8n/database.sqlite',{readOnly:true});"
              "console.log(db.prepare('SELECT count(*) AS n FROM execution_entity WHERE workflowId=?')"
              ".get(process.argv[1]).n)")
    return int(sh("docker", "exec", NAME, "node", "-e", script, workflow_id).strip())


def schedules(n8n):
    """Whether a schedule trigger keeps firing after unpublishing, which decides if the fence must restart."""
    workflow = {"id": SCHEDULED, "name": "Synthetic - Schedule", "active": False, "settings": {},
                "nodes": [{"id": "1", "name": "Every", "type": "n8n-nodes-base.scheduleTrigger", "typeVersion": 1.2,
                           "position": [0, 0], "parameters": {
                               "rule": {"interval": [{"field": "seconds", "secondsInterval": 3}]}}},
                          {"id": "2", "name": "Nothing", "type": "n8n-nodes-base.noOp", "typeVersion": 1,
                           "position": [200, 0], "parameters": {}}],
                "connections": {"Every": {"main": [[{"node": "Nothing", "type": "main", "index": 0}]]}}}
    cli("import:workflow", data=json.dumps([workflow]))
    n8n.publish(SCHEDULED)
    if n8n.publication_needs_restart():
        n8n.restart()

    def runs_during(seconds=12):
        before = execution_count(SCHEDULED)
        time.sleep(seconds)
        return execution_count(SCHEDULED) - before

    time.sleep(5)
    expect(runs_during() > 0, "the schedule runs while published")
    n8n.unpublish(SCHEDULED)
    time.sleep(5)
    record("SCHEDULE_RUNS_IN_12S_AFTER_UNPUBLISH_WITHOUT_RESTART", runs_during())
    if n8n.publication_needs_restart():
        n8n.restart()
        time.sleep(5)
    expect(runs_during() == 0, "the schedule is stopped once unpublishing is applied")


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

    image_identity("N8N_IMAGE_IDENTITY", IMAGE)
    sh("docker", "run", "-d", "--name", NAME, "-e", "N8N_ENCRYPTION_KEY=synthetic-only",
       "-e", "N8N_DIAGNOSTICS_ENABLED=false", IMAGE)
    for _ in range(120):
        if subprocess.run(["docker", "exec", NAME, "wget", "-qO-", "http://127.0.0.1:5678/healthz/readiness"],
                          capture_output=True).returncode == 0:
            break
        time.sleep(1)
    else:
        raise SystemExit("n8n did not become ready")
    version = cli('--version').strip().splitlines()[-1]
    record("N8N_VERSION", version)
    expect(not EXPECTED_VERSION or version == EXPECTED_VERSION, f"the image reports version {EXPECTED_VERSION}")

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
    needs_restart = n8n.publication_needs_restart()
    record("N8N_PUBLICATION_NEEDS_RESTART", needs_restart)
    restart = ["--restart-n8n"] if needs_restart else []
    for wid in (PROBE, old_id):
        n8n.publish(wid)
    before = {wid: n8n.export(wid) for wid in (old_id, PROBE)}
    expect(all(base.published(w) for w in before.values()), "the installation has published workflows")
    apply_publication(n8n, True, "publishing")

    n8n.unpublish(PROBE)
    apply_publication(n8n, False, "unpublishing")
    n8n.publish(PROBE, before[PROBE]["activeVersionId"])
    apply_publication(n8n, True, "publishing the earlier version again")
    expect(n8n.export(PROBE)["activeVersionId"] == before[PROBE]["activeVersionId"],
           "the previously published version is the one published")

    schedules(n8n)

    if needs_restart:
        gated = installer("plan", "--project-workflows", str(project))
        expect(not gated["ok"] and gated["n8n_restart_required"], "a plan without restart permission says it is needed")
    report = installer("plan", "--project-workflows", str(project), *restart)
    actions = {w["id"]: w["action"] for w in report["workflows"]}
    expect(report["ok"], f"plan is accepted: {[w['problems'] for w in report['workflows'] if w['problems']]}")
    changed = {wid for wid, action in actions.items() if action != "unchanged"}
    expect(changed == {old_id}, f"only the older workflow needs an update (got {actions})")

    private = work / "private"
    installed_ids = set(n8n.names())
    if needs_restart:
        refused = installer("install", "--project-workflows", str(project), "--state-dir", str(private),
                            "--backup-dir", str(private / "rollback"))
        expect(not refused["ok"] and n8n.export(old_id)["activeVersionId"] == before[old_id]["activeVersionId"],
               "an update of a published workflow is refused before any change without restart permission")
    report = installer("install", "--project-workflows", str(project), "--state-dir", str(private),
                       "--backup-dir", str(private / "rollback"), *restart)
    expect(report["ok"], f"install succeeds: {report}")
    expect(bool(report.get("n8n_restarted")) is needs_restart, "n8n is restarted exactly when this version needs it")
    expect(set(n8n.names()) == installed_ids, "no workflow was added, removed or renumbered")
    expect(settles(True), "unrelated published workflows are served after the update")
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
                      "--backup-dir", str(private / "rollback"), *restart)
    expect(again["ok"] and all(w["action"] == "unchanged" for w in again["workflows"]), "a second run changes nothing")
    print("N8N_PROJECT_ACCEPTANCE=ok")
    coordinated(n8n, old_id, before[old_id], work, needs_restart)
    writer_fence(n8n, project, work, needs_restart)


def coordinated(n8n, old_id, older, work, needs_restart):
    """One sealed deployment of schema and workflows, with writers fenced and resumed automatically."""
    import deployment_component as dc
    import deployment_orchestrator as orchestrator

    image_identity("POSTGRES_IMAGE_IDENTITY", DB_IMAGE)
    sh("docker", "run", "-d", "--name", DATABASE, "-e", "POSTGRES_USER=signaturegate",
       "-e", "POSTGRES_DB=signaturegate", "-e", "POSTGRES_PASSWORD=synthetic-only", DB_IMAGE)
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
               "sg_drain_seconds": 30, "sg_n8n_restart": needs_restart}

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


def execution_statuses(workflow_id):
    script = ("const {DatabaseSync}=require('node:sqlite');"
              "const db=new DatabaseSync('/home/node/.n8n/database.sqlite',{readOnly:true});"
              "console.log(JSON.stringify(db.prepare('SELECT status FROM execution_entity WHERE workflowId=? ORDER BY id')"
              ".all(process.argv[1]).map(r=>r.status)))")
    return json.loads(sh("docker", "exec", NAME, "node", "-e", script, workflow_id).strip())


def publication():
    """Published version of every installed workflow, read in one query (each CLI export takes seconds)."""
    script = ("const {DatabaseSync}=require('node:sqlite');"
              "const db=new DatabaseSync('/home/node/.n8n/database.sqlite',{readOnly:true});"
              "console.log(JSON.stringify(Object.fromEntries(db.prepare('SELECT id,activeVersionId FROM workflow_entity')"
              ".all().map(r=>[r.id,r.activeVersionId||null]))))")
    return json.loads(sh("docker", "exec", NAME, "node", "-e", script).strip())


def writer_fence(n8n, project, work, needs_restart):
    """Draining, interruption and restoration against the running instance, with an execution in flight."""
    import signaturegate_fence as fencing

    slow = {"id": SLOW, "name": "Synthetic - Slow", "active": False, "settings": {},
            "nodes": [{"id": "1", "name": "Hook", "type": "n8n-nodes-base.webhook", "typeVersion": 2,
                       "position": [0, 0], "webhookId": "synthetic-slow",
                       "parameters": {"path": "synthetic-slow", "options": {}}},
                      {"id": "2", "name": "Hold", "type": "n8n-nodes-base.wait", "typeVersion": 1.1,
                       "position": [200, 0], "webhookId": "synthetic-slow-wait",
                       "parameters": {"amount": 150, "unit": "seconds"}}],
            "connections": {"Hook": {"main": [[{"node": "Hold", "type": "main", "index": 0}]]}}}
    drill = work / "drill"
    drill.mkdir()
    shutil.copy(project / "zz_probe.json", drill)
    (drill / "zz_slow.json").write_text(json.dumps(slow))
    cut = json.loads(json.dumps(slow).replace("synthetic-slow", "synthetic-cut").replace('"amount": 150', '"amount": 60'))
    cut.update(id=CUT, name="Synthetic - Cut off")
    (drill / "zz_cut.json").write_text(json.dumps(cut))
    cli("import:workflow", data=json.dumps([slow, cut]))
    n8n.publish(SLOW)
    n8n.publish(CUT)
    if needs_restart:
        n8n.restart()
    expect(settles(True) and settles(True, path="synthetic-slow"), "the synthetic writers are served")
    original = publication()
    expect(any(original.values()) and not all(original.values()), "the installation has both published and unpublished")

    def fence(state, **options):
        values = dict(container=DATABASE, database="signaturegate", n8n_container=NAME, workflows_dir=drill,
                      docker_cmd=["docker"], drain_seconds=300, n8n_restart=needs_restart)
        return fencing.Fence(work / state, **{**values, **options})

    def refused(action):
        try:
            action()
        except (fencing.FenceError, RuntimeError) as exc:
            print(f"refused: {str(exc)[:200]}", flush=True)
            return True
        return False

    if needs_restart:
        forbidden = fence("fence-forbidden", n8n_restart=False)
        expect(refused(lambda: forbidden.engage("synthetic")) and forbidden.record() is None
               and publication() == original, "without restart permission the fence changes nothing")

    def start_execution(workflow_id=SLOW, path="synthetic-slow"):
        expect(webhook(path) == 200, "a slow execution is started")
        for _ in range(20):
            if n8n.running_executions([workflow_id]):
                return
            time.sleep(1)
        raise SystemExit("FAILED: the slow execution is not visible as running")

    # Draining: a short timeout interrupts the fence; running it again finishes it.
    start_execution()
    interrupted = fence("fence", drain_seconds=2)
    expect(refused(lambda: interrupted.engage("synthetic")) and interrupted.record() is not None,
           "an execution in flight stops the fence, which stays recorded")
    recorded = interrupted.record()["workflows"]
    resumed = fence("fence")
    resumed.engage("synthetic")
    expect(resumed.record()["workflows"] == recorded, "the rerun keeps the first recorded publication state")
    expect(execution_statuses(SLOW)[-1] == "success", "the in-flight execution finished instead of being cut off")
    stopped = publication()
    expect(not any(stopped[w["id"]] for w in recorded), "the writers are unpublished")
    expect({k: v for k, v in stopped.items() if k not in (PROBE, SLOW, CUT)}
           == {k: v for k, v in original.items() if k not in (PROBE, SLOW, CUT)}, "no other workflow was touched")
    expect(settles(False) and settles(False, path="synthetic-slow"), "the running instance no longer serves them")
    expect(resumed.network_rejected(), "network database access is rejected")

    # n8n dies while fenced, and resumption is interrupted once.
    sh("docker", "kill", NAME)
    sh("docker", "start", NAME)
    n8n.restart()
    resumed.engage("synthetic")
    expect(settles(False), "the writers stay stopped after n8n crashes and restarts")
    real = base.N8n.publish

    def broken(*_args, **_kwargs):
        raise RuntimeError("synthetic interruption during publication")

    base.N8n.publish = broken
    try:
        expect(refused(resumed.release) and resumed.record() is not None, "an interrupted resumption stays recorded")
    finally:
        base.N8n.publish = real
    result = fencing.from_record(work / "fence").release()
    expect(result["hba_restored_exactly"], "database access rules are restored exactly")
    expect(publication() == original, "the original publication state and versions are restored")
    expect(settles(True) and settles(True, path="synthetic-slow"), "the running instance serves them again")

    # An execution cut off by a crash must not block the next fence.
    start_execution(CUT, "synthetic-cut")
    sh("docker", "kill", NAME)
    sh("docker", "start", NAME)
    n8n.restart()
    after_crash = fence("fence-after-crash")
    after_crash.engage("synthetic")
    record("EXECUTION_STATUS_AFTER_CRASH", execution_statuses(CUT)[-1])
    after_crash.release()
    expect(publication() == original and settles(True), "fencing works after a crash mid-execution")
    print("N8N_WRITER_FENCE_ACCEPTANCE=ok")


if __name__ == "__main__":
    try:
        main()
    finally:
        subprocess.run(["docker", "rm", "-f", NAME, DATABASE], capture_output=True)
