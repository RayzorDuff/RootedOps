#!/usr/bin/env python3
"""Coordinated SignatureGate deployment on a disposable PostgreSQL container (#384).

Drives the real orchestrator, core-compose and signaturegate-db components and the
pinned SignatureGate runner. Needs Docker and a full-history SignatureGate checkout
(SG_REPO). Creates and removes containers prefixed sg-accept-. Synthetic data only.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import deployment_component as dc  # noqa: E402
import deployment_orchestrator as orchestrator  # noqa: E402

SG = Path(os.environ["SG_REPO"]).resolve()
TARGET, OTHER, NETWORK = "sg-accept-db", "sg-accept-unrelated", "sg-accept-net"
DOCKER = ["docker"]


def sh(*command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs).stdout


def psql(sql, database="signaturegate"):
    return sh("docker", "exec", "-i", TARGET, "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
              "-U", "signaturegate", "-d", database, input=sql).strip()


def start(name):
    sh("docker", "run", "-d", "--name", name, "--network", NETWORK, "-e", "POSTGRES_USER=signaturegate", "-e", "POSTGRES_DB=signaturegate",
       "-e", "POSTGRES_PASSWORD=synthetic-only", os.environ.get("SG_DB_IMAGE", "postgres:16"))
    for _ in range(60):
        probe = subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "signaturegate"],
                               capture_output=True)
        if probe.returncode == 0:
            return
        time.sleep(1)
    raise SystemExit(f"{name} did not become ready")


def running():
    return [n for n in sh("docker", "ps", "--format", "{{.Names}}").split() if n != TARGET]


def client(*extra, sql="SELECT 1"):
    """An application: another container logging in to the database over the network."""
    return ["docker", "exec", *extra, "-e", "PGPASSWORD=synthetic-only", "-e", "PGCONNECT_TIMEOUT=5", OTHER,
            "psql", "-X", "-w", "-h", TARGET, "-U", "signaturegate", "-d", "signaturegate", "-Atc", sql]


def connects():
    return subprocess.run(client(), capture_output=True).returncode == 0


def expect(condition, label):
    if not condition:
        raise SystemExit(f"FAILED: {label}")
    print(f"PASS: {label}", flush=True)


def refused(action, category):
    try:
        action()
    except orchestrator.OrchestratorError as exc:
        return category in f"{exc.category} {exc}"
    return False


def cli(work, deployment, backup, repos):
    """The operator's own commands: deploy-plan, deploy-apply, deploy-verify for one selected component."""
    psql("DROP DATABASE signaturegate WITH (FORCE); CREATE DATABASE signaturegate;", "postgres")
    psql(sh("git", "-C", str(SG), "show", "v1.2.0:db/schema.sql"))
    recovery = [sys.executable, str(ROOT / "scripts/host_recovery.py")]
    state = deployment / "deployment-state"
    sh(*recovery, "deploy-plan", "--mode", "in-place-upgrade", "--deployment", str(deployment),
       "--environment-id", "ci", "--backup-receipt", str(backup), "--only-component", "signaturegate-db",
       "--sg-container", TARGET, "--sg-maintenance-window", "synthetic-window", "--sg-n8n-container", "none",
       *[part for name, path in repos.items() for part in ("--repo", f"{name}={path}")])
    document = json.loads((state / "deployment-plan.json").read_text())
    expect(document["selection"]["included"] == ["core-compose", "signaturegate-db"]
           and "mushroomprocess-db" in document["selection"]["excluded"], "the sealed plan records the selection")
    for action in ("deploy-apply", "deploy-verify"):
        result = json.loads(sh(*recovery, action, str(state / "deployment-plan.json")))
        expect(result["ok"], f"{action} succeeds from the command line")


