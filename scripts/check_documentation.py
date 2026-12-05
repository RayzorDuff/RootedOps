#!/usr/bin/env python3
"""Check maintained documentation and preserved source bytes without running examples."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
failures = []
links = snippets = 0
for retired in ('doc', 'releases/2026.12', 'erpnext/CHATGPT_HANDOFF.md', 'erpnext/CHATGPT_HANDOFF.json',
                'README_MINECRAFT.md', 'wordpress/BOOKWORKS_FUNDRAISING.md'):
    if (ROOT / retired).exists():
        failures.append('Retired path reintroduced: ' + retired)
for path in ROOT.rglob('*'):
    if path.is_file() and '.git' not in path.parts and not path.is_relative_to(ROOT / 'docs/engineering/archive/source'):
        if re.search(r'^(chatgpt[_-]?handoff|session[_-]handoff|ai[_-]handoff)', path.name, re.I):
            failures.append('Permanent development handoff: ' + str(path.relative_to(ROOT)))
paths = [p for p in ROOT.rglob('*.md')
         if '.git' not in p.parts and 'node_modules' not in p.parts
         and not p.is_relative_to(ROOT / 'docs/engineering/archive/source')
         and not p.is_relative_to(ROOT / 'releases')]
paths += [ROOT / f'releases/v{(ROOT / "VERSION").read_text().strip()}/RELEASE_NOTES.md']
paths += [ROOT / 'releases/README.md', ROOT / 'releases/archive/1.4.x/README.md',
          ROOT / 'releases/archive/1.5.x/README.md', ROOT / 'releases/archive/coordinated/README.md']
for path in paths:
    text = path.read_text()
    for target in re.findall(r'\]\(([^\s)]+)\)', text):
        if target.startswith(('http:', 'https:', 'mailto:')):
            continue
        links += 1
        destination = path.resolve() if target.startswith('#') else (path.parent / unquote(target.split('#', 1)[0])).resolve()
        if not destination.exists():
            failures.append(f'{path.relative_to(ROOT)}: missing {target}')
        elif '#' in target and destination.suffix == '.md':
            anchor = unquote(target.split('#', 1)[1])
            headings = re.findall(r'^#{1,6}\s+(.+)$', destination.read_text(), re.M)
            slugs = {re.sub(r'[^\w\- ]', '', h.replace('`', '').lower()).replace(' ', '-') for h in headings}
            if anchor not in slugs:
                failures.append(f'{path.relative_to(ROOT)}: missing anchor {target}')

    for shell in re.findall(r'```bash\n(.*?)\n```', text, re.S):
        snippets += 1
        result = subprocess.run(['bash', '-n'], input=shell, text=True, capture_output=True)
        if result.returncode:
            failures.append(f'{path.relative_to(ROOT)}: {result.stderr}')
index = json.loads((ROOT / 'docs/engineering/archive/source-index.json').read_text())
for record in index['records']:
    content = (ROOT / record['archived_path']).read_bytes()
    if hashlib.sha256(content).hexdigest() != record['sha256']:
        failures.append('Source archive hash: ' + record['original_path'])
    original = subprocess.check_output(['git', 'show', record['source_commit'] + ':' + record['original_path']], cwd=ROOT)
    if content != original:
        failures.append('Source archive bytes: ' + record['original_path'])
# Current machine contracts remain deliberately located, but may evolve with reviewed source changes.
relocations = {'doc/deployment/manifest.json': 'config/deployment/manifest.json', 'doc/examples/recovery-plan.json': 'docs/engineering/examples/recovery-plan.json', 'doc/images/test2-commerce-shop-2026-11-01.jpg': 'docs/images/test2-commerce-shop-2026-11-01.jpg', 'doc/fixtures/dank-ecwid-staging-redirects.csv': 'tests/fixtures/commerce/dank-ecwid-staging-redirects.csv', 'doc/fixtures/dank-ecwid-legacy-sitemap.xml': 'tests/fixtures/commerce/dank-ecwid-legacy-sitemap.xml'}
for new in relocations.values():
    if not (ROOT / new).is_file():
        failures.append('Required machine input missing: ' + new)
if not (ROOT / 'LINODE_SETUP.md').read_text().strip():
    failures.append('Required backup documentation payload missing')
backup = (ROOT / 'backup/backup-stack.sh').read_text()
if 'LINODE_SETUP.md' not in backup or 'linode-setup-md.tgz' not in backup:
    failures.append('Backup documentation compatibility changed')
if failures:
    raise SystemExit('\n'.join(failures))
print(f'{len(paths)} maintained documents, {links} links, {snippets} shell examples and {len(index["records"])} source archives checked; no example executed.')
