#!/usr/bin/env python3
"""Fail unless the frontend serves every asset its image requires (#369, #425).

Runs inside the frontend container, against its own nginx:

  docker exec -i erpnext-frontend python3 - SITE < scripts/erpnext_assets_check.py

Read-only. Each file is compared with the hash recorded when the image was built.
"""
import hashlib
import json
from pathlib import Path
import sys
import urllib.parse
import urllib.request

BENCH = Path('/home/frappe/frappe-bench')


def check(site, bench=BENCH, base='http://127.0.0.1:8080', opener=urllib.request.urlopen):
    manifest = bench / 'image-assets' / 'required.json'
    if not manifest.is_file():
        return ['the running image declares no required assets'], {}
    required = json.loads(manifest.read_text())
    problems, counts = [], {}
    for url, digest in required['files'].items():
        app = url.split('/')[2]
        try:
            request = urllib.request.Request(base + urllib.parse.quote(url), headers={'Host': site})
            with opener(request, timeout=30) as reply:
                body = reply.read()
        except OSError as error:
            problems.append(f'{url}: {error}')
            continue
        if hashlib.sha256(body).hexdigest() != digest:
            problems.append(f'{url}: served content differs from the image')
            continue
        counts[app] = counts.get(app, 0) + 1
    for name, digest in required['pages'].items():
        page = bench / 'apps' / 'hrms' / 'hrms' / 'www' / name
        if not page.is_file() or hashlib.sha256(page.read_bytes()).hexdigest() != digest:
            problems.append(f'page {name} in the apps volume is not the one built with these assets')
    # The page manifest the backend renders links from must name the same files.
    served = bench / 'sites' / 'assets' / 'assets.json'
    built = bench / 'image-assets' / 'assets.json'
    if not served.is_file() or json.loads(served.read_text()) != json.loads(built.read_text()):
        problems.append('sites/assets/assets.json is not the one built into the image')
    return problems, counts


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    problems, counts = check(argv[1])
    for app, count in sorted(counts.items()):
        print(f'PASS assets {app}: {count} files')
    for problem in problems[:40]:
        print(f'FAIL assets {problem}')
    if problems:
        print(f'ASSETS_FAILED: {len(problems)} problem(s)')
        return 1
    print('ASSETS_OK')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
