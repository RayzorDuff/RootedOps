#!/usr/bin/env python3
"""Rehearse a SignatureGate upgrade on a throwaway copy of a database dump (#384).

The dump is restored into a new PostgreSQL container that has no network and
keeps its data in memory, the pinned SignatureGate runner plans against it (and
with --apply migrates the copy), and the container is destroyed. The source
database is never contacted. The report holds schema facts and row-count
changes, no row values.

  umask 077
  python3 scripts/signaturegate_rehearsal.py --dump FILE.dump --sg-repo ../SignatureGate \\
      --report rehearsal.json [--sg-from X.Y.Z] [--apply] [--sudo-docker]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import signaturegate_database as sg  # noqa: E402

DATABASE = 'signaturegate'
ROLE = re.compile(r'^(?:(?:GRANT|REVOKE) .+? (?:TO|FROM)|.+ OWNER TO|ALTER DEFAULT PRIVILEGES FOR ROLE) '
                  r'"?([A-Za-z_][A-Za-z0-9_$-]*)"?', re.MULTILINE)
COUNTS = ("SELECT coalesce(json_object_agg(n.nspname || '.' || c.relname, (xpath('/row/c/text()', "
          "query_to_xml(format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text::bigint), '{}') "
          "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r', 'p') "
          "AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%';")


class RehearsalError(RuntimeError):
    pass


def redact(message: str) -> str:
    """First error line only: DETAIL and CONTEXT lines can carry row values."""
    line = next((l for l in message.splitlines() if 'error' in l.lower()), 'unknown error')
    return re.sub(r'"[^"]*"|\'[^\']*\'', '"..."', line)[:300]


def referenced_roles(schema_sql: str) -> list[str]:
    return sorted(set(ROLE.findall(schema_sql)) - {'PUBLIC', 'postgres', DATABASE})


class Copy:
    def __init__(self, docker_cmd: list[str], image: str, runner=subprocess.run):
        self.docker_cmd = docker_cmd
        self.image = image
        self.runner = runner
        self.name = f'sg-rehearsal-{secrets.token_hex(4)}'

    def docker(self, *arguments: str, stdin=None, data: str | None = None) -> str:
        result = self.runner(self.docker_cmd + list(arguments), capture_output=True, check=False,
                             stdin=stdin, input=data.encode() if data is not None else None)
        if result.returncode:
            raise RehearsalError(f'docker {arguments[0]}: {redact(result.stderr.decode(errors="replace"))}')
        return result.stdout.decode(errors='replace')

    def sql(self, statement: str, database: str = DATABASE) -> str:
        return self.docker('exec', self.name, 'sh', '-c', sg.PSQL, '_', database, statement).strip()

    def start(self) -> None:
        self.docker('run', '-d', '--name', self.name, '--network', 'none', '--tmpfs', '/var/lib/postgresql/data',
                    '-e', f'POSTGRES_USER={DATABASE}', '-e', f'POSTGRES_DB={DATABASE}',
                    '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', self.image)
        for _ in range(60):
            # TCP readiness: the socket also answers during the image's temporary bootstrap server.
            probe = self.runner(self.docker_cmd + ['exec', self.name, 'pg_isready', '-h', '127.0.0.1'],
                                capture_output=True, check=False)
            if probe.returncode == 0:
                return
            time.sleep(1)
        raise RehearsalError('The throwaway database did not become ready')

    def restore(self, dump: Path) -> list[str]:
        with dump.open('rb') as stream:
            schema = self.docker('exec', '-i', self.name, 'pg_restore', '--schema-only', '-f', '-', stdin=stream)
        roles = referenced_roles(schema)
        for role in roles:
            self.sql(f'CREATE ROLE "{role}" NOLOGIN;')
        with dump.open('rb') as stream:
            self.docker('exec', '-i', self.name, 'pg_restore', '--exit-on-error', '-U', DATABASE, '-d', DATABASE,
                        stdin=stream)
        return roles

    def destroy(self) -> None:
        self.runner(self.docker_cmd + ['rm', '-f', '-v', self.name], capture_output=True, check=False)


def rehearse(dump: Path, repo: Path, *, source: str | None, apply: bool, docker_cmd: list[str],
             image: str = 'postgres:16', runner=subprocess.run) -> dict:
    if dump.stat().st_mode & 0o077:
        raise RehearsalError(f'{dump} is readable by others; chmod 600 it first')
    with dump.open('rb') as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    result = {'rehearsed_utc': datetime.now(timezone.utc).isoformat(), 'dump_sha256': digest.hexdigest(),
              'applied_to_copy': False, 'ok': False}
    copy = Copy(docker_cmd, image, runner)
    try:
        copy.start()
        result['roles_recreated_without_login'] = copy.restore(dump)
        target = sg.Target(repo, database=DATABASE, container=copy.name, docker_cmd=docker_cmd, runner=runner)
        result['plan'] = target.report('plan', source=source)
        result['ok'] = result['plan']['ok']
        if apply and result['ok']:
            before = json.loads(copy.sql(COUNTS))
            done = target.report('apply', source=source, extra=(
                '--backup-evidence', str(dump), '--maintenance-reference', 'rehearsal-on-throwaway-copy'))
            result['apply'] = done
            result['applied_to_copy'] = bool(done['ok'])
            after = json.loads(copy.sql(COUNTS))
            result['row_count_changes'] = {
                table: [before.get(table), after.get(table)]
                for table in sorted(set(before) | set(after)) if before.get(table) != after.get(table)}
            result['verify'] = target.report('verify', source=result['plan'].get('source_release') or source)
            result['ok'] = done['ok'] and result['verify']['ok']
    finally:
        copy.destroy()
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--dump', type=Path, required=True, help='pg_dump -Fc file, mode 600')
    parser.add_argument('--sg-repo', type=Path, required=True, help='SignatureGate checkout at the revision to deploy')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--sg-from', help='Installed release, when the schema cannot identify it')
    parser.add_argument('--apply', action='store_true', help='Also migrate and verify the throwaway copy')
    parser.add_argument('--sudo-docker', action='store_true')
    parser.add_argument('--image', default='postgres:16')
    args = parser.parse_args(argv)
    try:
        result = rehearse(args.dump, args.sg_repo.resolve(), source=args.sg_from, apply=args.apply,
                          docker_cmd=['sudo', 'docker'] if args.sudo_docker else ['docker'], image=args.image)
    except (RehearsalError, sg.DatabaseStepError, OSError, ValueError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    descriptor = os.open(args.report, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write('\n')
    print(json.dumps({'ok': result['ok'], 'report': str(args.report), 'applied_to_copy': result['applied_to_copy'],
                      'blockers': result.get('apply', result['plan']).get('blockers', [])}, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
