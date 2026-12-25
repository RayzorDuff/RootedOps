#!/usr/bin/env python3
"""Reconcile a final Ecwid capture with WooCommerce, ERPNext and MushroomProcess history (#131).

snapshot  read-only readback of the three destinations (production host)
report    offline exception list, disposition template and retirement-audit evidence
evidence  offline: turn the reviewed payment worksheet into dispositions, deferring bookkeeping
missing   preview or apply history that exists in neither or only one destination
accounting  preview or create the next DRAFT document for orders decided as "post"
verify    fresh readback; non-zero exit while a technical exception or duplicate remains

All files are private (0600) and stay outside Git. Nothing submits documents, calls a
payment processor, moves stock or sends mail.
"""
import argparse
from collections import Counter
import csv
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from commerce_history_cutover import ROOT, compile_orders, digest, history_status, money, remote  # noqa: E402

STORE = '95802503'
PAID = ('PAID', 'REFUNDED', 'PARTIALLY_REFUNDED')
FULFILLED = ('SHIPPED', 'DELIVERED')
CLOSED = {('PAID', 'DELIVERED'), ('PAID', 'SHIPPED'), ('REFUNDED', 'DELIVERED'), ('REFUNDED', 'RETURNED'),
          ('REFUNDED', 'WILL_NOT_DELIVER'), ('CANCELLED', 'WILL_NOT_DELIVER')}
OPEN_DECISIONS = ('abandoned_checkout', 'cancelled_outside_ecwid', 'fulfilled_outside_ecwid', 'moved_to_woo')
MP_SQL = """BEGIN TRANSACTION READ ONLY;
SELECT coalesce(jsonb_agg(x), '[]') FROM (SELECT ecwid_order_id, status, payment_status, order_total,
  clover_payment_id, processor_payment_id, processor_payment_amount, processor_match_confidence
  FROM public.ecommerce_orders WHERE coalesce(provider, 'ecwid') = 'ecwid' AND ecwid_order_id IS NOT NULL) x;
ROLLBACK;"""


def source_key(store, oid):
    return f'ecwid:{store}:order:{oid}'


def erp_key(store, oid):
    import hashlib
    return hashlib.sha256(json.dumps(['ecwid', str(store), 'order', str(oid)],
                                     separators=(',', ':')).encode()).hexdigest()


def references(raw, mp_rows, entry):
    """Processor transaction identities only. Order numbers collide with unrelated cheque numbers."""
    values = [raw.get('externalTransactionId')]
    values += [row.get(k) for row in mp_rows for k in ('processor_payment_id', 'clover_payment_id')]
    values += [(entry.get(k) or {}).get('reference') for k in ('payment', 'refund')]
    return sorted({str(v).strip() for v in values if v and str(v).strip()})


def eligible(raw, entry):
    """Recorded sales are imported. Unpaid, unfulfilled checkouts only by explicit decision."""
    return (raw.get('paymentStatus') in PAID or raw.get('fulfillmentStatus') in FULFILLED
            or entry.get('history') == 'import')


def compile_one(source, raw, woo, erp):
    one = dict(source, orders=[raw])
    return compile_orders(one, woo, erp, complete=True)[0]


def decision(entry, name, allowed):
    block = entry.get(name) or {}
    if block.get('decision') in allowed and str(block.get('reference') or '').strip():
        return block['decision']
    return None


