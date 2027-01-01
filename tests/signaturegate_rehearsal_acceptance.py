#!/usr/bin/env python3
"""The protected-copy rehearsal against a synthetic v1.2.0 dump (#384). Needs Docker and SG_REPO."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SG = Path(os.environ["SG_REPO"]).resolve()
SOURCE = "sg-accept-source"
# The installed server version, already pulled by the database acceptance that runs first.
IMAGE = os.environ.get("SG_DB_IMAGE", "postgres:16")


def sh(*command, data=None):
    result = subprocess.run(command, capture_output=True, text=True, input=data)
    if result.returncode:
        raise SystemExit(f"{' '.join(command[:3])} exited {result.returncode}: {result.stderr[-800:]}")
    return result.stdout


def psql(sql):
    return sh("docker", "exec", "-i", SOURCE, "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
              "-U", "signaturegate", "-d", "signaturegate", data=sql).strip()


def expect(condition, label):
    if not condition:
        raise SystemExit(f"FAILED: {label}")
    print(f"PASS: {label}", flush=True)


def rehearse(dump, report, *extra):
    result = subprocess.run([sys.executable, str(ROOT / "scripts/signaturegate_rehearsal.py"), "--dump", str(dump),
                             "--sg-repo", str(SG), "--report", str(report),
                             "--image", IMAGE, *extra], capture_output=True, text=True)
    print(result.stdout[-1500:], result.stderr[-800:], flush=True)
    return result.returncode, json.loads(report.read_text()) if report.is_file() else None


def containers():
    return sh("docker", "ps", "-a", "--format", "{{.Names}}").split()


def main():
    work = Path(tempfile.mkdtemp())
    sh("docker", "run", "-d", "--name", SOURCE, "-e", "POSTGRES_USER=signaturegate", "-e", "POSTGRES_DB=signaturegate",
       "-e", "POSTGRES_PASSWORD=synthetic-only", IMAGE)
    for _ in range(60):
        if subprocess.run(["docker", "exec", SOURCE, "pg_isready", "-h", "127.0.0.1"], capture_output=True).returncode == 0:
            break
        time.sleep(1)
    psql(sh("git", "-C", str(SG), "show", "v1.2.0:db/schema.sql"))
    psql("CREATE ROLE synthetic_reader NOLOGIN; GRANT SELECT ON public.members TO synthetic_reader;"
         "CREATE TABLE public.local_keep(v text); INSERT INTO public.local_keep VALUES ('secret-row-value');")
    dump = work / "copy.dump"
    with dump.open("wb") as stream:
        subprocess.run(["docker", "exec", SOURCE, "pg_dump", "-Fc", "-U", "signaturegate", "-d", "signaturegate"],
                       check=True, stdout=stream)
    state = psql("SELECT count(*) FROM pg_proc;")
    before = set(containers())

    dump.chmod(0o644)
    code, report = rehearse(dump, work / "open.json")
    expect(code == 1 and report is None, "a dump readable by others is refused")
    dump.chmod(0o600)
    code, report = rehearse(dump, work / "plan.json")
    expect(code == 0 and report["plan"]["ok"] and not report["applied_to_copy"], "planning succeeds on the restored copy")
    expect(report["roles_recreated_without_login"] == ["synthetic_reader"], "referenced roles are recreated without login")
    expect(any(m["state"] in ("pending", "deferred") for m in report["plan"]["migrations"]), "pending work is listed")
    code, report = rehearse(dump, work / "apply.json", "--apply")
    expect(code == 0 and report["applied_to_copy"] and report["verify"]["ok"], "the copy migrates and verifies")
    expect("public.local_keep" not in report["row_count_changes"], "existing rows are preserved")
    expect("secret-row-value" not in (work / "apply.json").read_text(), "no row values appear in the report")
    expect((work / "apply.json").stat().st_mode & 0o777 == 0o600, "the report is private")
    (work / "bad.dump").write_bytes(b"not a dump")
    (work / "bad.dump").chmod(0o600)
    expect(rehearse(work / "bad.dump", work / "bad.json")[0] == 1, "an unreadable dump fails")
    expect(set(containers()) == before, "every throwaway container was removed")
    expect(psql("SELECT count(*) FROM pg_proc;") == state, "the source database is unchanged")
    print("SIGNATUREGATE_REHEARSAL_ACCEPTANCE=ok")


if __name__ == "__main__":
    try:
        main()
    finally:
        subprocess.run(["docker", "rm", "-f", SOURCE], capture_output=True)
