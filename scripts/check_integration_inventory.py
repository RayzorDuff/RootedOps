#!/usr/bin/env python3
"""Check the integration inventory against the repository (RootedOps #293).

  python3 scripts/check_integration_inventory.py                 # coverage, decisions, guide tables
  python3 scripts/check_integration_inventory.py --write         # rewrite the generated guide tables
  python3 scripts/check_integration_inventory.py --repository MushroomProcess=../MushroomProcess

Reads source files only. It contacts no host, database or service, and an entry here says
nothing about what is installed or running.

Fails when a systemd unit, n8n export, ERPNext scheduler event or outbound WordPress call is
not in the inventory, when a RootedOps n8n webhook has no authentication, and when business
orchestration outside n8n has neither a planned change nor a recorded decision.
"""
import argparse
import ast
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = 'docs/engineering/context/integration-inventory.json'
GUIDE = 'docs/engineering/specifications/integration-inventory.md'
OWNERS = ('RootedOps', 'MushroomProcess', 'SignatureGate', 'SignatureGate-Appsmith')
KINDS = ('business', 'reference-data', 'app-internal', 'hardware', 'infrastructure')
PLACEMENTS = ('n8n', 'n8n-endpoint', 'systemd-timer', 'systemd-service', 'untracked-host-units',
              'app-scheduler', 'other-host-daemon', 'manual')
ON_N8N = ('n8n', 'n8n-endpoint')
DISPOSITIONS = ('retain', 'migrate', 'hybridize', 'consolidate', 'retire')
REQUIRED = ('id', 'name', 'owner', 'kind', 'placement', 'sources', 'trigger', 'systems', 'authority',
            'durable_state', 'idempotency', 'diagnostics', 'disposition', 'target')
ISSUE = re.compile(r'^(?:RayzorDuff/[A-Za-z-]+)?#[1-9]\d*$')
OUTBOUND_PHP = re.compile(r'\b(?:wp_(?:safe_)?remote_(?:get|post|request|head)|curl_init|wp_schedule_event|'
                          r'wp_schedule_single_event|as_schedule_\w+|as_enqueue_\w+)\s*\(')


def unit_files(root, infrastructure=()):
    """Maintained systemd units outside the directories reserved for infrastructure."""
    found = set()
    for path in (root / 'config').rglob('*'):
        relative = path.relative_to(root).as_posix()
        if path.suffix in ('.service', '.timer', '.socket', '.path') and not relative.startswith(tuple(infrastructure)):
            found.add(relative)
    return found


def workflow_files(root):
    return {p.relative_to(root).as_posix() for p in (root / 'n8n').rglob('*.json')
            if isinstance(load_workflow(p), dict) and 'nodes' in load_workflow(p)}


def load_workflow(path):
    data = json.loads(path.read_text())
    return data[0] if isinstance(data, list) and data else data


def scheduler_events(root):
    """Every dotted method named in a Frappe app's scheduler_events."""
    events = set()
    for path in root.glob('erpnext/apps/*/*/hooks.py'):
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.Assign) and any(getattr(t, 'id', None) == 'scheduler_events' for t in node.targets):
                def walk(value):
                    if isinstance(value, dict):
                        for item in value.values():
                            walk(item)
                    elif isinstance(value, (list, tuple)):
                        for item in value:
                            walk(item)
                    else:
                        events.add(value)
                walk(ast.literal_eval(node.value))
    return events


def outbound_php(root):
    return {p.relative_to(root).as_posix() for p in (root / 'wordpress').rglob('*.php')
            if OUTBOUND_PHP.search(p.read_text())}


def open_webhooks(root, paths):
    """Webhook nodes that accept unauthenticated requests."""
    problems = []
    for relative in sorted(paths):
        for node in load_workflow(root / relative).get('nodes', []):
            if (str(node.get('type', '')).endswith('.webhook') and not node.get('disabled')
                    and node.get('parameters', {}).get('authentication', 'none') == 'none'):
                problems.append(f'{relative}: webhook {node.get("name")!r} has no authentication')
    return problems


def check_entries(data):
    problems, seen = [], set()
    gates = {gate['id'] for gate in data.get('open_gates', [])}
    ids = {entry.get('id') for entry in data['integrations']}
    for entry in data['integrations']:
        name = entry.get('id', '(no id)')
        missing = [key for key in REQUIRED if key not in entry or (key != 'sources' and not entry[key])]
        if missing:
            problems.append(f'{name}: missing {", ".join(missing)}')
            continue
        if name in seen:
            problems.append(f'{name}: duplicate id')
        seen.add(name)
        for key, allowed in (('owner', OWNERS), ('kind', KINDS), ('placement', PLACEMENTS),
                             ('disposition', DISPOSITIONS)):
            if entry[key] not in allowed:
                problems.append(f'{name}: unknown {key} {entry[key]!r}')
        if entry.get('issue') and not ISSUE.match(entry['issue']):
            problems.append(f'{name}: issue must look like #293 or RayzorDuff/Repository#1')
        for dependency in entry.get('depends_on', []):
            if dependency not in ids | gates:
                problems.append(f'{name}: unknown dependency {dependency}')
        if entry['disposition'] != 'retain' and not (entry.get('issue') and entry.get('phase')):
            problems.append(f'{name}: a planned change needs an issue and a phase')
        exception = entry.get('exception')
        if (entry['kind'] in ('business', 'reference-data') and entry['placement'] not in ON_N8N
                and entry['disposition'] == 'retain' and not exception):
            problems.append(f'{name}: business orchestration outside n8n needs a planned change or a recorded decision '
                            '(docs/engineering/specifications/integration-architecture.md, "Exceptions and review gate")')
        if exception:
            status = exception.get('status')
            if status not in ('not-required', 'proposed', 'approved') or not exception.get('basis'):
                problems.append(f'{name}: exception needs a status and a basis')
            elif status == 'proposed' and not (entry.get('issue') and exception.get('review')):
                problems.append(f'{name}: a proposed exception needs an issue and a review trigger')
            elif status == 'approved' and not (exception.get('record') and exception.get('review')):
                problems.append(f'{name}: an approved exception needs its decision record and a review trigger')
    return problems


