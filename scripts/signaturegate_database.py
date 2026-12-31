#!/usr/bin/env python3
"""SignatureGate database steps of the coordinated deployment (#384, SignatureGate #64).

Migration selection, state checks and SQL execution stay in the pinned
SignatureGate checkout: its scripts/upgrade_database.py is run and its report
read. This module adds only what the coordinated deployment owns: target
selection, the drain probe and the pre-upgrade database dump.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

REPORT_FORMAT = 'signaturegate-upgrade-report/1'
CONTAINER = 'signaturegate-postgres'
# Connections may stay pooled; no transaction may be in flight while the schema changes.
BUSY_SESSIONS = ("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                 "AND pid <> pg_backend_pid() AND backend_type = 'client backend' AND state <> 'idle';")
PSQL = 'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "$1" -c "$2"'
PG_DUMP = 'exec pg_dump -Fc -U "${POSTGRES_USER:-postgres}" -d "$1"'


class DatabaseStepError(RuntimeError):
    pass


def supports_reports(repo: Path) -> bool:
    """Whether the pinned checkout has the planning contract (SignatureGate #64)."""
    return (repo / 'db/operations/schema_contract.sql').is_file()


def _text(value) -> str:
    return value.decode('utf-8', errors='replace') if isinstance(value, bytes) else (value or '')


class Target:
    def __init__(self, repo: Path, *, database: str, container: str = CONTAINER, app_role: str | None = None,
                 docker_cmd: list[str] | None = None, runner=subprocess.run):
        self.repo = repo
        self.database = database
        self.container = container
        self.app_role = app_role
        self.docker_cmd = docker_cmd or ['sudo', 'docker']
        self.runner = runner

    def report(self, mode: str, *, source: str | None = None, extra: tuple[str, ...] = ()) -> dict:
        """Run the project runner once. A refusal is a report with blockers, not an exception."""
        command = [sys.executable, str(self.repo / 'scripts/upgrade_database.py'), '--json',
                   '--container', self.container, '--database', self.database]
        if mode != 'apply':
            command.append('--dry-run' if mode == 'plan' else '--verify')
        if source:
            command += ['--from', source]
        if self.app_role:
            command += ['--app-role', self.app_role]
        environment = dict(os.environ)
        if self.docker_cmd[0] != 'sudo':
            environment['SG_DOCKER_DIRECT'] = '1'
        result = self.runner(command + list(extra), capture_output=True, check=False, env=environment)
        try:
            report = json.loads(_text(result.stdout))
        except ValueError:
            raise DatabaseStepError(f'SignatureGate upgrade runner returned no report (exit {result.returncode}): '
                                    f'{_text(result.stderr).strip()[-500:]}') from None
        if report.get('format') != REPORT_FORMAT or bool(report.get('ok')) != (result.returncode == 0):
            raise DatabaseStepError('SignatureGate upgrade runner returned an unrecognized report')
        return report

    def busy_sessions(self) -> int:
        result = self.runner(self.docker_cmd + ['exec', self.container, 'sh', '-c', PSQL, '_', self.database,
                                                BUSY_SESSIONS], capture_output=True, check=False)
        value = _text(result.stdout).strip()
        if result.returncode != 0 or not value.isdigit():
            raise DatabaseStepError('Cannot prove that SignatureGate writers are drained')
        return int(value)

    def dump(self, directory: Path) -> Path:
        """A new custom-format dump that pg_restore can list. Earlier dumps are never replaced."""
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / f'signaturegate-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}.dump'
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            result = self.runner(self.docker_cmd + ['exec', self.container, 'sh', '-c', PG_DUMP, '_', self.database],
                                 stdout=stream, stderr=subprocess.PIPE, check=False)
        if result.returncode != 0 or not path.stat().st_size:
            raise DatabaseStepError(f'SignatureGate backup failed (exit {result.returncode})')
        with path.open('rb') as stream:
            listed = self.runner(self.docker_cmd + ['exec', '-i', self.container, 'pg_restore', '--list'],
                                 stdin=stream, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
        if listed.returncode != 0:
            raise DatabaseStepError('SignatureGate backup is not a readable PostgreSQL dump')
        return path


def waiting(report: dict) -> list[dict]:
    return [m for m in report.get('migrations', []) if m['state'] in ('pending', 'deferred')]


def review_drift(reviewed: dict, live: dict) -> str | None:
    """Why the live plan is not the reviewed one. Progress through the reviewed files is allowed."""
    for field in ('source_release', 'target_release', 'registry_sha256', 'database'):
        if field == 'source_release' and live.get('status') == 'current':
            continue
        if reviewed.get(field) != live.get(field):
            return f'{field} changed since the plan was reviewed'
    approved = {(m['id'], m['sha256'], m['check_sha256']) for m in waiting(reviewed)}
    extra = sorted(m['id'] for m in waiting(live) if (m['id'], m['sha256'], m['check_sha256']) not in approved)
    return f'unreviewed pending migrations: {", ".join(extra)}' if extra else None
