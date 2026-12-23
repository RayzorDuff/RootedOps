#!/usr/bin/env python3
"""Import version-controlled RootedOps n8n workflows with their fixed IDs.

Used by the deployment procedure; not part of routine operation. Each export is
validated first: a fixed 16-character workflow ID, ``active: false``, no
shell, SSH or Docker execution nodes and no embedded credentials. Sub-workflow
references must resolve to workflows in the same import or already installed.

The n8n CLI deactivates imported workflows. This helper reads each workflow's
state before importing and reports which were active, so the administrator
re-activates exactly those in the n8n editor (explicit enablement, visible in
n8n). A fresh or restored environment therefore never starts the catalog
workflows by importing them.

  python3 scripts/install_n8n_workflows.py --dry-run     # validate and report only
  python3 scripts/install_n8n_workflows.py               # import the catalog workflows

Prints a JSON report; values from private configuration are never read.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CATALOG_WORKFLOWS = (
    'n8n/RootedOps - Catalog Run Outcomes.json',
    'n8n/RootedOps - Catalog Requests.json',
    'n8n/RootedOps - Catalog Item Groups.json',
)
FORBIDDEN_NODE_TYPES = ('executeCommand', 'ssh', 'docker', 'localFileTrigger', 'readWriteFile')
WORKFLOW_ID = re.compile(r'^[A-Za-z0-9]{16}$')


def validate(path):
    workflow = json.loads(Path(path).read_text())
    problems = []
    if not isinstance(workflow, dict) or not WORKFLOW_ID.match(str(workflow.get('id', ''))):
        problems.append('a fixed 16-character workflow id is required')
        return workflow, problems
    if workflow.get('active') is not False:
        problems.append('exports must be inactive')
    for node in workflow.get('nodes', []):
        kind = str(node.get('type', ''))
        if any(kind.endswith('.' + bad) for bad in FORBIDDEN_NODE_TYPES):
            problems.append(f'node {node.get("name")!r} uses forbidden type {kind}')
        if node.get('credentials'):
            problems.append(f'node {node.get("name")!r} embeds a credential binding')
    return workflow, problems


def sub_workflow_ids(workflow):
    return {str(n['parameters'].get('workflowId')) for n in workflow.get('nodes', [])
            if str(n.get('type', '')).endswith('.executeWorkflow') and n.get('parameters', {}).get('workflowId')}


class N8n:
    def __init__(self, container, run=subprocess.run):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', container):
            raise ValueError('Unsafe container name')
        self.container = container
        self.run = run

    def _exec(self, args, data=None):
        command = ['docker', 'exec'] + (['-i'] if data is not None else []) + [self.container] + args
        return self.run(command, input=data, capture_output=True, check=False)

    def state(self, workflow_id):
        result = self._exec(['n8n', 'export:workflow', f'--id={workflow_id}'])
        if result.returncode != 0:
            return None
        text = result.stdout.decode() if isinstance(result.stdout, bytes) else result.stdout
        start = text.find('[')
        try:
            rows = json.loads(text[start:]) if start >= 0 else []
        except ValueError:
            return None
        return rows[0] if rows else None

    def import_workflow(self, workflow_id, raw):
        target = f'/tmp/rootedops-workflow-{workflow_id}.json'
        steps = (
            (['sh', '-c', f'umask 077 && cat > {target}'], raw),
            (['n8n', 'import:workflow', f'--input={target}'], None),
        )
        try:
            for args, data in steps:
                result = self._exec(args, data)
                if result.returncode != 0:
                    raise RuntimeError(f'n8n import of {workflow_id} failed (exit {result.returncode})')
        finally:
            self._exec(['rm', '-f', target])


def install(paths, n8n, *, dry_run=False):
    report = {'dry_run': dry_run, 'workflows': [], 'ok': True}
    loaded = []
    for path in paths:
        workflow, problems = validate(path)
        loaded.append((path, workflow, problems))
        if problems:
            report['ok'] = False
    ids = {w.get('id') for _, w, _ in loaded}
    for path, workflow, problems in loaded:
        entry = {'file': str(Path(path).name), 'id': workflow.get('id'), 'name': workflow.get('name'),
                 'problems': problems}
        current = n8n.state(workflow['id']) if not problems else None
        entry['installed'] = current is not None
        entry['previously_active'] = bool(current and current.get('active'))
        missing = sorted(i for i in sub_workflow_ids(workflow) if i not in ids and n8n.state(i) is None)
        if missing:
            entry['problems'] = problems + [f'sub-workflow {i} is neither imported nor installed' for i in missing]
            report['ok'] = False
        report['workflows'].append(entry)
    if dry_run or not report['ok']:
        return report
    for path, workflow, _ in loaded:
        n8n.import_workflow(workflow['id'], Path(path).read_bytes())
    for entry in report['workflows']:
        after = n8n.state(entry['id'])
        entry['imported'] = after is not None
        entry['active_now'] = bool(after and after.get('active'))
        entry['reactivate_in_editor'] = entry['previously_active'] and not entry['active_now']
        report['ok'] = report['ok'] and entry['imported']
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--container', default='n8n')
    parser.add_argument('--workflow', action='append', type=Path,
                        help='Workflow export to import (default: the catalog workflows)')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    paths = args.workflow or [ROOT / p for p in CATALOG_WORKFLOWS]
    report = install(paths, N8n(args.container), dry_run=args.dry_run)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
