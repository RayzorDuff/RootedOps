#!/usr/bin/env python3
"""Resolve approved component tags after merge. Does not create or push tags."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('--workspace', type=Path, required=True)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()

def git(repo, *argv):
    return subprocess.check_output(['git', '-C', str(args.workspace / repo), *argv]).decode().strip()

root_commit = git('RootedOps', 'rev-parse', 'v1.6.0^{commit}')
manifest_text = git('RootedOps', 'show', root_commit + ':releases/2026.12/manifest.json')
manifest = json.loads(manifest_text)
receipt = {'release': manifest['release'], 'status': 'approved tags resolved; runtime adoption tracked separately',
           'rootedops_release_commit': root_commit, 'components': {}}
for repo, component in manifest['components'].items():
    tag = component['proposed_tag']
    assert git(repo, 'cat-file', '-t', tag) == 'tag', f'{repo}: annotated tag required'
    commit = git(repo, 'rev-parse', tag + '^{commit}')
    subprocess.run(['git', '-C', str(args.workspace / repo), 'merge-base', '--is-ancestor',
                    component.get('candidate_commit', component['accepted_base']), commit], check=True)
    version = git(repo, 'show', commit + ':VERSION')
    assert version == component['version'], repo
    receipt['components'][repo] = {'version': version, 'tag': tag, 'release_commit': commit,
                                 'accepted_base': component['accepted_base']}
raw = subprocess.check_output(['git', '-C', str(args.workspace / 'RootedOps'), 'show',
                               root_commit + ':releases/2026.12/manifest.json'])
receipt['manifest_sha256'] = hashlib.sha256(raw).hexdigest()
with args.output.open('x') as stream:
    json.dump(receipt, stream, indent=2)
    stream.write('\n')
print(args.output)
