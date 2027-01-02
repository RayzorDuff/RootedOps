#!/usr/bin/env python3
"""Stop and resume SignatureGate writers around a schema change (#384).

Fence, in order: unpublish the published SignatureGate n8n workflows, wait for
their executions, then reject every network connection to the SignatureGate
database with a marked pg_hba.conf rule, let open transactions finish and end the
remaining sessions. The rule covers every client (Appsmith, n8n, NocoDB) whatever
its login, survives a restart, and leaves the local socket the upgrade uses.
Resume removes the rule and publishes exactly the recorded workflow versions.

n8n before 3 (production is 2.16.1) needs a restart to apply publication changes:
a republished workflow is not served until then, and schedules and other triggers
are not assumed stopped by unpublishing alone. So there the container is restarted
after unpublishing and again after publishing. That needs explicit permission;
without it nothing is changed.

The record in the deployment state directory is written before anything changes.

  signaturegate_fence.py status  --state-dir DIR
  signaturegate_fence.py release --state-dir DIR   operator-approved resumption
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_n8n_workflows as n8n_cli  # noqa: E402
import n8n_project_workflows as project  # noqa: E402
import signaturegate_database as sg  # noqa: E402

RECORD = 'signaturegate-fence.json'
BEGIN = '# BEGIN rootedops-writer-fence'
END = '# END rootedops-writer-fence'
NETWORK_SESSIONS = ("SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' "
                    "AND client_addr IS NOT NULL;")
END_SESSIONS = ("SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE backend_type = 'client backend' "
                "AND client_addr IS NOT NULL AND pid <> pg_backend_pid();")
# Loopback and the container's own network address, which other containers use.
PROBE = ('for host in 127.0.0.1 "$(hostname -i | cut -d" " -f1)"; do '
         'PGCONNECT_TIMEOUT=5 psql -X -w -h "$host" -U "${POSTGRES_USER:-postgres}" -d "$1" -Atc "SELECT 1" 2>&1; done; true')


class FenceError(RuntimeError):
    pass


def _text(value) -> str:
    return value.decode('utf-8', errors='replace') if isinstance(value, bytes) else (value or '')


class Fence:
    def __init__(self, state_dir: Path, *, container: str, database: str, n8n_container: str | None,
                 workflows_dir: Path | None, mapping: str | None = None, docker_cmd: list[str] | None = None,
                 runner=subprocess.run, drain_seconds: float = 120, sleep=time.sleep, n8n_restart: bool = False):
        self.path = Path(state_dir) / RECORD
        self.container = container
        self.database = database
        self.n8n_container = n8n_container if n8n_container not in (None, '', 'none') else None
        self.workflows_dir = workflows_dir
        self.mapping = mapping
        self.docker_cmd = docker_cmd or ['sudo', 'docker']
        self.runner = runner
        self.drain_seconds = drain_seconds
        self.sleep = sleep
        self.n8n_restart = n8n_restart

    # --- plumbing
    def record(self) -> dict | None:
        return json.loads(self.path.read_text()) if self.path.is_file() else None

    def _save(self, value: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(value, indent=2) + '\n')
        temporary.chmod(0o600)
        temporary.replace(self.path)

    def _exec(self, arguments: list[str], data: bytes | None = None, *, user: str | None = None):
        command = self.docker_cmd + ['exec'] + (['-i'] if data is not None else []) + (['-u', user] if user else [])
        result = self.runner(command + [self.container, *arguments], input=data, capture_output=True, check=False)
        if result.returncode:
            raise FenceError(f'{arguments[0]} failed in {self.container}: {_text(result.stderr).strip()[-300:]}')
        return result.stdout

    def _sql(self, statement: str) -> str:
        return _text(self._exec(['sh', '-c', sg.PSQL, '_', self.database, statement])).strip()

    def _hba(self, path: str) -> str:
        return _text(self._exec(['cat', path], user='postgres'))

    def _write_hba(self, path: str, content: str) -> None:
        self._exec(['sh', '-c', 'cp -p "$1" "$1.rootedops" && cat > "$1.rootedops" && mv "$1.rootedops" "$1"',
                    '_', path], content.encode(), user='postgres')
        if self._sql('SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL;') != '0':
            raise FenceError(f'PostgreSQL reports an error in {path}; it was not reloaded')
        self._sql('SELECT pg_reload_conf();')

    def network_rejected(self) -> bool:
        lines = _text(self._exec(['sh', '-c', PROBE, '_', self.database])).splitlines()
        return len(lines) >= 2 and all('pg_hba.conf rejects connection' in line for line in lines)

    def _wait(self, ready, problem: str) -> None:
        deadline = time.monotonic() + self.drain_seconds
        while not ready():
            if time.monotonic() >= deadline:
                raise FenceError(problem)
            self.sleep(1)

    def n8n(self):
        sudo = self.docker_cmd[0] == 'sudo'
        return n8n_cli.N8n(self.n8n_container, run=self.runner, sudo_docker=sudo)

    def published_workflows(self) -> list[dict]:
        """Installed SignatureGate workflows that are published now, with the served version."""
        if not self.n8n_container:
            return []
        report, _ = project.plan(self.workflows_dir, self.n8n(), mapping_path=self.mapping)
        unknown = [w for w in report['workflows'] if w['action'] in ('unknown', 'conflict')]
        if report.get('n8n_version') is None or unknown:
            raise FenceError('Cannot determine which SignatureGate workflows are published: '
                             + '; '.join(p for w in unknown for p in w['problems']))
        return [{'id': w['id'], 'version': w.get('published_version')}
                for w in report['workflows'] if w.get('published')]

    def inspect(self) -> dict:
        """Read-only facts for the plan."""
        record = self.record()
        published = [w['id'] for w in self.published_workflows()]
        return {'fenced': record is not None, 'published_workflows': published,
                'n8n_restart_required': bool(published) and self.n8n().publication_needs_restart(),
                'network_sessions': int(self._sql(NETWORK_SESSIONS))}

    # --- operations
    def engage(self, reference: str) -> dict:
        """Idempotent: an interrupted or repeated call keeps the first recorded publication state."""
        record = self.record()
        if record is None:
            hba = self._sql('SHOW hba_file;')
            original = self._hba(hba)
            if BEGIN in original:
                raise FenceError(f'{hba} already has a fence rule but no record exists; inspect before proceeding')
            workflows = self.published_workflows()
            if workflows and not self.n8n_restart and self.n8n().publication_needs_restart():
                raise FenceError(project.RESTART_NEEDED)
            record = {'reference': reference, 'engaged_utc': datetime.now(timezone.utc).isoformat(),
                      'container': self.container, 'database': self.database, 'hba_file': hba,
                      'hba_sha256': hashlib.sha256(original.encode()).hexdigest(),
                      'n8n_container': self.n8n_container, 'workflows': workflows,
                      'n8n_restart': self.n8n_restart,
                      'workflows_dir': str(self.workflows_dir), 'mapping': self.mapping,
                      'docker_cmd': self.docker_cmd}
            self._save(record)
        ids = [w['id'] for w in record['workflows']]
        if ids:
            client = self.n8n()
            stopped = n8n_cli.publish(ids, client, unpublish=True)
            if not stopped['ok']:
                raise FenceError('SignatureGate workflows could not be unpublished')
            self._wait(lambda: not client.running_executions(ids),
                       'SignatureGate workflow executions are still running; writers stay fenced')
            if client.publication_needs_restart():
                # Drops timers and triggers still held in memory; anything they started finishes first.
                client.restart()
                self._wait(lambda: not client.running_executions(ids),
                           'SignatureGate workflow executions are still running; writers stay fenced')
        content = self._hba(record['hba_file'])
        if BEGIN not in content:
            self._write_hba(record['hba_file'], f'{BEGIN}\nhost all all all reject\n{END}\n' + content)
        self._wait(self.network_rejected, 'The database still accepts network connections')
        busy = sg.Target(Path('.'), database=self.database, container=self.container,
                         docker_cmd=self.docker_cmd, runner=self.runner)
        self._wait(lambda: busy.busy_sessions() == 0, 'A transaction is still in flight; writers stay fenced')
        self._sql(END_SESSIONS)
        self._wait(lambda: self._sql(NETWORK_SESSIONS) == '0', 'Network sessions remain; writers stay fenced')
        return {'fenced': True, 'reference': record['reference'], 'unpublished': ids, 'network_rejected': True}

    def release(self, *, updated: tuple[str, ...] = ()) -> dict:
        """Open the database, then publish what was published. `updated` workflows publish their new version."""
        record = self.record()
        if record is None:
            return {'fenced': False, 'republished': []}
        content = self._hba(record['hba_file'])
        if BEGIN in content:
            head, _, rest = content.partition(BEGIN + '\n')
            content = head + rest.partition(END + '\n')[2]
            self._write_hba(record['hba_file'], content)
        self._wait(lambda: not self.network_rejected(), 'The database still rejects network connections')
        ids = [w['id'] for w in record['workflows']]
        if ids:
            versions = {w['id']: w['version'] for w in record['workflows'] if w['id'] not in updated}
            client = self.n8n()
            done = n8n_cli.publish(ids, client, versions=versions)
            wrong = [wid for wid, version in versions.items()
                     if version and (client.export(wid) or {}).get('activeVersionId') != version]
            if not done['ok'] or wrong:
                raise FenceError('Recorded workflows were not all published again; run release again')
            if client.publication_needs_restart():
                if not record.get('n8n_restart'):
                    raise FenceError(project.RESTART_NEEDED)
                client.restart()
        result = {'fenced': False, 'republished': ids,
                  'hba_restored_exactly': hashlib.sha256(content.encode()).hexdigest() == record['hba_sha256']}
        self.path.replace(self.path.with_name(f'signaturegate-fence-released-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}.json'))
        return result


def from_record(state_dir: Path, **overrides) -> Fence:
    record = json.loads((Path(state_dir) / RECORD).read_text())
    options = dict(container=record['container'], database=record['database'],
                   n8n_container=record['n8n_container'], workflows_dir=Path(record['workflows_dir']),
                   mapping=record['mapping'], docker_cmd=record['docker_cmd'],
                   n8n_restart=record.get('n8n_restart', False))
    return Fence(state_dir, **{**options, **overrides})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('status', 'release'))
    parser.add_argument('--state-dir', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if not (args.state_dir / RECORD).is_file():
            print(json.dumps({'fenced': False}))
            return 0
        fence = from_record(args.state_dir)
        if args.command == 'release':
            result = fence.release()
        else:
            result = {'fenced': True, 'network_rejected': fence.network_rejected(),
                      'record': fence.record()}
    except (FenceError, sg.DatabaseStepError, OSError, ValueError, KeyError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
