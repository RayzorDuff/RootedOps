#!/usr/bin/env python3
"""Review tax catalog and stage a signed-policy input from authoritative readbacks."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import ssl
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPSHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from catalog_tax import apply_woo_change, compile_policy, inspect_cohort, readiness_projection, target, preview_rate_updates
from destination_jurisdiction import RefuseRedirect, policy_digest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from commerce_co_catalog_readiness import private_json


def private_output(path, payload):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as output:
        json.dump(payload, output, indent=2, sort_keys=True)
        output.write('\n')


def origin(value):
    parts = urlsplit(value)
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or parts.path not in ('', '/') or parts.query or parts.fragment):
        raise ValueError('Explicit HTTPS service origin required')
    return value.rstrip('/')


def request(base, authorization, path, method='GET', body=None, *,
            ca_file=None, client_cert=None, client_key=None):
    context = ssl.create_default_context(cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if client_cert:
        context.load_cert_chain(certfile=client_cert, keyfile=client_key)
    opener = build_opener(HTTPSHandler(context=context), RefuseRedirect)
    headers = {'Authorization': authorization, 'Accept': 'application/json',
               'User-Agent': 'RootedOps-Commerce/1.0'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    with opener.open(Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                             headers=headers, method=method), timeout=8) as response:
        raw = response.read(1_048_577)
    if len(raw) > 1_048_576:
        raise ValueError('Bounded catalog readback required')
    return json.loads(raw)


def mp_call(config, payload, *, readonly):
    import psycopg

    with psycopg.connect(config['mp_dsn'], connect_timeout=5,
                         options='-c statement_timeout=15000') as database:
        if readonly:
            database.execute('SET TRANSACTION READ ONLY')
        return database.execute('SELECT public.mp_catalog_tax_worker(%s::jsonb)',
                                (json.dumps(payload),)).fetchone()[0]


def collect(config, extra_woo):
    erp_origin, woo_origin = origin(config['erp_origin']), origin(config['woo_origin'])
    rows = mp_call(config, dict(action='cohort', provider='woocommerce', site_key=config['site_key']),
                   readonly=True)
    if len(rows) > 1000:
        raise ValueError('Catalog cohort exceeds the bounded readback limit')
    erp, woo = {}, dict(extra_woo)
    for row in rows:
        if not row.get('product_id'):
            continue
        native_id = target(row)
        args = urlencode({key: row.get(key) or '' for key in ('provider', 'site_key', 'product_id', 'variation_id')})
        key = str(row['ecommerce_id'])
        try:
            erp[key] = request(erp_origin, config['erp_authorization'],
                               '/api/method/rootedops_commerce.item_tax_review.channel_item_tax_status?' + args)['message']
        except HTTPError as error:
            if error.code not in (404, 417):
                raise
        if native_id not in woo:
            woo[native_id] = read_woo(config, str(row['product_id']) if row.get('variation_id') else '', native_id)
    return rows, erp, woo


def read_woo(config, parent, item, *, body=None):
    segment = f'{parent}/variations/{item}' if parent else item
    result = request(origin(config['woo_origin']), config['woo_authorization'],
                     '/wp-json/wc/v3/products/' + segment + '?context=edit',
                     method='PUT' if body is not None else 'GET', body=body)
    if parent:
        result.setdefault('parent_id', parent)
    return {key: result.get(key) for key in ('id', 'sku', 'type', 'parent_id', 'tax_status', 'tax_class', 'status')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    snapshot = modes.add_parser('snapshot')
    snapshot.add_argument('connection', type=Path)
    snapshot.add_argument('output', type=Path)
    snapshot.add_argument('--woo-export', type=Path)
    preview = modes.add_parser('preview')
    for name in ('snapshot', 'base_policy', 'output'):
        preview.add_argument(name, type=Path)
    preview.add_argument('--candidates', type=Path)
    preview.add_argument('--include-draft', action='append', default=[])
    rates = modes.add_parser('preview-rates')
    for name in ('base_policy', 'gis_evidence', 'output'):
        rates.add_argument(name, type=Path)
    apply = modes.add_parser('apply-woo')
    for name in ('connection', 'preview'):
        apply.add_argument(name, type=Path)
    apply.add_argument('--approve', required=True)
    apply.add_argument('--woo-origin', required=True)
    sync = modes.add_parser('record-readbacks')
    for name in ('connection', 'preview', 'active_digests'):
        sync.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        if args.mode == 'snapshot':
            extra = private_json(args.woo_export) if args.woo_export else {}
            rows, erp, woo = collect(private_json(args.connection), extra)
            private_output(args.output, dict(rows=rows, erp=erp, woo=woo, day=datetime.now(timezone.utc).date().isoformat()))
        elif args.mode == 'preview':
            snapshot = private_json(args.snapshot)
            candidates = private_json(args.candidates) if args.candidates else {}
            base = private_json(args.base_policy)['channel_tax_policy']
            findings, unmatched = inspect_cohort(snapshot['rows'], snapshot['erp'], snapshot['woo'],
                                                 candidates, snapshot['day'])
            plan = compile_policy(base, snapshot['rows'], findings, args.include_draft)
            document = dict(findings=findings, unmatched_woo_ids=unmatched, rows=snapshot['rows'], plan=plan)
            private_output(args.output, dict(document, approval_sha256=policy_digest(document)))
        elif args.mode == 'preview-rates':
            authorities = private_json(args.base_policy)['channel_tax_policy']['co_gis']['authorities']
            result = preview_rate_updates(authorities, private_json(args.gis_evidence))
            private_output(args.output, result)
        else:
            config, document = private_json(args.connection), private_json(args.preview)
            approval = document.pop('approval_sha256')
            if approval != policy_digest(document):
                raise ValueError('Catalog preview integrity mismatch')
            if args.mode == 'apply-woo':
                if approval != args.approve or origin(args.woo_origin) != origin(config['woo_origin']):
                    raise ValueError('Exact reviewed Woo origin and preview SHA required')
                for finding in document['findings'].values():
                    if finding['woo_change'] and not finding.get('candidate_disagreement'):
                        apply_woo_change(finding['woo_change'], lambda p, i: read_woo(config, p, i),
                                         lambda p, i, body: read_woo(config, p, i, body=body))
            else:
                digests = private_json(args.active_digests)
                rejected = 0
                for row in document['rows']:
                    if row['erp_item_code']:
                        finding = document['findings'][str(row['ecommerce_id'])]
                        result = readiness_projection(finding, digests, document['plan'], row)
                        try:
                            mp_call(config, dict(action='record', ecommerce_id=row['ecommerce_id'],
                                                 revision=row['revision'], erp_item_code=row['erp_item_code'],
                                                 result=result), readonly=False)
                        except Exception:
                            rejected += 1
                if rejected:
                    parser.exit(1, f'{rejected} mapping readbacks need a fresh snapshot before retry.\n')
    except Exception:
        parser.exit(1, 'Catalog tax workflow paused. Verify private inputs and remote configuration before retry.\n')


if __name__ == '__main__':
    main()
