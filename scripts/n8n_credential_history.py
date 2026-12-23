#!/usr/bin/env python3
"""Find n8n executions that still hold webhook credentials, and verify a rotated webhook key.

n8n stores every request header of a webhook in saved execution data. ``check`` reads the n8n database file
read only and reports, for each workflow with an authenticated webhook, whether it still saves executions and
how many saved ones remain. ``verify-rotation`` calls one read-only list webhook with the old and new key.
Neither command prints a value, and neither changes n8n: delete executions in the n8n editor.
"""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

NOT_SAVED = {'saveDataSuccessExecution': 'none', 'saveDataErrorExecution': 'none', 'saveManualExecutions': False}


def database_path(container, *, run=subprocess.run):
    result = run(['docker', 'inspect', '--format', '{{json .Mounts}}', container], text=True, capture_output=True, check=True)
    for mount in json.loads(result.stdout):
        if mount.get('Destination') == '/home/node/.n8n':
            return Path(mount['Source']) / 'database.sqlite'
    raise ValueError('The n8n container has no /home/node/.n8n mount; pass --database for another location')


def check(path):
    if not path.is_file():
        raise ValueError('No n8n SQLite database here. Installations on PostgreSQL need the same review in the n8n editor')
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        rows = db.execute('SELECT id, name, active, nodes, settings FROM workflow_entity').fetchall()
        report = []
        for identity, name, active, nodes, settings in rows:
            hooks = [n for n in json.loads(nodes or '[]') if n.get('type') == 'n8n-nodes-base.webhook'
                     and n.get('parameters', {}).get('authentication', 'none') != 'none']
            if not hooks:
                continue
            settings = json.loads(settings or '{}')
            stored, erasing = db.execute("""SELECT count(*), coalesce(sum(e.deletedAt IS NOT NULL), 0) FROM execution_entity e
                JOIN execution_data d ON d.executionId = e.id
                WHERE e.workflowId = ? AND instr(d.data, '"headers"') > 0""", (identity,)).fetchone()
            report.append(dict(workflow_id=identity, name=name, active=bool(active),
                               saves_new_executions=[k for k, v in NOT_SAVED.items() if settings.get(k) != v],
                               stored_with_headers=stored, waiting_for_n8n_cleanup=erasing))
    finally:
        db.close()
    return dict(ok=not any(r['saves_new_executions'] or r['stored_with_headers'] for r in report), workflows=report)


def private_value(path):
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError(f'{path.name} must be a private (0600) file')
    return path.read_text().strip()


def status(url, header, value, *, opener=urlopen):
    try:
        with opener(Request(url, data=b'{}', method='POST',  # the webhook is registered for POST only
                            headers={header: value, 'Content-Type': 'application/json'}), timeout=20) as response:
            return response.status
    except HTTPError as error:
        return error.code


def verify_rotation(url, header, old, new, *, opener=urlopen):
    parts = urlsplit(url)
    if not parts.path.endswith('/list') or parts.query or parts.scheme not in ('https', 'http'):
        raise ValueError('Use the read-only list webhook; other routes change data')
    if not old or not new or old == new:
        raise ValueError('The old and new key must both be present and differ')
    result = dict(old_key=status(url, header, old, opener=opener), new_key=status(url, header, new, opener=opener))
    return dict(result, ok=result['old_key'] in (401, 403) and 200 <= result['new_key'] < 300)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    one = sub.add_parser('check')
    one.add_argument('--container', default='n8n')
    one.add_argument('--database', type=Path)
    two = sub.add_parser('verify-rotation')
    two.add_argument('--url', required=True)
    two.add_argument('--header', required=True)
    two.add_argument('--old-key-file', type=Path, required=True)
    two.add_argument('--new-key-file', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'check':
        report = check(args.database or database_path(args.container))
    else:
        report = verify_rotation(args.url, args.header, private_value(args.old_key_file), private_value(args.new_key_file))
    print(json.dumps(report, indent=2))
    sys.exit(0 if report['ok'] else 1)


if __name__ == '__main__':
    main()
