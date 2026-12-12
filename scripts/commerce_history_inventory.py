"""Offline anti-join of original private cutover receipts. Never infer live state."""
import argparse
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from commerce_history_cutover import digest, money


def index(rows, key):
    result = {}
    for row in rows:
        value = str(row.get(key) or '').strip()
        if not value or value in result:
            raise ValueError('Missing or duplicate ' + key)
        result[value] = row
    return result


def reconcile(source, review, woo, erp):
    if not source['orders'] or review['source_sha'] != digest(source):
        raise ValueError('Source archive changed')
    orders = index(source['orders'], 'id')
    plans = index(review['orders'], 'id')
    web = index(woo, 'source_id')
    sales = index(erp, 'source_id')
    index(woo, 'woo_id')
    index(erp, 'sales_order')
    if (set(orders) != set(plans) or (set(web) | set(sales)) - set(orders)
            or any(r['result'] not in ('created', 'reused') for r in woo + erp)):
        raise ValueError('Unexplained receipt or review population')
    rows = []
    for oid, raw in sorted(orders.items()):
        plan = plans[oid]
        key = 'ecwid:' + str(source['store_id']) + ':order:' + oid
        if (plan['source_key'] != key or money(plan['total']) != money(raw['total'])
                or plan['source_payment'] != raw['paymentStatus']
                or plan['source_fulfillment'] != raw['fulfillmentStatus']
                or set(index(plan['lines'], 'id')) != set(index(raw['items'], 'id'))):
            raise ValueError('Source and reviewed sale differ')
        rows.append(dict(source_key=key, erp_key=plan['erp_key'], woo=web.get(oid, {}).get('woo_id'),
                         sales_order=sales.get(oid, {}).get('sales_order'), total=plan['total'],
                         currency=raw.get('currency'), payment=raw['paymentStatus'],
                         fulfillment=raw['fulfillmentStatus'], decision='hold_for_readback'))
    return rows


ARCHIVE_DATASETS = frozenset({
    'orders', 'order_lines', 'customers', 'products', 'variations',
    'media', 'payment_evidence', 'refund_evidence', 'discounts', 'taxes',
    'shipping', 'fulfillment', 'integration_configuration',
})


def verify_archive(root, manifest):
    """Verify preserved files and normalized counts against separately reported totals."""
    if not str(manifest.get('store_id') or '').strip():
        raise ValueError('Manifest requires a store identity')
    try:
        captured = datetime.fromisoformat(manifest.get('exported_at_utc') or '')
        cutoff = datetime.fromisoformat(manifest.get('cutoff_utc') or '')
    except (TypeError, ValueError) as error:
        raise ValueError('Manifest requires an export timestamp and cutoff in UTC') from error
    if captured.utcoffset() != timedelta(0) or cutoff.utcoffset() != timedelta(0) or cutoff > captured:
        raise ValueError('Archive cutoff must be in UTC and at or before the export timestamp')
    datasets = manifest['datasets']
    if set(datasets) != ARCHIVE_DATASETS:
        raise ValueError('Manifest dataset coverage differs from the retirement contract')
    root = root.resolve()
    verified = {}
    normalized_paths = set()
    original_paths = set()

    def verify_file(entry):
        path = (root / entry['path']).resolve()
        if not path.is_relative_to(root):
            raise ValueError('Evidence path must be within the archive')
        if path not in verified:
            checksum = sha256()
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    checksum.update(block)
            verified[path] = checksum.hexdigest()
        if verified[path] != entry['sha256']:
            raise ValueError('Archive checksum mismatch')
        return path

    counts = {}
    for name, entry in sorted(datasets.items()):
        if type(entry.get('expected_count')) is not int or entry['expected_count'] < 0:
            raise ValueError(f'Independent count required for {name}')
        if not entry.get('count_evidence') or not entry.get('raw'):
            raise ValueError(f'Raw export and independent count reference required for {name}')
        originals = {verify_file(raw) for raw in entry['raw']}
        originals.add(verify_file(entry['count_evidence']))
        normalized = verify_file(entry['normalized'])
        if normalized in normalized_paths:
            raise ValueError('Each dataset needs its own normalized file')
        normalized_paths.add(normalized)
        original_paths.update(originals)
        records = json.loads(normalized.read_bytes())
        if not isinstance(records, list):
            raise ValueError(f'Expected a normalized array for {name}')
        counts[name] = len(index(records, 'id'))
        if counts[name] != entry['expected_count']:
            raise ValueError(f'Archive count mismatch for {name}')
    if normalized_paths & original_paths:
        raise ValueError('Normalized datasets must be separate from original exports and count evidence')
    return {'counts': counts, 'files_verified': len(verified),
            'requires_operator_review': ['source filters/pagination and count evidence',
                                         'financial and historical identity reconciliation',
                                         'archive protection and independent restore']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--archive-manifest', type=Path,
                        help='Verify protected original exports and normalized population counts')
    args = parser.parse_args()
    if args.archive_manifest:
        print(json.dumps(verify_archive(args.root, json.loads(args.archive_manifest.read_bytes()))))
        return
    root = args.root
    archive = root / 'history-review'
    records = reconcile(*(json.loads(path.read_bytes()) for path in [
        root / 'ecwid-source.json', archive / 'review.json',
        archive / 'woo-result.json', archive / 'erp-result.json']))
    print(dict(orders=len(records), missing_woo=sum(not r['woo'] for r in records),
               missing_erp=sum(not r['sales_order'] for r in records),
               missing_currency=sum(not r['currency'] for r in records),
               statuses=Counter((r['payment'], r['fulfillment']) for r in records)))


if __name__ == '__main__':
    main()
