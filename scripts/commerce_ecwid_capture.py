#!/usr/bin/env python3
"""Read-only final Ecwid archive: orders, customers, catalog, media and n8n workflow inventory.

Only GET requests are sent to Ecwid. The output directory must not exist; it is created
private and sealed with SHA256SUMS. It contains customer data and stays outside Git.

A customers endpoint that answers 403 is recorded as a limitation, not as zero customers.
n8n exports and any --include file (migration, reconciliation and payment evidence, channel
and store configuration) are copied into the archive and sealed with it.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
from ecwid_migrate import api, extract, pages  # noqa: E402

MEDIA_LIMIT = 50 * 1024 * 1024


def settings(env_file):
    """ECWID_STORE_ID and ECWID_SECRET_TOKEN from a private dotenv. Values are never printed."""
    found = {}
    for line in env_file.read_text().splitlines():
        name, sep, value = line.partition('=')
        name = name.strip()
        if sep and name in ('ECWID_STORE_ID', 'ECWID_SECRET_TOKEN'):
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] and value[0] in '\'"':
                value = value[1:-1]
            found[name] = value
    if len(found) != 2 or not all(found.values()):
        raise ValueError('The dotenv needs ECWID_STORE_ID and ECWID_SECRET_TOKEN')
    return found['ECWID_STORE_ID'], found['ECWID_SECRET_TOKEN']


def order_pages(get):
    """Every order with the page boundaries the retirement audit verifies."""
    rows, boundaries, total = [], [], None
    while True:
        page = get(f'orders?offset={len(rows)}&limit=100')
        if total is None:
            total = page['total']
        if page['total'] != total or (not page['items'] and len(rows) < total):
            raise ValueError('Orders changed or pagination is incomplete; capture again')
        boundaries.append(dict(offset=len(rows), count=len(page['items']), total=total))
        rows.extend(page['items'])
        if len(rows) >= total:
            break
    if len(rows) != total or len({str(row['id']) for row in rows}) != total:
        raise ValueError('Incomplete or duplicate order identities')
    return rows, boundaries


def media_urls(products):
    urls = set()
    for product in products:
        for row in [product, *product.get('_combinations', []),
                    *product.get('galleryImages', []), *(product.get('media') or {}).get('images', [])]:
            for key in ('originalImageUrl', 'url', 'imageOriginalUrl'):
                if row.get(key):
                    urls.add(row[key])
                    break
            else:
                if row.get('imageUrl'):
                    urls.add(row['imageUrl'])
    return sorted(urls)


def fetch_media(url):
    if urlsplit(url).scheme != 'https':
        raise ValueError('Media requires HTTPS')
    with urlopen(Request(url, headers={'User-Agent': 'RootedOps-Commerce/1.0'}), timeout=60) as response:
        body = response.read(MEDIA_LIMIT + 1)
    if len(body) > MEDIA_LIMIT:
        raise ValueError('Media file exceeds the capture limit')
    return body


def workflow_role(workflow):
    """Conservative: anything that calls Ecwid or receives its webhooks counts as a writer."""
    text = json.dumps(workflow)
    nodes = workflow.get('nodes') or []
    receives = any('webhook' in str(node.get('type', '')).lower()
                   and 'ecwid' in json.dumps(node.get('parameters', {})).lower() for node in nodes)
    if receives or 'app.ecwid.com' in text:
        return 'ecwid_writer'
    if re.search('report', str(workflow.get('name', '')), re.I):
        return 'shared_reporting'
    if 'clover' in text.lower():
        return 'shared_clover'
    return 'historical_reader'


def workflow_inventory(exports):
    """exports: (instance, parsed `n8n export:workflow --all` output) pairs."""
    items = []
    for instance, data in exports:
        for row in data if isinstance(data, list) else [data]:
            if not re.search('ecwid|clover', json.dumps(row), re.I):
                continue
            if type(row.get('active')) is not bool or not str(row.get('id') or '').strip():
                raise ValueError('Export each workflow from the running n8n with its id and active state')
            items.append(dict(instance=instance, id=str(row['id']), name=row.get('name'),
                              active=row['active'], role=workflow_role(row)))
    return items


def capture(output, store, get, *, exports=(), media=None, include=(), now=None):
    names = [path.name for path in include]
    if len(set(names)) != len(names) or any(path.is_symlink() or not path.is_file() for path in include):
        raise ValueError('--include needs regular files with distinct names')
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    output.mkdir(mode=0o700)
    files = {}

    def write(name, body):
        path = output / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
            stream.write(body)
        files[name] = hashlib.sha256(body).hexdigest()

    def write_json(name, value):
        write(name, json.dumps(value, indent=1, ensure_ascii=False).encode())

    source = get.extract()
    orders, boundaries = order_pages(get)
    source['orders'] = orders
    source['captured_at'] = stamp
    write_json('source.json', source)
    meta = dict(destination=f'ecwid store {store}', provenance='Ecwid REST API, GET only',
                captured_at=stamp, complete=True)
    write_json('ecwid-orders.json', dict(meta, total=len(orders), next=None, items=orders, pages=boundaries))
    write_json('ecwid-products.json', source['products'])
    unavailable = source.get('unavailable', {})
    write_json('ecwid-customers.json', dict(unavailable=True, http_status=unavailable['customers'])
               if 'customers' in unavailable else source['customers'])
    for instance, data in exports:
        write_json(f'n8n/{instance}.json', data)
    for path in include:
        write('evidence/' + path.name, path.read_bytes())
    if exports:
        items = workflow_inventory(exports)
        write_json('runtime-workflows.json', dict(
            meta, destination='n8n', provenance='n8n export:workflow --all', source='n8n-runtime',
            total=len(items), items=items))
    missing = []
    if media:
        index = {}
        for url in media_urls(source['products']):
            try:
                body = media(url)
            except (OSError, ValueError):
                missing.append(url)
                continue
            name = 'media/' + hashlib.sha256(url.encode()).hexdigest()[:32]
            write(name, body)
            index[url] = name
        write_json('media-index.json', dict(files=index, missing=missing))
    summary = dict(captured_at=stamp, orders=len(orders),
                   customers='unavailable' if 'customers' in unavailable else len(source['customers']),
                   products=len(source['products']), categories=len(source.get('categories', [])),
                   store_profile=bool(source.get('profile')),
                   media=len(index) if media else 'not_requested', media_missing=len(missing),
                   workflow_inventory=bool(exports), included_evidence=sorted(names),
                   limitations=[f'{name} endpoint returned HTTP {code}; not captured'
                                for name, code in sorted(unavailable.items())])
    write_json('capture-summary.json', summary)
    lines = ''.join(f'{value}  {name}\n' for name, value in sorted(files.items()))
    write('SHA256SUMS', lines.encode())
    return summary


class Ecwid:
    def __init__(self, store, token):
        self.store, self.token = store, token

    def extract(self):
        return extract(self.store, self.token, optional=('customers',))

    def __call__(self, path):
        return api(f'https://app.ecwid.com/api/v3/{self.store}/{path}', 'Bearer ' + self.token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New private directory')
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--n8n-export', action='append', default=[], metavar='INSTANCE=FILE',
                        help='Output of n8n export:workflow --all from each running instance')
    parser.add_argument('--media', action='store_true', help='Also download catalog images')
    parser.add_argument('--include', action='append', default=[], type=Path, metavar='FILE',
                        help='Private evidence or configuration file to seal into the archive')
    args = parser.parse_args()
    os.umask(0o077)
    store, token = settings(args.env_file)
    exports = []
    for value in args.n8n_export:
        instance, sep, path = value.partition('=')
        if not sep or not instance:
            parser.error('--n8n-export is INSTANCE=FILE')
        exports.append((instance, json.loads(Path(path).read_text())))
    print(json.dumps(capture(args.output, store, Ecwid(store, token), exports=exports,
                             media=fetch_media if args.media else None, include=args.include), indent=2))


if __name__ == '__main__':
    main()
