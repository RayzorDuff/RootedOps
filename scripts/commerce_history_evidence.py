"""Classify the owner's private payment worksheet against the Ecwid capture (#131).

Pure and offline. A receipt is never upgraded, shared between orders or given an identity
it does not carry. Bookkeeping is marked deferred; nothing here posts, charges or sends.
"""
from collections import Counter
from datetime import datetime

from commerce_history_cutover import digest, money

CARD = ('Credit Card', 'Debit Card')
CLASSES = {'strong_card_candidate': 'strong_card_match', 'ambiguous_card_candidate': 'ambiguous_card',
           'source_cash_or_matching_cash_receipt': 'recorded_cash_or_external',
           'external_payment_matches_source_cash': 'recorded_cash_or_external',
           'defer_unverified_payment': 'unverified', 'full_refund_evidence': 'refunded',
           'probable_demo_defer_accounting': 'probable_demo'}


def receipts(row):
    found = []
    export = row.get('clover_csv_candidate')
    if export:
        day = datetime.strptime(export['Payment Date'].split()[0], '%d-%b-%Y').date()
        found.append(dict(key=('id', export['Payment ID']), payment_id=export['Payment ID'], date=day.isoformat(),
                          amount=export['Amount'], tender=export['Tender'], original=export))
    for item in row.get('clover_report_candidates') or []:
        day = datetime.fromisoformat(item['report_datetime']).date()
        found.append(dict(key=(item['report_datetime'], str(money(item['amount'])), item['tender']),
                          payment_id=None, date=day.isoformat(), amount=item['amount'],
                          tender=item['tender'], original=item))
    return found


def match(source, worksheet):
    """Source order ID -> worksheet row, exactly one for every order."""
    aliases = {}
    for raw in source['orders']:
        for name in ('id', 'orderNumber', 'vendorOrderNumber'):
            if raw.get(name):
                aliases.setdefault(str(raw[name]), set()).add(str(raw['id']))
    rows = {}
    for row in worksheet['orders']:
        hits = aliases.get(str(row['ecwid_id']), set())
        if len(hits) != 1 or next(iter(hits)) in rows:
            raise ValueError('Worksheet order does not identify one captured order: ' + str(row['ecwid_id']))
        rows[next(iter(hits))] = row
    absent = sorted({str(r['id']) for r in source['orders']} - set(rows))
    if absent:
        raise ValueError('Worksheet lacks captured orders: ' + ', '.join(absent))
    return rows


def build(source, mp, worksheet, dispositions, reference, delivered=()):
    """(dispositions with evidence decisions added, private per-order evidence ledger)."""
    from commerce_history_reconcile import CLOSED, FULFILLED

    raws = {str(r['id']): r for r in source['orders']}
    rows = match(source, worksheet)
    unknown = sorted(set(delivered) - set(raws))
    if unknown:
        raise ValueError('--delivered names no captured order: ' + ', '.join(unknown))
    recorded = {}
    for item in mp:
        if item.get('processor_payment_id'):
            recorded.setdefault(str(item['ecwid_order_id']), []).append(item)
    found = {oid: receipts(row) for oid, row in rows.items()}
    receipt_users = Counter(key for items in found.values() for key in {r['key'] for r in items})
    identity_users = Counter(
        identity for oid in rows for identity in
        {r['payment_id'] for r in found[oid] if r['payment_id']}
        | {m['processor_payment_id'] for m in recorded.get(oid, [])})

    old = dispositions or {}
    entries = dict(old.get('orders', {}))
    ledger, open_orders, stale = {}, [], []
    for oid, row in sorted(rows.items()):
        raw = raws[oid]
        total = money(raw['total'], oid + ' total')
        payment, fulfillment = raw.get('paymentStatus'), raw.get('fulfillmentStatus')
        if (money(row['source_total']), row['source_payment_status'], row['source_fulfillment_status']) != (
                total, payment, fulfillment):
            raise ValueError('The capture differs from the worksheet; review order ' + oid)
        items = found[oid]
        if any(money(r['amount']) != total for r in items):
            raise ValueError('A receipt amount differs from the order total: ' + oid)
        kind = CLASSES.get(row['disposition'])
        if not kind:
            raise ValueError('Unknown worksheet disposition: ' + str(row['disposition']))
        flags = []
        if any(receipt_users[r['key']] > 1 for r in items):
            flags.append('receipt_also_listed_for_another_order')
        cards = [r for r in items if r['tender'] in CARD]
        if kind == 'strong_card_match':
            if len(cards) > 1 or any(receipt_users[r['key']] > 1 for r in cards):
                kind = 'ambiguous_card'
            elif not cards:
                kind = 'unverified'
        export = row.get('clover_csv_candidate') or {}
        if kind == 'refunded' and money(export.get('Refund Amount') or 0) != total:
            kind = 'unverified'
        identity = None
        if kind in ('strong_card_match', 'refunded') and len(cards) == 1:
            identities = {cards[0]['payment_id']} if cards[0]['payment_id'] else {
                m['processor_payment_id'] for m in recorded.get(oid, [])
                if m.get('processor_payment_amount') is not None
                and money(m['processor_payment_amount']) == total}
            if len(identities) == 1 and identity_users[next(iter(identities))] == 1:
                identity = next(iter(identities))
            elif identities:
                flags.append('processor_identity_not_unique')
        if recorded.get(oid) and kind not in ('strong_card_match', 'refunded'):
            flags.append('mushroomprocess_records_a_processor_payment')
        ledger[oid] = dict(classification=kind, total=str(total), payment=payment, fulfillment=fulfillment,
                           processor_payment_id=identity, flags=flags,
                           ecwid_transaction_reference=raw.get('externalTransactionId') or None,
                           receipts=[r['original'] for r in items],
                           mushroomprocess=recorded.get(oid, []), note=row.get('note', ''))

        entry = entries.get(oid, {})
        if entry and entry.get('order_sha') != digest(raw):
            entry = {}
            stale.append(oid)
        entry = dict(entry, order_sha=digest(raw), evidence_class=kind)

        def blank(name, field):
            return not str((entry.get(name) or {}).get(field) or '').strip()

        if blank('accounting', 'decision'):
            entry['accounting'] = dict(decision='deferred', reference=reference)
        if (payment, fulfillment) not in CLOSED and blank('open', 'decision'):
            if fulfillment in FULFILLED or oid in delivered:
                entry['open'] = dict(decision='fulfilled_outside_ecwid', reference=reference)
            else:
                open_orders.append(oid)
        if identity and kind == 'strong_card_match' and blank('payment', 'reference'):
            entry['payment'] = dict(tender='clover', date=cards[0]['date'], reference=identity)
        entries[oid] = entry

    merged = dict(old, orders=entries)
    merged['accounting_signoff_reference'] = str(old.get('accounting_signoff_reference') or '').strip() or reference
    merged.setdefault('policy', {'company': 'Dank Mushrooms, LLC', 'cash_account': '', 'clover_account': ''})
    summary = dict(orders=len(ledger), classifications=dict(Counter(e['classification'] for e in ledger.values())),
                   processor_identities=sum(bool(e['processor_payment_id']) for e in ledger.values()),
                   flags=dict(Counter(flag for e in ledger.values() for flag in e['flags'])),
                   needs_open_decision=open_orders, stale_decisions_replaced=stale)
    return merged, dict(reference=reference, worksheet_sha256=digest(worksheet),
                        sources=worksheet.get('sources', []), summary=summary, orders=ledger)