def classify(source, raw, woo, erp, mp_rows, entry):
    """(facts, exceptions) for one source order. Each exception is (kind, code)."""
    store, oid = str(source['store_id']), str(raw['id'])
    key, ekey = source_key(store, oid), erp_key(store, oid)
    found = []

    def technical(code):
        found.append(('technical', code))

    web = [row for row in woo['history'] if row['source_key'] == key]
    sales = [row for row in erp['sales_orders'] if row['source_key'] == key and row['docstatus'] != 2]
    identity = erp['identities'].get(ekey)
    invoices = [row for row in erp['invoices'] if row['source_key'] == key and row['docstatus'] != 2]
    payments = [row for row in erp['payments'] if row['source_key'] == key and row['docstatus'] != 2]
    total = money(raw['total'], oid + ' total')
    payment, fulfillment = raw.get('paymentStatus'), raw.get('fulfillmentStatus')
    wanted = eligible(raw, entry)

    if len(web) > 1:
        technical('duplicate_woo_history')
    if len(sales) > 1:
        technical('duplicate_erp_history')
    if len([row for row in invoices if not row['is_return']]) > 1:
        technical('duplicate_erp_invoice')
    if identity and identity['doctype'] == 'Sales Order' and identity['name'] not in {r['name'] for r in sales}:
        technical('erp_identity_target_missing')
    if any(money(row['total']) != total for row in web):
        technical('woo_total_differs')
    if any(money(row['grand_total']) != total for row in sales):
        technical('erp_total_differs')
    if any((row['payment'], row['fulfillment']) != (payment, fulfillment) for row in web):
        technical('source_status_changed_since_import')
    missing = [name for name, rows in (('woo', web), ('erp', sales or ([identity] if identity else [])))
               if wanted and not rows]
    for name in missing:
        technical('missing_' + name + '_history')
    if missing:
        try:
            compile_one(source, raw, woo, erp)
        except (ValueError, KeyError) as error:
            technical('cannot_compile: ' + str(error))
    if len(mp_rows) > 1:
        technical('duplicate_mp_rows')
    if any(row.get('order_total') is not None and money(row['order_total']) != total for row in mp_rows):
        technical('mp_total_differs')

    closed = (payment, fulfillment) in CLOSED
    if not closed and not decision(entry, 'open', OPEN_DECISIONS):
        found.append(('operational', 'open_order_needs_disposition'))
        if not mp_rows:
            technical('open_order_missing_in_mp')

    def accounting(code):
        found.append(('accounting', code))

    refs = references(raw, mp_rows, entry)
    ours = {row['name'] for row in payments} | {row['name'] for row in invoices}
    prior = [v for v in erp['vouchers'] if v['reference'] in refs and v['name'] not in ours]
    posted = [row for row in invoices if row['docstatus'] == 1 and not row['is_return']]
    received = [row for row in payments if row['docstatus'] == 1 and row['payment_type'] == 'Receive']
    if prior and (received or posted):
        accounting('duplicate_posting')
    booked = decision(entry, 'accounting', ('already_booked', 'none'))
    if booked == 'already_booked' and (posted or received):
        accounting('duplicate_posting')
    if (payment in PAID or fulfillment in FULFILLED) and payment != 'CANCELLED' and not booked and total:
        if prior and not posted:
            accounting('possible_prior_posting')
        if payment not in PAID:
            accounting('delivered_without_payment')
        if not posted:
            accounting('sale_not_posted')
        elif payment in PAID and not received:
            accounting('payment_not_posted')
        refunded = money(raw.get('refundedAmount', 0))
        if payment == 'REFUNDED' and not refunded:
            accounting('refund_amount_missing')
        if payment == 'PARTIALLY_REFUNDED' or (refunded and refunded != total):
            accounting('partial_refund_review')
        elif refunded:
            if not any(r['is_return'] and r['docstatus'] == 1 for r in invoices):
                accounting('refund_not_credited')
            elif not any(r['docstatus'] == 1 and r['payment_type'] == 'Pay' for r in payments):
                accounting('refund_not_paid_out')
    if payment in ('CANCELLED', 'INCOMPLETE', 'AWAITING_PAYMENT') and not booked and refs:
        accounting('unpaid_status_with_payment_reference')
    if decision(entry, 'accounting', ('deferred',)):
        # The owner postponed the bookkeeping, not the record: rows stay listed and never block.
        # A duplicate voucher is an error in the books today and still blocks.
        found = [('deferred' if kind == 'accounting' and code != 'duplicate_posting' else kind, code)
                 for kind, code in found]

    facts = dict(id=oid, number=str(raw.get('orderNumber') or raw.get('vendorOrderNumber') or oid),
                 created=str(raw.get('createDate'))[:10], total=str(total), payment=payment,
                 fulfillment=fulfillment, history_expected=wanted, missing=missing,
                 woo_id=web[0]['woo_id'] if len(web) == 1 else None,
                 sales_order=sales[0]['name'] if len(sales) == 1 else None,
                 invoices=[r['name'] for r in invoices], payments=[r['name'] for r in payments],
                 prior_vouchers=sorted(v['name'] for v in prior), order_sha=digest(raw))
    return facts, found


