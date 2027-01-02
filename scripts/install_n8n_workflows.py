#!/usr/bin/env python3
"""Install and publish version-controlled RootedOps n8n workflows with their fixed IDs.

Used by the deployment procedure; not part of routine operation.

  python3 scripts/install_n8n_workflows.py plan                 # validate and compare; no change
  python3 scripts/install_n8n_workflows.py install              # import new or changed exports only
  python3 scripts/install_n8n_workflows.py publish --workflow-id RoCatOutcomes001 --workflow-id RoCatMetadata001
  python3 scripts/install_n8n_workflows.py unpublish --workflow-id RoCatRequests001
  python3 scripts/install_n8n_workflows.py status

(``--dry-run`` without a subcommand is kept as an alias of ``plan``; no subcommand means ``install``.)

Each export is validated first: a fixed 16-character workflow ID, ``active: false``, no
shell, SSH, Docker or file nodes, no embedded credentials, and a matching
``meta.rootedops_source_sha256`` content digest. Sub-workflow references must resolve
within the import or to installed workflows.

``install`` compares that digest with the installed workflow. An unchanged workflow is
not re-imported, because n8n unpublishes a workflow on every import, so a repeat
deployment changes nothing. Before replacing a workflow it writes a private rollback
export (mode 0600) of the installed version. Imported workflows are unpublished;
``install`` never publishes. ``publish`` is the explicit, separate enablement step. It
publishes in dependency order and refuses a caller whose sub-workflow is not
published, then verifies the published version. Restored or new environments
therefore never start a workflow by importing it.

Use ``--sudo-docker`` when the operator requires sudo for Docker access. Only
Docker commands are elevated; private rollback exports remain operator-owned.

Application repositories whose exports carry credential references use project mode,
which keeps installed IDs, bindings, webhook IDs and publication state
(see n8n_project_workflows.py):

  python3 scripts/install_n8n_workflows.py plan --project-workflows ../SignatureGate/n8n/workflows
  python3 scripts/install_n8n_workflows.py install --project-workflows DIR --state-dir PRIVATE [--mapping FILE]

n8n before 3 (production is 2.16.1) applies CLI publish and unpublish only after a
restart. ``--restart-n8n`` allows that restart; without it a change to a published
project workflow is refused and ``publish`` reports ``restart_required``.

Prints a JSON report. Values from private configuration are never read.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
CATALOG_WORKFLOWS = (
    'n8n/RootedOps - Catalog Run Outcomes.json',
    'n8n/RootedOps - Catalog Requests.json',
    'n8n/RootedOps - Catalog Item Groups.json',
    'n8n/RootedOps - Colorado Tax Metadata.json',
)
FORBIDDEN_NODE_TYPES = ('executeCommand', 'ssh', 'docker', 'localFileTrigger', 'readWriteFile')
WORKFLOW_ID = re.compile(r'^[A-Za-z0-9]{16}$')
DIGEST_KEY = 'rootedops_source_sha256'
# Readiness as the instance itself serves it; used after a restart.
READY = ("fetch('http://127.0.0.1:'+(process.env.N8N_PORT||5678)+'/healthz/readiness')"
         ".then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))")


def content_sha256(workflow):
    """Digest of an export's reviewed content (everything except the digest itself)."""
    clean = json.loads(json.dumps(workflow))
    clean.get('meta', {}).pop(DIGEST_KEY, None)
    return hashlib.sha256(json.dumps(clean, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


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
    digest = workflow.get('meta', {}).get(DIGEST_KEY)
    if digest is not None and digest != content_sha256(workflow):
        problems.append('meta.rootedops_source_sha256 does not match the export content (regenerate it)')
    return workflow, problems


def sub_workflow_ids(workflow):
    return {str(n['parameters'].get('workflowId')) for n in workflow.get('nodes', [])
            if str(n.get('type', '')).endswith('.executeWorkflow') and n.get('parameters', {}).get('workflowId')}


def dependency_order(workflows):
    """Order workflows so sub-workflows come before their callers (stable otherwise)."""
    by_id = {w['id']: w for w in workflows}
    ordered, seen = [], set()

    def visit(workflow, stack=()):
        if workflow['id'] in seen:
            return
        if workflow['id'] in stack:
            raise ValueError('Circular sub-workflow reference: ' + ' -> '.join(stack + (workflow['id'],)))
        for dep in sorted(sub_workflow_ids(workflow)):
            if dep in by_id:
                visit(by_id[dep], stack + (workflow['id'],))
        seen.add(workflow['id'])
        ordered.append(workflow)
    for workflow in workflows:
        visit(workflow)
    return ordered


class N8n:
    """n8n CLI through ``docker exec`` with fixed argument vectors (no shell interpolation)."""

    def __init__(self, container, run=subprocess.run, *, sudo_docker=False):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', container):
            raise ValueError('Unsafe container name')
        self.container = container
        self.run = run
        self.sudo_docker = sudo_docker

    def _exec(self, args, data=None):
        command = (['sudo'] if self.sudo_docker else []) + ['docker', 'exec'] + (['-i'] if data is not None else []) + [self.container] + args
        return self.run(command, input=data, capture_output=True, check=False)

    @staticmethod
    def _text(value):
        return value.decode() if isinstance(value, bytes) else (value or '')

    def version(self):
        result = self._exec(['n8n', '--version'])
        lines = self._text(result.stdout).strip().splitlines()
        return lines[-1] if result.returncode == 0 and lines else None

    def publication_needs_restart(self, version=None):
        """Whether CLI publication changes need a restart to reach the running instance.

        n8n 2.16.1 writes only the database: a newly published version is not served
        until restarted, although webhook requests to an unpublished workflow are
        refused at once. 3.7.9 applies both live. Releases before 3 are treated alike.
        """
        match = re.match(r'(\d+)\.', version or self.version() or '')
        if not match:
            raise RuntimeError('Cannot read the n8n version')
        return int(match.group(1)) < 3

    def restart(self, *, attempts=180, sleep=time.sleep):
        """Restart the container, letting n8n finish executions, and wait until it is ready."""
        command = (['sudo'] if self.sudo_docker else []) + ['docker', 'restart', '-t', '60', self.container]
        if self.run(command, input=None, capture_output=True, check=False).returncode != 0:
            raise RuntimeError(f'Restart of {self.container} failed')
        for _ in range(attempts):
            if self._exec(['node', '-e', READY]).returncode == 0:
                return
            sleep(1)
        raise RuntimeError(f'{self.container} did not become ready after the restart')

    def export(self, workflow_id):
        """Installed workflow, or None when absent. Raises when the CLI itself fails."""
        result = self._exec(['n8n', 'export:workflow', f'--id={workflow_id}'])
        text = self._text(result.stdout)
        if result.returncode != 0:
            if 'No workflows found' in text + self._text(result.stderr):
                return None
            raise RuntimeError(f'n8n export of {workflow_id} failed (exit {result.returncode})')
        start = text.find('[')
        try:
            rows = json.loads(text[start:]) if start >= 0 else []
        except ValueError:
            raise RuntimeError(f'n8n export of {workflow_id} returned unreadable output')
        return rows[0] if rows else None

    def state(self, workflow_id):
        try:
            return self.export(workflow_id)
        except RuntimeError:
            return None

    def names(self):
        """Installed workflow IDs and names."""
        result = self._exec(['n8n', 'list:workflow'])
        if result.returncode != 0:
            raise RuntimeError(f'n8n workflow list failed (exit {result.returncode})')
        rows = (line.split('|', 1) for line in self._text(result.stdout).splitlines() if '|' in line)
        return {wid: name for wid, name in rows if WORKFLOW_ID.match(wid)}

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

    def publish(self, workflow_id, version_id=None):
        version = [f'--versionId={version_id}'] if version_id else []
        result = self._exec(['n8n', 'publish:workflow', f'--id={workflow_id}', *version])
        if result.returncode != 0:
            raise RuntimeError(f'n8n publish of {workflow_id} failed (exit {result.returncode})')

    def unpublish(self, workflow_id):
        result = self._exec(['n8n', 'unpublish:workflow', f'--id={workflow_id}'])
        if result.returncode != 0:
            raise RuntimeError(f'n8n unpublish of {workflow_id} failed (exit {result.returncode})')

    def running_executions(self, workflow_ids=None):
        """Read-only inspection of in-flight executions inside n8n's SQLite store.

        Fails closed (raises RuntimeError) when DB_TYPE is non-sqlite, the database
        file cannot be opened, or the query cannot be verified.
        """
        ids = list(workflow_ids or [])
        for wid in ids:
            if not WORKFLOW_ID.match(wid):
                raise ValueError('Workflow IDs are fixed 16-character identifiers')
        script = (
            "const fs = require('fs');"
            "const dbType = (process.env.DB_TYPE || 'sqlite').toLowerCase();"
            "if (dbType !== 'sqlite') { console.error('UNSUPPORTED_DB_TYPE:' + dbType); process.exit(2); }"
            "const dbPath = (process.env.N8N_USER_FOLDER || '/home/node/.n8n') + '/database.sqlite';"
            "if (!fs.existsSync(dbPath)) { console.error('DB_NOT_FOUND:' + dbPath); process.exit(3); }"
            "const { DatabaseSync } = require('node:sqlite');"
            "const db = new DatabaseSync(dbPath, { readOnly: true });"
            "const ids = JSON.parse(process.argv[1]);"
            "let rows;"
            "if (ids.length > 0) {"
            "  const ph = ids.map(() => '?').join(',');"
            "  rows = db.prepare(`SELECT id, workflowId, status FROM execution_entity "
            "    WHERE status IN ('running','new','waiting') AND deletedAt IS NULL AND workflowId IN (${ph})`).all(...ids);"
            "} else {"
            "  rows = db.prepare(\"SELECT id, workflowId, status FROM execution_entity "
            "    WHERE status IN ('running','new','waiting') AND deletedAt IS NULL\").all();"
            "}"
            "db.close();"
            "console.log(JSON.stringify(rows));"
        )
        result = self._exec(['node', '-e', script, json.dumps(ids)])
        if result.returncode != 0:
            detail = (self._text(result.stderr) or self._text(result.stdout)).strip()
            raise RuntimeError(f'n8n running-execution check failed (exit {result.returncode}): {detail[:200]}')
        try:
            rows = json.loads(self._text(result.stdout).strip() or '[]')
        except ValueError as exc:
            raise RuntimeError(f'n8n running-execution check returned unreadable JSON: {exc}') from None
        if not isinstance(rows, list):
            raise RuntimeError('n8n running-execution check returned non-list payload')
        return rows


def published(installed):
    """True when n8n serves a published version (``activeVersionId`` in n8n 2+, ``active`` before)."""
    if not installed:
        return False
    if 'activeVersionId' in installed:
        return bool(installed.get('activeVersionId'))
    return bool(installed.get('active'))


def installed_digest(installed):
    # n8n exports ``meta: null`` for workflows that never had metadata.
    return ((installed or {}).get('meta') or {}).get(DIGEST_KEY)


def _load(paths):
    return [dict(path=Path(path), workflow=w, problems=p) for path in paths for w, p in [validate(path)]]


def plan(paths, n8n):
    loaded = _load(paths)
    report = {'n8n_version': n8n.version(), 'workflows': [], 'ok': True}
    if report['n8n_version'] is None:
        report['ok'] = False
        report['problems'] = ['Cannot read n8n version; verify container and Docker access (use --sudo-docker if required)']
    ids = {item['workflow'].get('id') for item in loaded}
    try:
        ordered_ids = [w['id'] for w in dependency_order([i['workflow'] for i in loaded if not i['problems']])]
    except ValueError as exc:
        report['ok'] = False
        report['problems'] = [str(exc)]
        ordered_ids = []
    rank = {wid: n for n, wid in enumerate(ordered_ids)}
    for item in sorted(loaded, key=lambda i: rank.get(i['workflow'].get('id'), 99)):
        workflow, problems = item['workflow'], list(item['problems'])
        entry = {'file': item['path'].name, 'id': workflow.get('id'), 'name': workflow.get('name'),
                 'source_sha256': content_sha256(workflow) if isinstance(workflow, dict) else None}
        current = None
        if not problems:
            try:
                current = n8n.export(workflow['id'])
            except RuntimeError as exc:
                problems.append(str(exc))
        entry['installed'] = None if problems else current is not None
        entry['installed_sha256'] = installed_digest(current)
        entry['published'] = None if problems else published(current)
        if problems:
            entry['action'] = 'unknown'
        elif not current:
            entry['action'] = 'create'
        elif entry['installed_sha256'] == entry['source_sha256']:
            entry['action'] = 'unchanged'
        else:
            entry['action'] = 'update'
        missing = sorted(i for i in sub_workflow_ids(workflow) if i not in ids and n8n.state(i) is None)
        problems += [f'sub-workflow {i} is neither imported nor installed' for i in missing]
        entry['problems'] = problems
        if problems:
            report['ok'] = False
        report['workflows'].append(entry)
    return report, loaded


def _resolve_backup_owner(backup_dir, backup_owner=None):
    """Return (uid, gid) to chown private rollback exports when running elevated, or None."""
    if os.geteuid() != 0:
        return None
    if backup_owner:
        pw = pwd.getpwnam(backup_owner)
        return pw.pw_uid, pw.pw_gid
    sudo_uid = os.environ.get('SUDO_UID')
    sudo_gid = os.environ.get('SUDO_GID')
    if sudo_uid and sudo_gid and sudo_uid.isdigit() and sudo_gid.isdigit():
        uid, gid = int(sudo_uid), int(sudo_gid)
        # Only auto-assign to invoking sudo user when backup_dir is inside a directory they own.
        parent = backup_dir.parent
        if uid != 0 and parent.exists() and parent.stat().st_uid == uid:
            return uid, gid
    return None


def backup(installed, backup_dir, workflow_id, *, backup_owner=None):
    base_dir = backup_dir.parent
    base_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for directory in (base_dir, backup_dir):
        os.chmod(directory, 0o700)
    target = backup_dir / f'{workflow_id}.json'
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as handle:
        json.dump(installed, handle, indent=2, sort_keys=True)
    owner_ids = _resolve_backup_owner(base_dir, backup_owner=backup_owner)
    if owner_ids is not None:
        uid, gid = owner_ids
        os.chown(target, uid, gid)
        os.chown(backup_dir, uid, gid)
        os.chown(base_dir, uid, gid)
    return str(target)


def install(paths, n8n, *, dry_run=False, backup_dir=None, backup_owner=None):
    report, loaded = plan(paths, n8n)
    report['dry_run'] = dry_run
    if dry_run or not report['ok']:
        return report
    by_id = {item['workflow']['id']: item for item in loaded}
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    for entry in report['workflows']:
        if entry['action'] == 'unchanged':
            entry.update(imported=False, published_now=entry['published'], republish_required=False)
            continue
        current = n8n.export(entry['id'])
        if current is not None and backup_dir is not None:
            entry['rollback_export'] = backup(current, Path(backup_dir) / stamp, entry['id'], backup_owner=backup_owner)
        n8n.import_workflow(entry['id'], by_id[entry['id']]['path'].read_bytes())
        after = n8n.export(entry['id'])
        entry['imported'] = after is not None and installed_digest(after) == entry['source_sha256']
        entry['published_now'] = published(after)
        # Re-publication of a previously published workflow is a separate reviewed step.
        entry['republish_required'] = entry['published'] and not entry['published_now']
        report['ok'] = report['ok'] and entry['imported']
    return report


def executions(workflow_ids, n8n):
    try:
        rows = n8n.running_executions(workflow_ids or None)
    except (RuntimeError, ValueError) as exc:
        return {'action': 'executions', 'ok': False, 'running': None, 'error': str(exc)}
    return {'action': 'executions', 'ok': True, 'running': rows, 'running_count': len(rows)}


def publish(workflow_ids, n8n, *, unpublish=False, versions=None):
    report = {'action': 'unpublish' if unpublish else 'publish', 'workflows': [], 'ok': True}
    installed = {}
    for wid in workflow_ids:
        if not WORKFLOW_ID.match(wid):
            raise ValueError('Workflow IDs are fixed 16-character identifiers')
        installed[wid] = n8n.export(wid)
        if installed[wid] is None:
            report['ok'] = False
            report['workflows'].append({'id': wid, 'problems': ['not installed']})
    if not report['ok']:
        return report
    order = [w['id'] for w in dependency_order(list(installed.values()))]
    if unpublish:
        order.reverse()
    for wid in order:
        entry = {'id': wid, 'name': installed[wid].get('name'), 'published_before': published(installed[wid])}
        if not unpublish:
            missing = [dep for dep in sorted(sub_workflow_ids(installed[wid])) if not published(n8n.state(dep))]
            if missing:
                entry['problems'] = [f'publish sub-workflow {dep} first' for dep in missing]
                report['ok'] = False
                report['workflows'].append(entry)
                break
        if unpublish:
            n8n.unpublish(wid)
        elif (versions or {}).get(wid):
            n8n.publish(wid, versions[wid])
        else:
            n8n.publish(wid)
        after = n8n.export(wid)
        entry['published_now'] = published(after)
        entry['published_version'] = (after or {}).get('activeVersionId')
        entry['source_sha256'] = installed_digest(after)
        report['ok'] = report['ok'] and entry['published_now'] is (not unpublish)
        report['workflows'].append(entry)
    return report


def project(args, parser):
    sys.path.insert(0, str(ROOT / 'scripts'))
    sys.modules.setdefault('install_n8n_workflows', sys.modules[__name__])
    import n8n_project_workflows as managed

    n8n = N8n(args.container, sudo_docker=args.sudo_docker)
    try:
        if args.command == 'install' and not args.dry_run:
            if not args.state_dir:
                parser.error('--state-dir is required to install project workflows')
            report = managed.install(args.project_workflows, n8n, state_file=args.state_dir / 'republish.json',
                                     backup_dir=args.backup_dir, mapping_path=args.mapping,
                                     create=args.create, backup_owner=args.backup_owner, restart=args.restart_n8n)
        else:
            report, _ = managed.plan(args.project_workflows, n8n, mapping_path=args.mapping, create=args.create,
                                     restart=args.restart_n8n)
    except (OSError, ValueError, RuntimeError) as exc:
        report = {'ok': False, 'problems': [str(exc)], 'workflows': []}
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report['ok'] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--container', default='n8n')
    parser.add_argument('--sudo-docker', action='store_true', help='Use sudo for Docker commands only')
    parser.add_argument('--workflow', action='append', type=Path,
                        help='Workflow export (default: the catalog workflows)')
    parser.add_argument('--dry-run', action='store_true', help='Alias of the plan subcommand')
    parser.add_argument('--backup-dir', type=Path, default=Path('/var/backups/rootedops/n8n-workflows'),
                        help='Private directory for rollback exports of replaced workflows')
    parser.add_argument('--backup-owner', default=None,
                        help='Optional non-root owner for private rollback exports when running via sudo')
    parser.add_argument('command', nargs='?', default='install',
                        choices=['plan', 'install', 'publish', 'unpublish', 'status', 'executions'])
    parser.add_argument('--workflow-id', action='append', default=[],
                        help='Workflow to publish, unpublish or inspect (repeat; order is resolved by dependency)')
    parser.add_argument('--project-workflows', type=Path, help='Directory of an application repository\'s exports')
    parser.add_argument('--mapping', type=Path, help='Private installation mapping of workflow IDs and credentials')
    parser.add_argument('--create', action='append', default=[], help='Repository workflow ID allowed to be created')
    parser.add_argument('--state-dir', type=Path, help='Private directory that records what must be published again')
    parser.add_argument('--restart-n8n', action='store_true',
                        help='Allow restarting the n8n container where publication changes need it (n8n before 3)')
    args = parser.parse_args(argv)
    if args.project_workflows and args.command in ('plan', 'status', 'install'):
        return project(args, parser)
    paths = args.workflow or [ROOT / p for p in CATALOG_WORKFLOWS]
    n8n = N8n(args.container, sudo_docker=args.sudo_docker)
    command = 'plan' if args.dry_run and args.command == 'install' else args.command
    if command in ('plan', 'status'):
        report, _ = plan(paths, n8n)
        report['dry_run'] = True
    elif command == 'install':
        report = install(paths, n8n, backup_dir=args.backup_dir, backup_owner=args.backup_owner)
    elif command == 'executions':
        report = executions(args.workflow_id, n8n)
    else:
        if not args.workflow_id:
            parser.error('--workflow-id is required')
        report = publish(args.workflow_id, n8n, unpublish=command == 'unpublish')
        if report['ok'] and n8n.publication_needs_restart():
            # Without a restart the running instance keeps its earlier publication state.
            if args.restart_n8n:
                n8n.restart()
            report['restart_required'] = not args.restart_n8n
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
