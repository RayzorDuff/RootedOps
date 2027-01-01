#!/usr/bin/env python3
"""Validate archived coordination against immutable revisions, or an explicit candidate."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--workspace', type=Path, help='Parent of component checkouts (historical checks use Git objects, not their working trees)')
mode = parser.add_mutually_exclusive_group()
mode.add_argument('--manifest', type=Path, help='Validate an explicit NEW candidate against current files')
mode.add_argument('--current', action='store_true', help='Check published coordination at its tag or an unpublished candidate against current files')
args = parser.parse_args()

def git_bytes(base, revision, path):
    return subprocess.check_output(['git', 'show', revision + ':' + path], cwd=base)

# VERSION is the last prepared/published milestone, not a development build ID.
# A published manifest is immutable history, never a constraint on later runtime changes.
if args.current:
    version = (ROOT / 'VERSION').read_text().strip()
    tag = 'v' + version
    path = 'releases/' + tag + '/coordination.json'
    current = ROOT / path
    published = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', 'refs/tags/' + tag + '^{commit}'],
                               cwd=ROOT, capture_output=True, text=True)
    if published.returncode == 0:
        revision = published.stdout.strip()
        subprocess.run(['git', 'merge-base', '--is-ancestor', revision, 'HEAD'], cwd=ROOT, check=True)
        tagged = subprocess.run(['git', 'cat-file', '-e', revision + ':' + path], cwd=ROOT, capture_output=True)
        if tagged.returncode == 0:
            assert current.is_file(), 'Published coordination manifest is missing'
            assert current.read_bytes() == git_bytes(ROOT, revision, path), 'Published coordination manifest changed'
            assert git_bytes(ROOT, revision, 'VERSION').decode().strip() == version, 'Published tag version mismatch'
            print('Published coordination preserved at ' + tag + '; current runtime changes belong to a future release.')
        else:
            assert not current.exists(), 'Cannot introduce a new coordination manifest for a published version'
            print('Published version has no coordination manifest.')
        raise SystemExit(0)
    if current.is_file():
        args.manifest = current
    else:
        print('No coordination manifest for the unpublished version; explicit coordination is optional.')
        raise SystemExit(0)

historical = args.manifest is None
archive_root = ROOT / 'releases/archive/coordinated'
if historical:
    index = json.loads((archive_root / 'index.json').read_text())
    for record in index['records']:
        raw = (ROOT / record['archived_path']).read_bytes()
        assert len(raw) == record['bytes'], record['original_path']
        assert hashlib.sha256(raw).hexdigest() == record['sha256'], record['original_path']
        assert raw == git_bytes(ROOT, record['source_commit'], record['original_path']), record['original_path']
    raw = (archive_root / '2026.12/manifest.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == index['published_receipt']['manifest_sha256']
    revisions = index['published_receipt']['components']
else:
    assert not args.manifest.resolve().is_relative_to(archive_root), 'Archived packets are immutable; omit --manifest to validate history'
    raw = args.manifest.read_bytes()
manifest = json.loads(raw)
components = manifest['components']
for repo, component in components.items():
    assert re.fullmatch(r'[a-f0-9]{40}', component['accepted_base']), repo
    if 'candidate_commit' in component:
        assert re.fullmatch(r'[a-f0-9]{40}', component['candidate_commit']), repo
    assert component['proposed_tag'] == 'v' + component['version']
    if repo == 'RootedOps' or args.workspace:
        base = ROOT if repo == 'RootedOps' else args.workspace / repo
        version = (git_bytes(base, revisions[repo]['release_commit'], 'VERSION').decode().strip()
                   if historical else (base / 'VERSION').read_text().strip())
        assert version == component['version'], repo
        if historical:
            resolved = subprocess.check_output(['git', 'rev-parse', component['proposed_tag'] + '^{commit}'], cwd=base, text=True).strip()
            assert resolved == revisions[repo]['release_commit'], repo

archive_count = 0
for series in ('1.4.x', '1.5.x'):
    archive = json.loads((ROOT / f'releases/archive/{series}/index.json').read_text())
    archive_count += len(archive['records'])
    for record in archive['records']:
        for relative, expected in record['files'].items():
            p = ROOT / record['archived_path'] / relative
            assert hashlib.sha256(p.read_bytes()).hexdigest() == expected, p
            assert p.read_bytes() == git_bytes(ROOT, archive['accepted_tree'], record['original_path'] + '/' + relative), p
assert archive_count == 44, archive_count
if historical:
    assert (ROOT / manifest['recovery']['rollback_metadata']).is_file()
    assert manifest['recovery']['global_fallback_required'] is True
    assert manifest['new_release_migrations'] == []
for section in ('artifacts', 'migrations', 'compatible_workflows', 'erp_components'):
    for entry in manifest.get(section, []):
        repo = entry['repository']
        if repo != 'RootedOps' and not args.workspace:
            continue
        base = ROOT if repo == 'RootedOps' else args.workspace / repo
        path = Path(entry['path'])
        assert not path.is_absolute() and '..' not in path.parts, path
        content = (git_bytes(base, revisions[repo]['release_commit'], entry['path'])
                   if historical else (base / path).read_bytes())
        assert hashlib.sha256(content).hexdigest() == entry['sha256'], (repo, path)
if args.workspace and 'appsmith' in manifest:
    base = args.workspace / 'SignatureGate'
    content = (git_bytes(base, revisions['SignatureGate']['release_commit'], 'appsmith/EXPORT_PROVENANCE.json')
               if historical else (base / 'appsmith/EXPORT_PROVENANCE.json').read_bytes())
    provenance = manifest['appsmith']['SignatureGate-Appsmith']['provenance']
    assert provenance == json.loads(content)
    runtime_source = manifest['appsmith']['SignatureGate-Appsmith'].get(
        'runtime_source_commit', components['SignatureGate-Appsmith']['accepted_base'])
    assert provenance['sourceCommit'] == runtime_source
# Compact inventories protect runtime bytes without repeating thousands of file records.
for inventory in manifest.get('runtime_inventories', []):
    repo = inventory['repository']
    if repo != 'RootedOps' and not args.workspace:
        continue
    base = ROOT if repo == 'RootedOps' else args.workspace / repo
    revision = inventory['previous_commit']
    previous = subprocess.check_output(['git', 'ls-tree', '-rz', '--name-only', revision, '--',
                                        *inventory['prefixes']], cwd=base).decode().split('\0')
    current = subprocess.check_output(['git', 'ls-files', '-z', '--', *inventory['prefixes']],
                                     cwd=base).decode().split('\0')
    def included(path):
        return (path and path not in inventory.get('exclude_paths', [])
                and not any(path.endswith(suffix) for suffix in inventory.get('exclude_suffixes', []))
                and not any(path.startswith(prefix) for prefix in inventory.get('exclude_prefixes', [])))
    def digest(paths, old):
        records = []
        for path in sorted(filter(included, paths)):
            data = git_bytes(base, revision, path) if old else (base / path).read_bytes()
            records.append(path + '\0' + hashlib.sha256(data).hexdigest() + '\n')
        return len(records), hashlib.sha256(''.join(records).encode()).hexdigest()
    expected = (inventory['files'], inventory['sha256'])
    assert digest(previous, True) == expected, (repo, 'previous runtime inventory')
    assert digest(current, False) == expected, (repo, 'candidate runtime inventory')
print(('Historical coordination (six original records and published manifest hash)' if historical else 'Explicit future candidate')
      + f', {archive_count} release archives and artifact checks passed'
      + (' across all components.' if args.workspace else ' (RootedOps scope).'))