def report(source, woo, erp, mp, dispositions=None, now=None):
    if str(source.get('store_id')) != STORE:
        raise ValueError('Unexpected Ecwid store')
    entries = (dispositions or {}).get('orders', {})
    currency = ((source.get('profile') or {}).get('formatsAndUnits') or {}).get('currency')
    by_mp = {}
    for row in mp:
        by_mp.setdefault(str(row['ecwid_order_id']), []).append(row)
    orders, exceptions, seen = [], [], set()
    for raw in sorted(source['orders'], key=lambda row: str(row['id'])):
        oid = str(raw['id'])
        if oid in seen:
            raise ValueError('Duplicate source order ' + oid)
        seen.add(oid)
        entry = entries.get(oid, {})
        stale = bool(entry) and entry.get('order_sha') != digest(raw)
        facts, found = classify(source, raw, woo, erp, by_mp.get(oid, []), {} if stale else entry)
        if stale:
            found.append(('technical', 'disposition_stale'))
        if currency != 'USD' and (raw.get('usdTotal') is None or money(raw['usdTotal']) != money(raw['total'])):
            found.append(('technical', 'currency_not_proven'))
        orders.append(facts)
        exceptions += [dict(order_id=oid, number=facts['number'], created=facts['created'], total=facts['total'],
                            payment=facts['payment'], fulfillment=facts['fulfillment'], kind=kind, code=code)
                       for kind, code in found]
    keys = {source_key(source['store_id'], oid) for oid in seen}
    for row in woo['history'] + erp['sales_orders']:
        if row['source_key'] not in keys:
            exceptions.append(dict(order_id=row['source_key'].rsplit(':', 1)[-1], number='', created='', total='',
                                   payment='', fulfillment='', kind='technical', code='history_without_source_order'))
    for name in erp['unidentified_orders']:
        exceptions.append(dict(order_id='*', number=name, created='', total='', payment='', fulfillment='',
                               kind='technical', code='erp_history_without_identity'))
    for code, count in erp['side_effects'].items():
        if count:
            exceptions.append(dict(order_id='*', number='', created='', total='', payment='', fulfillment='',
                                   kind='technical', code=f'history_has_{code}'))
    if woo.get('ecwid_content_references'):
        exceptions.append(dict(order_id='*', number='', created='', total='', payment='', fulfillment='',
                               kind='operational', code='published_content_still_references_ecwid'))
    blocking = sorted({row['order_id'] for row in exceptions if row['kind'] != 'deferred'})
    deferred = sorted({row['order_id'] for row in exceptions if row['kind'] == 'deferred'} - set(blocking))
    duplicates = sum(1 for row in exceptions if row['code'].startswith('duplicate'))
    signoff = str((dispositions or {}).get('accounting_signoff_reference') or '').strip()
    evidence = dict(generated_at=(now or datetime.now(timezone.utc)).isoformat(), source_sha256=digest(source),
                    reconciled_order_count=len(seen - set(blocking) - set(deferred)), source_order_count=len(seen),
                    deferred_accounting=deferred,
                    unresolved_items=blocking, duplicate_postings=duplicates,
                    accounting_signoff_reference=signoff)
    summary = dict(source_orders=len(seen), expected_in_history=sum(o['history_expected'] for o in orders),
                   statuses=dict(Counter(f"{o['payment']}/{o['fulfillment']}" for o in orders)),
                   exceptions=dict(Counter(f"{r['kind']}:{r['code'].split(':')[0]}" for r in exceptions)),
                   orders_with_exceptions=len(blocking), orders_deferred=len(deferred), duplicates=duplicates)
    return dict(summary=summary, orders=orders, exceptions=exceptions, evidence=evidence)


def template(result, dispositions=None):
    """Blank decisions for every order with an exception, keeping what was already decided."""
    old = dispositions or {}
    entries = dict(old.get('orders', {}))
    by_id = {o['id']: o for o in result['orders']}
    for oid in sorted({r['order_id'] for r in result['exceptions']} & set(by_id)):
        current = entries.get(oid, {})
        if current.get('order_sha') != by_id[oid]['order_sha']:
            current = {}
        entries[oid] = {'order_sha': by_id[oid]['order_sha'],
                        'codes': sorted({r['code'] for r in result['exceptions'] if r['order_id'] == oid}),
                        'history': current.get('history', ''),
                        'open': current.get('open', {'decision': '', 'reference': ''}),
                        'accounting': current.get('accounting', {'decision': '', 'reference': ''}),
                        'payment': current.get('payment', {'tender': '', 'date': '', 'reference': ''}),
                        'refund': current.get('refund', {'date': '', 'reference': ''})}
    return {'accounting_signoff_reference': old.get('accounting_signoff_reference', ''),
            'policy': old.get('policy', {'company': 'Dank Mushrooms, LLC', 'cash_account': '', 'clover_account': ''}),
            'orders': entries}