def main():
    work = Path(tempfile.mkdtemp())
    deployment = work / "deploy"
    deployment.mkdir(mode=0o700)
    (deployment / "receipt.json").write_text('{"mode": "isolated-full-test"}\n')
    (deployment / "TEST_ENVIRONMENT").write_text("rootedops-full-test\n")
    (deployment / ".env").write_text("SIG_DB_NAME=signaturegate\nSIG_DB_USER=signaturegate\nSIG_DB_PASSWORD=synthetic-only\n")
    backup = work / "backup-receipt.json"
    backup.write_text('{"ok": true, "synthetic": true}\n')
    repos = {"RootedOps": ROOT, "SignatureGate": SG}

    class BootstrappedCore(dc.DeploymentComponent):
        """Stands in for a fresh host's core stack, which host recovery tests cover."""

        descriptor = dc.CoreComposeComponent.descriptor

        def preflight(self, ctx):
            return dc.ComponentResult(ok=True, status="verified")

        apply = verify = preflight

    def coordinator(state):
        core = BootstrappedCore() if state.startswith("fresh") else dc.CoreComposeComponent()
        components = [core, dc.SignatureGateDbComponent(docker_cmd=DOCKER)]
        return orchestrator.DeploymentOrchestrator(
            components=components, state_dir=work / state, unrelated_services_probe=running)

    def plan(state, mode="in-place-upgrade", **options):
        options.setdefault("sg_container", TARGET)
        options.setdefault("sg_n8n_container", "none")
        options.setdefault("sg_drain_seconds", 20)
        return coordinator(state).plan(
            mode=mode, deployment_dir=deployment, environment_id="ci", hostname_suffix="-test3", repos=repos,
            backup_receipt=backup if mode == "in-place-upgrade" else None,
            db_identities={"signaturegate": "signaturegate"}, options=options,
            runtime_binding={"sg_container": TARGET, **options}), options

    sh("docker", "network", "create", NETWORK)
    start(TARGET)
    start(OTHER)

    # Fresh installation on an empty database, then a second plan finds nothing to do.
    document, options = plan("fresh", mode="fresh-install")
    result = coordinator("fresh").apply(document, repos=repos, options=options)
    expect(result["ok"] and coordinator("fresh").verify(document, repos=repos, options=options)["ok"],
           "fresh installation applies and verifies")
    again, _ = plan("fresh-again", mode="fresh-install")
    expect(again["stages"][-1]["preflight"]["changes"] == [], "a current database plans no change")

    # A populated v1.2.0 database, upgraded through the archived transitions.
    psql("DROP DATABASE signaturegate WITH (FORCE); CREATE DATABASE signaturegate;", "postgres")
    psql(sh("git", "-C", str(SG), "show", "v1.2.0:db/schema.sql"))
    psql("CREATE TABLE public.local_keep(v text); INSERT INTO public.local_keep VALUES ('preserved');")
    expect(refused(lambda: plan("unfenced"), "--sg-maintenance-window"), "pending schema is reported and needs a window")
    document, options = plan("upgrade", sg_maintenance_window="synthetic-window")
    stage = document["stages"][-1]["preflight"]
    expect(stage["status"] == "needs_forward_migration" and stage["changes"], "a function-only upgrade is planned")

    # An application with an open transaction over the network delays the upgrade; nothing is migrated.
    hba = psql("SELECT pg_read_file(current_setting('hba_file'));")
    expect(connects(), "an application connects over the network before the window")
    holder = subprocess.Popen(["docker", "exec", "-i", "-e", "PGPASSWORD=synthetic-only", OTHER, "psql", "-X", "-q",
                               "-w", "-h", TARGET, "-U", "signaturegate", "-d", "signaturegate"],
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
    holder.stdin.write("BEGIN;\nSELECT 1;\n")
    holder.stdin.flush()
    time.sleep(3)
    expect(refused(lambda: coordinator("upgrade").apply(document, repos=repos, options=options), "in flight"),
           "apply refuses while an application transaction stays open")
    expect(not connects(), "new application connections are rejected, with the writers left fenced")
    sh("docker", "restart", TARGET)
    time.sleep(5)
    expect(not connects(), "the fence survives a database restart")
    holder.stdin.close()
    holder.wait(timeout=30)
    result = coordinator("upgrade").apply(document, repos=repos, options=options)
    expect(result["ok"], "the interrupted plan resumes and applies")
    expect(connects(), "applications connect again after verification")
    expect(psql("SELECT pg_read_file(current_setting('hba_file'));") == hba, "pg_hba.conf is restored exactly")
    expect(coordinator("upgrade").verify(document, repos=repos, options=options)["ok"], "independent verification passes")
    expect(psql("SELECT v FROM public.local_keep;") == "preserved", "local data is preserved")
    dumps = list((work / "upgrade/signaturegate-backups").glob("*.dump"))
    expect(len(dumps) == 1 and dumps[0].stat().st_size > 0, "one verified pre-upgrade dump exists")
    repeated = coordinator("upgrade").apply(document, repos=repos, options=options)
    expect(repeated["stages"][-1]["action"] == "skipped_verified", "repeating the apply changes nothing")

    cli(work, deployment, backup, repos)

    # An installation that host_recovery.py did not prepare: no receipt, containers identified read-only.
    (deployment / "receipt.json").rename(work / "receipt.aside")
    observed = dict(sg_container=TARGET, sg_n8n_container="none", existing_installation=True)
    existing = orchestrator.DeploymentOrchestrator(
        components=[dc.CoreComposeComponent(docker_cmd=DOCKER), dc.SignatureGateDbComponent(docker_cmd=DOCKER)],
        state_dir=work / "existing", unrelated_services_probe=running)
    adopted = existing.plan(
        mode="in-place-upgrade", deployment_dir=deployment, environment_id="ci", hostname_suffix="", repos=repos,
        backup_receipt=backup, db_identities={"signaturegate": "signaturegate"}, options=observed,
        runtime_binding=dict(observed))
    expect(existing.apply(adopted, repos=repos, options=observed)["ok"], "an installation without a receipt applies")
    expect(existing.verify(adopted, repos=repos, options=observed)["ok"], "and verifies")
    expect(not (deployment / "receipt.json").exists(), "no receipt was invented")
    (work / "receipt.aside").rename(deployment / "receipt.json")

    # Refusals: an edited plan, an unknown schema and the wrong database.
    tampered = json.loads(json.dumps(document))
    tampered["stages"][-1]["preflight"]["changes"] = []
    expect(refused(lambda: coordinator("upgrade").apply(tampered, repos=repos, options=options), "plan_tampered"),
           "an edited plan is refused")
    psql("ALTER TABLE public.members DROP COLUMN created_at CASCADE;")
    expect(refused(lambda: plan("drift", sg_maintenance_window="synthetic-window"), "column public.members.created_at"),
           "an unknown schema is refused and the missing object named")
    psql("DROP DATABASE signaturegate WITH (FORCE); CREATE DATABASE signaturegate;", "postgres")
    psql("CREATE TABLE public.something_else(v int);")
    expect(refused(lambda: plan("foreign", sg_maintenance_window="synthetic-window"), "signaturegate-db"),
           "a database that is not SignatureGate is refused")
    expect(OTHER in running(), "the unrelated container was preserved")
    print("SIGNATUREGATE_DEPLOYMENT_ACCEPTANCE=ok")


if __name__ == "__main__":
    try:
        main()
    finally:
        subprocess.run(["docker", "rm", "-f", TARGET, OTHER], capture_output=True)
        subprocess.run(["docker", "network", "rm", NETWORK], capture_output=True)
