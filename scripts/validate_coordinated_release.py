#!/usr/bin/env python3
"""Validate the prepared milestone and immutable history; never deploy or tag."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--workspace', type=Path, help='Also verify checked-out component artifacts')
args = parser.parse_args()
manifest = json.loads((ROOT / 'releases/2026.12/manifest.json').read_text())
assert manifest['release'] == '2026.12'
assert manifest['new_release_migrations'] == []
components = manifest['components']
assert components['RootedOps']['version'] == (ROOT / 'VERSION').read_text().strip()
assert components['SignatureGate']['version'] == components['SignatureGate-Appsmith']['version'] == '1.3.0'
for repo, component in components.items():
    assert re.fullmatch(r'[a-f0-9]{40}', component['accepted_base']), repo
    if repo != 'RootedOps':
        assert re.fullmatch(r'[a-f0-9]{40}', component['candidate_commit']), repo
    assert component['proposed_tag'] == 'v' + component['version']

archive = json.loads((ROOT / 'releases/archive/1.5.x/index.json').read_text())
assert archive['records']
for record in archive['records']:
    for relative, expected in record['files'].items():
        p = ROOT / record['archived_path'] / relative
        assert hashlib.sha256(p.read_bytes()).hexdigest() == expected, p
        original = subprocess.check_output(['git', 'show', archive['accepted_tree'] + ':' + record['original_path'] + '/' + relative], cwd=ROOT)
        assert p.read_bytes() == original, p
assert (ROOT / manifest['recovery']['rollback_metadata']).is_file()
assert manifest['recovery']['global_fallback_required'] is True

def check_file(repo, entry):
    base = ROOT if repo == 'RootedOps' else args.workspace / repo
    p = base / entry['path']
    assert hashlib.sha256(p.read_bytes()).hexdigest() == entry['sha256'], p

for section in ('artifacts', 'migrations', 'compatible_workflows', 'erp_components'):
    for entry in manifest[section]:
        if entry['repository'] == 'RootedOps' or args.workspace:
            check_file(entry['repository'], entry)
if args.workspace:
    for repo, component in components.items():
        base = ROOT if repo == 'RootedOps' else args.workspace / repo
        assert (base / 'VERSION').read_text().strip() == component['version'], repo
    provenance = manifest['appsmith']['SignatureGate-Appsmith']['provenance']
    assert provenance == json.loads((args.workspace / 'SignatureGate/appsmith/EXPORT_PROVENANCE.json').read_text())
    assert provenance['sourceCommit'] == components['SignatureGate-Appsmith']['accepted_base']
print('Coordinated release, archived history, rollback and artifact checks passed' + (' across all components.' if args.workspace else ' (RootedOps scope).'))