def missing_packet(source, woo, erp, result):
    """Exactly the records absent from a destination. Existing records are never sent again."""
    raw = {str(r['id']): r for r in source['orders']}
    blocked = {r['order_id'] for r in result['exceptions']
               if r['kind'] == 'technical' and not r['code'].startswith(('missing_', 'open_order_missing'))}
    packet = dict(erp=[], woo=[])
    for order in result['orders']:
        if order['missing'] and order['id'] not in blocked:
            plan = compile_one(source, raw[order['id']], woo, erp)
            for name in order['missing']:
                packet[name].append(plan)
    return packet


def status_corrections(source, woo, result, dispositions=None):
    """Imported Woo records whose status differs from the current Ecwid record or a recorded decision."""
    entries = (dispositions or {}).get('orders', {})
    raw = {str(r['id']): r for r in source['orders']}
    history = {row['woo_id']: row for row in woo['history']}
    # An order with conflicting records is inspected first, never corrected.
    conflicted = {r['order_id'] for r in result['exceptions']
                  if r['code'].startswith(('duplicate', 'woo_total', 'disposition_stale', 'currency'))}
    rows = []
    for order in result['orders']:
        oid, woo_id = order['id'], order['woo_id']
        if woo_id is None or oid in conflicted:
            continue
        current, entry = history[woo_id], entries.get(oid, {})
        payment, fulfillment = order['payment'], order['fulfillment']
        choice = decision(entry, 'open', OPEN_DECISIONS)
        if choice == 'fulfilled_outside_ecwid' and payment == 'PAID':
            target = 'completed'
        elif choice in ('cancelled_outside_ecwid', 'abandoned_checkout'):
            target = 'cancelled'
        elif choice == 'moved_to_woo':
            continue
        else:
            try:
                target = history_status(payment, fulfillment, oid, complete=True)
            except ValueError:
                continue
        changed = (current['payment'], current['fulfillment']) != (raw[oid].get('paymentStatus'),
                                                                  raw[oid].get('fulfillmentStatus'))
        if current['status'] == target and not changed:
            continue
        if current['status'] == 'completed' and target in ('processing', 'on-hold'):
            # Someone confirmed this order was finished; an older Ecwid record never reopens it.
            continue
        rows.append({'order_id': oid, 'woo_id': woo_id, 'source_key': source_key(source['store_id'], oid),
                     'total': order['total'], 'from': current['status'], 'to': target, 'payment': payment,
                     'fulfillment': fulfillment,
                     'reference': entry['open']['reference'] if choice else 'ecwid:' + order['order_sha'][:16]})
    return rows


def accounting_actions(source, woo, erp, result, dispositions):
    """The next draft for each order decided as "post", and what the others wait for."""
    raw = {str(r['id']): r for r in source['orders']}
    actions, waiting = [], []
    for order in result['orders']:
        entry = dispositions.get('orders', {}).get(order['id'], {})
        if decision(entry, 'accounting', ('post',)) is None:
            continue
        oid = order['id']

        def wait(reason):
            waiting.append(dict(id=oid, reason=reason))

        codes = {r['code'] for r in result['exceptions'] if r['order_id'] == oid}
        blocked = sorted(c for c in codes if c.startswith(('duplicate', 'erp_', 'disposition_', 'currency_'))
                         or c in ('possible_prior_posting', 'partial_refund_review', 'refund_amount_missing',
                                  'delivered_without_payment'))
        if blocked or not order['sales_order'] or entry.get('order_sha') != order['order_sha']:
            wait(','.join(blocked) or 'historical_order_missing_or_review_stale')
            continue
        key = source_key(source['store_id'], oid)
        invoices = [r for r in erp['invoices'] if r['source_key'] == key and r['docstatus'] != 2]
        payments = [r for r in erp['payments'] if r['source_key'] == key and r['docstatus'] != 2]
        base = dict(id=oid, source_key=key, erp_key=erp_key(source['store_id'], oid),
                    sales_order=order['sales_order'], total=order['total'])
        sale = [r for r in invoices if not r['is_return']]
        credit = [r for r in invoices if r['is_return']]
        refunded = money(raw[oid].get('refundedAmount', 0))
        if not sale:
            actions.append(dict(base, step='invoice'))
            continue
        if sale[0]['docstatus'] != 1:
            wait('submit_invoice_draft')
            continue
        steps = []
        if not [r for r in payments if r['payment_type'] == 'Receive']:
            steps = [('payment', 'payment')]
        elif [r for r in payments if r['docstatus'] != 1]:
            wait('submit_payment_draft')
            continue
        elif refunded and not credit:
            steps = [('credit', 'refund')]
        elif refunded and credit[0]['docstatus'] != 1:
            wait('submit_credit_draft')
            continue
        elif refunded and not [r for r in payments if r['payment_type'] == 'Pay']:
            steps = [('refund_payment', 'refund')]
        for step, block in steps:
            evidence = entry.get(block) or {}
            tender = (entry.get('payment') or {}).get('tender')
            try:
                posted = date.fromisoformat(evidence.get('date') or '')
                reference = str(evidence.get('reference') or '').strip()
                if not reference or tender not in ('cash', 'clover') or posted.isoformat() < order['created']:
                    raise ValueError
            except ValueError:
                wait(f'{block}_date_tender_and_reference_required')
                continue
            actions.append(dict(base, step=step, date=posted.isoformat(), reference=reference, tender=tender))
    return actions, waiting


