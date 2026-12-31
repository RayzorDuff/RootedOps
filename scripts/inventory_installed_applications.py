#!/usr/bin/env python3
"""Read-only inventory of the installed applications a coordinated deployment touches (#384).

Reads image identities, application versions, n8n workflow publication state and
PostgreSQL facts from running containers. It changes nothing, restarts nothing
and never reads environment variables, credentials or application rows.

  umask 077
  python3 scripts/inventory_installed_applications.py --sudo-docker --output inventory.json

Container names default to the production Compose names. A container that cannot
be read is reported with its problem; the exit code is then 1.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

FORMAT = 'rootedops-installed-inventory/1'
# Versions and images that CI exercises. A difference is reported, not refused.
QUALIFIED = {
    'n8n': ('2.16.1', '3.7.9'),
    'appsmith': ('v2.4.2',),
    'postgres': ('16.13',),
}
PRODUCTION_IMAGES = {
    'n8n': 'sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2',
    'appsmith': 'sha256:ec74dfc5136c72f75581012226d56963dded0e5492e1153b7c35b3441072c49f',
}
N8N_WORKFLOWS = (
    "const type=(process.env.DB_TYPE||'sqlite').toLowerCase();"
    "if(type!=='sqlite'){console.log(JSON.stringify({db_type:type}));process.exit(0)}"
    "const {DatabaseSync}=require('node:sqlite');"
    "const db=new DatabaseSync((process.env.N8N_USER_FOLDER||'/home/node/.n8n')+'/database.sqlite',{readOnly:true});"
    "const rows=db.prepare('SELECT id,name,activeVersionId FROM workflow_entity ORDER BY name').all();"
    "const busy=db.prepare(\"SELECT status,count(*) AS n FROM execution_entity "
    "WHERE status IN ('running','new','waiting') AND deletedAt IS NULL GROUP BY status\").all();"
    "console.log(JSON.stringify({db_type:type,"
    "workflows:rows.map(r=>({id:r.id,name:r.name,published_version:r.activeVersionId||null})),"
    "unfinished_executions:Object.fromEntries(busy.map(r=>[r.status,r.n]))}))"
)
POSTGRES_FACTS = (
    "SELECT json_build_object("
    "'server_version', current_setting('server_version'),"
    "'database_bytes', pg_database_size(current_database()),"
    "'public_tables', (SELECT count(*) FROM pg_tables WHERE schemaname = 'public'),"
    "'roles', (SELECT json_agg(json_build_object('name', rolname, 'superuser', rolsuper, 'login', rolcanlogin) "
    "ORDER BY rolname) FROM pg_roles WHERE rolname !~ '^pg_'),"
    "'sessions', (SELECT json_object_agg(coalesce(usename, '?'), n) FROM (SELECT usename, count(*) AS n "
    "FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() GROUP BY usename) s));"
)
PSQL = ('PGOPTIONS="-c default_transaction_read_only=on" exec psql -X -qAt -v ON_ERROR_STOP=1 '
        '-U "${POSTGRES_USER:-postgres}" -d "$1" -c "$2"')


class InventoryError(RuntimeError):
    pass


class Docker:
    def __init__(self, command: list[str], runner=subprocess.run):
        self.command, self.runner = command, runner

    def __call__(self, *arguments: str) -> str:
        result = self.runner(self.command + list(arguments), capture_output=True, check=False, text=True)
        if result.returncode:
            lines = (result.stderr or '').strip().splitlines()
            raise InventoryError(f'docker {arguments[0]} failed: {lines[-1][:200] if lines else result.returncode}')
        return result.stdout.strip()


def image(docker: Docker, container: str) -> dict:
    """Configured reference and immutable identity. Only these fields are inspected, never the environment."""
    reference, image_id, running = docker(
        'inspect', '--type', 'container', '--format', '{{.Config.Image}}|{{.Image}}|{{.State.Running}}', container
    ).split('|')
    digests = json.loads(docker('image', 'inspect', '--format', '{{json .RepoDigests}}', image_id) or '[]')
    return {'container': container, 'reference': reference, 'image_id': image_id,
            'repo_digests': digests or [], 'running': running == 'true'}


def n8n(docker: Docker, container: str) -> dict:
    return {'version': docker('exec', container, 'n8n', '--version').splitlines()[-1],
            **json.loads(docker('exec', container, 'node', '-e', N8N_WORKFLOWS).splitlines()[-1])}


def appsmith(docker: Docker, container: str) -> dict:
    return {'version': json.loads(docker('exec', container, 'cat', '/opt/appsmith/info.json'))['version']}


def postgres(docker: Docker, container: str, database: str) -> dict:
    return json.loads(docker('exec', container, 'sh', '-c', PSQL, '_', database, POSTGRES_FACTS))


def compare(kind: str, facts: dict) -> dict:
    version = facts.get('version') or str(facts.get('server_version', '')).split(' ')[0]
    result = {'version_qualified': version in QUALIFIED[kind], 'qualified_versions': list(QUALIFIED[kind])}
    if kind in PRODUCTION_IMAGES:
        result['image_is_the_qualified_one'] = any(d.endswith(PRODUCTION_IMAGES[kind]) for d in facts['repo_digests'])
    return result


def collect(docker: Docker, targets: dict) -> dict:
    report = {'format': FORMAT, 'collected_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
              'ok': True, 'applications': {}}
    for name, (kind, container, database) in targets.items():
        facts: dict = {}
        try:
            facts.update(image(docker, container))
            if kind == 'n8n':
                facts.update(n8n(docker, container))
            elif kind == 'appsmith':
                facts.update(appsmith(docker, container))
            else:
                facts.update(postgres(docker, container, database))
            facts.update(compare(kind, facts))
        except (InventoryError, ValueError, KeyError, IndexError) as exc:
            facts['problem'] = str(exc)
            report['ok'] = False
        report['applications'][name] = facts
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', type=Path, required=True, help='Private report file (mode 600)')
    parser.add_argument('--sudo-docker', action='store_true')
    parser.add_argument('--n8n-container', default='n8n')
    parser.add_argument('--appsmith-container', default='appsmith')
    parser.add_argument('--signaturegate-container', default='signaturegate-postgres')
    parser.add_argument('--signaturegate-database', default='signaturegate')
    args = parser.parse_args(argv)
    docker = Docker((['sudo'] if args.sudo_docker else []) + ['docker'])
    report = collect(docker, {
        'n8n': ('n8n', args.n8n_container, None),
        'appsmith': ('appsmith', args.appsmith_container, None),
        'signaturegate_postgres': ('postgres', args.signaturegate_container, args.signaturegate_database),
    })
    descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(report, handle, indent=2, sort_keys=True)
    for name, facts in report['applications'].items():
        print(f"{name}: " + (f"PROBLEM {facts['problem']}" if 'problem' in facts else
                             f"{facts.get('version') or facts.get('server_version')} "
                             f"qualified={facts['version_qualified']}"))
    print(f'report written to {args.output}')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
