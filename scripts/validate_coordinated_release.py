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
# A published coordination record validates its tagged version, not whatever
# later development VERSION happens to be. Unpublished preparation uses the tree.
root_tag = components['RootedOps']['proposed_tag']
tag_exists = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', root_tag + '^{commit}'], cwd=ROOT, stdout=subprocess.DEVNULL).returncode == 0
recorded_version = (subprocess.check_output(['git', 'show', root_tag + ':VERSION'], cwd=ROOT).decode().strip()
                    if tag_exists else (ROOT / 'VERSION').read_text().strip())
assert components['RootedOps']['version'] == recorded_version
assert components['SignatureGate']['version'] == components['SignatureGate-Appsmith']['version'] == '1.3.0'
for repo, component in components.items():
    assert re.fullmatch(r'[a-f0-9]{40}', component['accepted_base']), repo
    if repo != 'RootedOps':
        assert re.fullmatch(r'[a-f0-9]{40}', component['candidate_commit']), repo
    assert component['proposed_tag'] == 'v' + component['version']

archive_count = 0
for series in ('1.4.x', '1.5.x'):
    archive = json.loads((ROOT / f'releases/archive/{series}/index.json').read_text())
    assert archive['records']
    archive_count += len(archive['records'])
    for record in archive['records']:
        for relative, expected in record['files'].items():
            p = ROOT / record['archived_path'] / relative
            assert hashlib.sha256(p.read_bytes()).hexdigest() == expected, p
            original = subprocess.check_output(['git', 'show', archive['accepted_tree'] + ':' + record['original_path'] + '/' + relative], cwd=ROOT)
            assert p.read_bytes() == original, p
assert archive_count == 44, archive_count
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