def check_repository(data, root):
    problems = []
    infrastructure = [item['path'] for item in data['infrastructure_paths']]
    listed = {s['path'] for e in data['integrations'] for s in e.get('sources', []) if s['repository'] == 'RootedOps'}
    events = {event for e in data['integrations'] for event in e.get('scheduler_events', [])}
    problems += [f'inventory names a missing file: {p}' for p in sorted(listed) if not (root / p).is_file()]
    problems += [f'inventory names a missing decision record: {e["exception"]["record"]}'
                 for e in data['integrations'] if (e.get('exception') or {}).get('record')
                 and not (root / e['exception']['record']).is_file()]
    workflows = workflow_files(root)
    for label, found, known in (('systemd unit', unit_files(root, infrastructure), listed),
                                ('n8n workflow', workflows, listed),
                                ('WordPress outbound call', outbound_php(root), listed),
                                ('ERPNext scheduler event', scheduler_events(root), events)):
        problems += [f'{label} is not in the integration inventory: {item}' for item in sorted(found - known)]
    problems += [f'inventory names a removed ERPNext scheduler event: {item}'
                 for item in sorted(events - scheduler_events(root))]
    return problems + open_webhooks(root, workflows)


def check_other(data, name, root):
    """Coverage of another repository's n8n exports at whatever revision is checked out."""
    listed = {s['path'] for e in data['integrations'] for s in e.get('sources', []) if s['repository'] == name}
    found = workflow_files(root) if (root / 'n8n').is_dir() else set()
    return ([f'{name}: n8n workflow is not in the integration inventory: {p}' for p in sorted(found - listed)]
            + [f'{name}: inventory names a missing file: {p}' for p in sorted(listed) if not (root / p).is_file()])


def link(issue):
    repository, number = issue.split('#')
    label = issue.removeprefix('RayzorDuff/')
    return f'[{label}](https://github.com/{repository or "RayzorDuff/RootedOps"}/issues/{number})'


def cell(text):
    return text.replace('|', '\\|')


def tables(data):
    """Current state by owner, then the planned order. Both are generated from the inventory."""
    lines = []
    for owner in OWNERS:
        rows = [e for e in data['integrations'] if e['owner'] == owner]
        if not rows:
            continue
        lines += [f'### {owner}', '', '| Integration | Kind | Runs as | Trigger | Disposition | Target |',
                  '| --- | --- | --- | --- | --- | --- |']
        for e in rows:
            target = e['target'] + (f' ({link(e["issue"])})' if e.get('issue') else '')
            lines.append('| ' + ' | '.join(cell(v) for v in (
                e['name'], e['kind'], e['placement'], e['trigger'], e['disposition'], target)) + ' |')
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def drift(data):
    lines = ['| Phase | Integration | Drift | Depends on | Issue |', '| --- | --- | --- | --- | --- |']
    rows = [e for e in data['integrations'] if e.get('phase')]
    for e in sorted(rows, key=lambda e: e['phase']):
        lines.append('| ' + ' | '.join(cell(v) for v in (
            str(e['phase']), e['name'], e.get('drift', 'None; lifecycle change only.'),
            ', '.join(f'`{d}`' for d in e.get('depends_on', [])) or 'none', link(e['issue']))) + ' |')
    return '\n'.join(lines) + '\n'


def render(text, data):
    for name, body in (('current-state', tables(data)), ('remediation', drift(data))):
        start, end = f'<!-- generated:{name} -->', f'<!-- end:{name} -->'
        if text.count(start) != 1 or text.count(end) != 1:
            raise ValueError(f'{GUIDE} needs exactly one {name} section')
        head, rest = text.split(start)
        text = head + start + '\n\n' + body + '\n' + end + rest.split(end)[1]
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--write', action='store_true', help='Rewrite the generated tables in the guide')
    parser.add_argument('--repository', action='append', default=[], metavar='NAME=PATH',
                        help='Also check a local checkout of another repository (read only)')
    args = parser.parse_args(argv)
    data = json.loads((ROOT / INVENTORY).read_text())
    problems = check_entries(data)
    if not problems:
        problems += check_repository(data, ROOT)
        guide = ROOT / GUIDE
        current = guide.read_text()
        wanted = render(current, data)
        if args.write:
            guide.write_text(wanted)
        elif wanted != current:
            problems.append(f'{GUIDE} is out of date; run python3 scripts/check_integration_inventory.py --write')
        for item in args.repository:
            name, separator, path = item.partition('=')
            if name not in OWNERS or not separator:
                parser.error('--repository needs NAME=PATH with a repository of the inventory')
            problems += check_other(data, name, Path(path))
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        proposed = sum((e.get('exception') or {}).get('status') == 'proposed' for e in data['integrations'])
        print(f'{len(data["integrations"])} integrations checked; {proposed} decisions wait for the operator.')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