def private_json(path):
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError(f'{path.name} must be a private (0600) regular file')
    return json.loads(path.read_text())


def write(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(value if isinstance(value, str) else json.dumps(value, indent=2, sort_keys=True) + '\n')


def erp_python(script, value, receipts):
    code = (ROOT / 'scripts' / script).read_text()
    command = ['sudo', 'docker', 'exec', '-i', '-w', '/home/frappe/frappe-bench/sites', 'erpnext-backend',
               '/home/frappe/frappe-bench/env/bin/python', '-c', code]
    return run(command, json.dumps(value), receipts, script)


def run(command, body, receipts, label):
    result = subprocess.run(command, input=body, text=True, capture_output=True)
    if result.returncode:
        write(receipts / (label + '-error.log'), result.stdout + '\n' + result.stderr)
        raise RuntimeError(f'{label} failed; inspect the private {label}-error.log')
    return json.loads(next(line for line in result.stdout.splitlines() if line[:1] in ('{', '[')))


def snapshot(source, output, dispositions=None):
    woo = remote('woo', {'action': 'snapshot'}, output)
    php = (ROOT / 'scripts/commerce_history_readback_woo.php').read_text()
    woo.update(run(['sudo', 'docker', 'exec', '-i', '-w', '/var/www/html',
                    'dank-store-test-dank-wordpress-1', 'php'], php, output, 'woo-readback'))
    mp = run(['sudo', 'docker', 'exec', '-i', 'mushroomprocess-bridge-postgres', 'sh', '-c',
              'exec psql -X -q -At -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d mushroomprocess_bridge'],
             MP_SQL, output, 'mp-readback')
    entries = (dispositions or {}).get('orders', {})
    by_mp = {}
    for row in mp:
        by_mp.setdefault(str(row['ecwid_order_id']), []).append(row)
    wanted = [ref for raw in source['orders']
              for ref in references(raw, by_mp.get(str(raw['id']), []), entries.get(str(raw['id']), {}))]
    erp = remote('erp', {'action': 'snapshot'}, output)
    erp.update(erp_python('commerce_history_readback_erp.py', {'references': wanted}, output))
    for name, value in (('woo', woo), ('erp', erp), ('mp', mp)):
        write(output / (name + '.json'), value)
    return woo, erp, mp


def save_report(result, directory, dispositions):
    write(directory / 'report.json', result)
    write(directory / 'history-reconcile.json', result['evidence'])
    write(directory / 'dispositions.template.json', template(result, dispositions))
    fields = ['kind', 'code', 'order_id', 'number', 'created', 'total', 'payment', 'fulfillment']
    fd = os.open(directory / 'exceptions.csv', os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(sorted(result['exceptions'], key=lambda r: [r[k] for k in fields]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('snapshot', 'report', 'evidence', 'missing', 'status',
                                            'accounting', 'verify'))
    parser.add_argument('--source', type=Path, required=True, help='source.json from commerce_ecwid_capture.py')
    parser.add_argument('--work', type=Path, required=True, help='Private working directory (0700)')
    parser.add_argument('--dispositions', type=Path, help='Reviewed decisions, from dispositions.template.json')
    parser.add_argument('--approved', help='Digest printed by the preview; applies exactly that review')
    parser.add_argument('--rehearse', action='store_true', help='Create in ERPNext and roll back')
    parser.add_argument('--worksheet', type=Path, help='evidence: private payment evidence worksheet (0600)')
    parser.add_argument('--reference', help='evidence: reference of the owner decision to defer bookkeeping')
    parser.add_argument('--delivered', action='append', default=[], metavar='ORDER',
                        help='evidence: owner-confirmed delivery of an order Ecwid still shows as unfulfilled')
    args = parser.parse_args(argv)
    os.umask(0o077)
    args.work.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.work.stat().st_mode & 0o077:
        raise ValueError('The working directory must be private (0700)')
    source = private_json(args.source)
    dispositions = private_json(args.dispositions) if args.dispositions else None
    if args.command == 'evidence':
        if not args.worksheet or not str(args.reference or '').strip():
            parser.error('evidence requires --worksheet and --reference')
        from commerce_history_evidence import build
        merged, ledger = build(source, private_json(args.work / 'mp.json'), private_json(args.worksheet),
                               dispositions, args.reference.strip(), args.delivered)
        write(args.work / 'dispositions.evidence.json', merged)
        write(args.work / 'payment-evidence.json', ledger)
        print(json.dumps(ledger['summary'], indent=2, sort_keys=True))
        return 0
    live = args.command != 'report'
    if live:
        woo, erp, mp = snapshot(source, args.work, dispositions)
    else:
        woo, erp, mp = (private_json(args.work / (name + '.json')) for name in ('woo', 'erp', 'mp'))
    result = report(source, woo, erp, mp, dispositions)
    save_report(result, args.work, dispositions)
    if args.command in ('snapshot', 'report'):
        print(json.dumps(result['summary'], indent=2, sort_keys=True))
        return 0
    if args.command == 'verify':
        bad = [r for r in result['exceptions'] if r['kind'] == 'technical' or r['code'] == 'duplicate_posting']
        print(json.dumps(dict(result['summary'], verified=not bad, side_effects=erp['side_effects']),
                         indent=2, sort_keys=True))
        return 1 if bad else 0

    if args.command == 'missing':
        if erp['unidentified_orders']:
            raise ValueError('Identify the unclaimed historical drafts in ERPNext before importing; see exceptions.csv')
        packet = missing_packet(source, woo, erp, result)
        path = args.work / 'missing-review.json'
    elif args.command == 'status':
        if args.rehearse:
            parser.error('status has no rehearsal; review status-review.json')
        packet = dict(corrections=status_corrections(source, woo, result, dispositions))
        path = args.work / 'status-review.json'
    else:
        if not dispositions:
            parser.error('accounting requires --dispositions')
        actions, waiting = accounting_actions(source, woo, erp, result, dispositions)
        packet = dict(actions=actions)
        path = args.work / 'accounting-review.json'
        write(args.work / 'accounting-waiting.json', waiting)
    if not args.approved:
        if args.command == 'accounting' and args.rehearse:
            parser.error('--rehearse requires --approved')
        write(path, packet)
        print(json.dumps(dict(preview={k: len(v) for k, v in packet.items()}, review_sha=digest(packet),
                              review_file=path.name), indent=2))
        return 0
    reviewed = private_json(path)
    if digest(reviewed) != args.approved:
        raise ValueError('The reviewed file and digest differ')
    # A retry may have less left to do, never anything that was not reviewed.
    for name, rows in packet.items():
        if any(row not in reviewed[name] for row in rows):
            raise ValueError('Source or destination changed after the review; preview again')
    if not any(packet.values()):
        print(json.dumps(dict(result='nothing_to_do')))
        return 0
    if args.command == 'status':
        if not woo.get('history_guard_installed'):
            raise ValueError('Install history guards before applying')
        results = remote('woo', {'action': 'status', 'corrections': packet['corrections']}, args.work)
        write(args.work / 'status-result.json', results)
        print(json.dumps(dict(corrected=len(results)), indent=2))
        return 0
    if args.command == 'accounting':
        value = dict(actions=packet['actions'], policy=dispositions['policy'], dry_run=args.rehearse)
        results = erp_python('commerce_history_accounting_erp.py', value, args.work)
        write(args.work / ('accounting-rehearsal.json' if args.rehearse else 'accounting-result.json'), results)
        print(json.dumps(dict(rehearsal=args.rehearse, drafts=results), indent=2))
        return 0
    results = {}
    if packet['erp']:
        results['erp'] = remote('erp', {'action': 'apply', 'orders': packet['erp'], 'dry_run': args.rehearse}, args.work)
    if packet['woo'] and not args.rehearse:
        results['woo'] = remote('woo', {'action': 'apply', 'orders': packet['woo']}, args.work)
    write(args.work / ('missing-rehearsal.json' if args.rehearse else 'missing-result.json'), results)
    print(json.dumps(dict(rehearsal=args.rehearse, results={k: len(v) for k, v in results.items()}), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
