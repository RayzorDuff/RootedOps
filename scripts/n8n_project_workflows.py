"""Managed updates of an application repository's n8n workflows (#303).

Used by install_n8n_workflows.py for exports, such as SignatureGate's, that carry
credential references. Git owns the definition; the installation owns identity:
workflow ID, credential bindings, webhook IDs and publication state.

* Only workflows that are already installed are managed. An absent one is skipped
  (a repository may carry alternative families) unless it is named with --create.
* Credential bindings and webhook IDs are taken from the installed node of the same
  name and type. A binding the installation cannot supply must come from the private
  mapping file; it is never taken from the repository export.
* A workflow that exists under another ID is a conflict, never a second copy.
* An update records what was published, imports, then publishes exactly those again.

The private mapping file is nonsecret but installation-specific:
  {"workflow_ids": {"<repository id>": "<installed id>"},
   "credentials": {"<credential type>": {"<repository name>": {"id": "...", "name": "..."}}}}
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import install_n8n_workflows as base

NODE_DEFINITION = ('name', 'type', 'typeVersion', 'parameters', 'disabled', 'onError', 'retryOnFail',
                   'continueOnFail', 'alwaysOutputData', 'executeOnce')


def definition(workflow, settings_keys):
    """What the workflow does, without identity, layout, bindings or publication state."""
    return {
        'nodes': sorted(({k: n[k] for k in NODE_DEFINITION if n.get(k) not in (None, False)}
                         for n in workflow.get('nodes', [])), key=lambda n: n['name']),
        'connections': workflow.get('connections', {}),
        'settings': {k: (workflow.get('settings') or {}).get(k) for k in settings_keys},
    }


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def load(directory, mapping_path=None):
    directory = Path(directory)
    paths = sorted(directory.glob('*.json'))
    if not paths:
        raise ValueError(f'No workflow exports in {directory}')
    workflows = []
    for path in paths:
        workflow = json.loads(path.read_text())
        if not isinstance(workflow, dict) or not base.WORKFLOW_ID.match(str(workflow.get('id', ''))):
            raise ValueError(f'{path.name}: a fixed 16-character workflow id is required')
        workflows.append((path.name, workflow))
    if len({w['id'] for _, w in workflows}) != len(workflows):
        raise ValueError('Duplicate workflow ids in the project exports')
    mapping = json.loads(Path(mapping_path).read_text()) if mapping_path else {}
    return workflows, mapping


def desired(source, installed, installed_id, mapping):
    """The export to import: repository definition with installation identity."""
    result = json.loads(json.dumps(source))
    result.update(id=installed_id, active=False)
    result.pop('versionId', None)
    live = {(n['name'], n['type']): n for n in (installed or {}).get('nodes', [])}
    problems = []
    for node in result.get('nodes', []):
        current = live.get((node['name'], node['type']))
        if current and current.get('webhookId'):
            node['webhookId'] = current['webhookId']
        wanted = node.pop('credentials', None)
        if current and current.get('credentials'):
            node['credentials'] = current['credentials']
            continue
        if not wanted:
            continue
        bound = {}
        for kind, reference in wanted.items():
            replacement = mapping.get('credentials', {}).get(kind, {}).get(reference.get('name'))
            if not replacement or set(replacement) != {'id', 'name'}:
                problems.append(f'node {node["name"]!r} needs a {kind} binding in the private mapping')
                continue
            bound[kind] = replacement
        node['credentials'] = bound
    return result, problems


def bindings(workflow):
    return {n['name']: n.get('credentials') or {} for n in workflow.get('nodes', [])}


RESTART_NEEDED = ('this n8n applies publication changes only after a restart; allow it with '
                  '--restart-n8n inside an approved window')


def plan(directory, n8n, *, mapping_path=None, create=(), restart=None):
    """Compare without changing. `restart` False refuses updates that would need a restart to take effect."""
    workflows, mapping = load(directory, mapping_path)
    version = n8n.version()
    report = {'action': 'plan', 'n8n_version': version, 'ok': version is not None, 'workflows': []}
    if version is None:
        report['problems'] = ['Cannot read the n8n version; check the container and Docker access']
        return report, {}
    names = n8n.names()
    prepared = {}
    for file, source in workflows:
        installed_id = mapping.get('workflow_ids', {}).get(source['id'], source['id'])
        entry = {'file': file, 'repository_id': source['id'], 'id': installed_id, 'name': source.get('name'),
                 'problems': []}
        kinds = [str(n.get('type', '')).rsplit('.', 1)[-1] for n in source.get('nodes', [])]
        entry['problems'] += [f'forbidden node type {k}' for k in kinds if k in base.FORBIDDEN_NODE_TYPES]
        try:
            current = n8n.export(installed_id)
        except RuntimeError as exc:
            entry.update(action='unknown', published=None)
            entry['problems'].append(str(exc))
            current = None
        else:
            entry['published'] = base.published(current)
            entry['published_version'] = (current or {}).get('activeVersionId')
            others = sorted(wid for wid, name in names.items() if name == source.get('name') and wid != installed_id)
            if others:
                entry['action'] = 'conflict'
                entry['problems'].append(f'the same name is installed as {", ".join(others)}; map that id')
            elif current is None and source['id'] not in create:
                entry['action'] = 'absent'
            else:
                target, problems = desired(source, current, installed_id, mapping)
                entry['problems'] += problems
                keys = sorted((source.get('settings') or {}).keys())
                entry['definition_sha256'] = digest(definition(target, keys))
                if current is None:
                    entry['action'] = 'create'
                elif definition(current, keys) == definition(target, keys):
                    entry['action'] = 'unchanged'
                else:
                    entry['action'] = 'update'
                    before = {n['name']: n for n in definition(current, keys)['nodes']}
                    after = {n['name']: n for n in definition(target, keys)['nodes']}
                    entry['changed_nodes'] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
                prepared[installed_id] = (target, keys)
        if entry['problems']:
            report['ok'] = False
        report['workflows'].append(entry)
    report['n8n_restart_required'] = n8n.publication_needs_restart(version)
    if (restart is False and report['n8n_restart_required']
            and any(e.get('action') in ('update', 'create') and e.get('published') for e in report['workflows'])):
        report['ok'] = False
        report.setdefault('problems', []).append(RESTART_NEEDED)
    return report, prepared


def install(directory, n8n, *, state_file, backup_dir, mapping_path=None, create=(), backup_owner=None,
            restart=False):
    """Import changed definitions, then publish again exactly what was published before."""
    report, prepared = plan(directory, n8n, mapping_path=mapping_path, create=create, restart=restart)
    report['action'] = 'install'
    if not report['ok']:
        return report
    state_file = Path(state_file)
    # Recorded before the first import, so an interrupted run still knows what to publish.
    again = json.loads(state_file.read_text()) if state_file.is_file() else []
    changing = [e for e in report['workflows'] if e['action'] in ('update', 'create')]
    again += [e['id'] for e in changing if e['published'] and e['id'] not in again]
    if again and report['n8n_restart_required'] and not restart:
        report.update(ok=False, problems=[RESTART_NEEDED])
        return report
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(again))
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    for entry in changing:
        current = n8n.export(entry['id'])
        if current is not None:
            entry['rollback_export'] = base.backup(current, Path(backup_dir) / stamp, entry['id'],
                                                   backup_owner=backup_owner)
        target, keys = prepared[entry['id']]
        n8n.import_workflow(entry['id'], json.dumps(target).encode())
        after = n8n.export(entry['id'])
        entry['imported'] = (after is not None and definition(after, keys) == definition(target, keys)
                             and bindings(after) == bindings(target))
        report['ok'] = report['ok'] and entry['imported']
    if report['ok'] and again:
        published = base.publish(again, n8n)
        report['republished'] = published['workflows']
        report['ok'] = published['ok']
        if report['ok'] and report['n8n_restart_required']:
            # The record stays until this succeeds, so a rerun publishes and restarts again.
            n8n.restart()
            report['n8n_restarted'] = True
    if report['ok']:
        state_file.unlink(missing_ok=True)
    return report
