"""Compile private normalized history evidence and apply only to isolated adapters."""
from datetime import date
from decimal import Decimal
import json
from commerce_history_cutover import compile_orders, digest, money


def required(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError('Missing or ambiguous reviewed identity')
    return value


def prepare(source, woo, erp, review):
    plans = compile_orders(source, woo, erp, complete=True)
    policy = review['policy']
    if not plans or set(review['orders']) != {p['id'] for p in plans}:
        raise ValueError('Review every order exactly once')
    for key in ('company', 'receivable', 'income', 'shipping', 'tax', 'woo_site', 'erp_site'):
        required(policy[key])
    if policy['currency'] != 'USD' or review['archive_sha256'] != digest(source):
        raise ValueError('Archive or currency changed')
    raw = {str(r['id']): r for r in source['orders']}
    seen = set()
    for plan in plans:
        order = raw[plan['id']]
        row = review['orders'][plan['id']]
        prior = row.get('prior')
        hits = (plan['source_key'] in review['prior_receipts'],
                plan['source_key'] in woo['history_keys'], plan['erp_key'] in erp['history_keys'])
        if any(hits) or prior is not None:
            if not all(hits) or not prior:
                raise ValueError('Prior history requires destination reconciliation')
            if (woo['history_keys'].count(plan['source_key']) != 1
                    or erp['history_keys'].count(plan['erp_key']) != 1
                    or review['prior_receipts'].count(plan['source_key']) != 1
                    or woo['readback'][plan['source_key']] != prior['woo_id']
                    or erp['readback'][plan['erp_key']] != prior['sales_order']
                    or prior['verified'] is not True or prior['source_hash'] != digest(order)):
                raise ValueError('Prior destination or evidence mismatch')
            for key in ('payload_hash', 'draft_hash'):
                if len(required(prior[key])) != 64:
                    raise ValueError('Missing prior fingerprint')
            plan['prior'] = prior
        if (order['currency'] != policy['currency'] or row['accounting_matches'] != []
                or row['mp_disposition'] != 'history_only' or row['reviewed'] is not True):
            raise ValueError('Reconcile existing accounting, currency and physical work')
        if (row['woo_id'], row['customer']) != (plan['woo_customer_id'], plan['erp_customer']):
            raise ValueError('Customer crosswalk changed')
        if row['woo_id'] and erp['woo_customers'].get(str(row['woo_id'])) != row['customer']:
            raise ValueError('Verified account link required')
        plan['number'] = required(str(order.get('orderNumber') or ''))
        plan['status'] = 'cancelled' if plan['source_payment'] == 'CANCELLED' else 'on-hold'
        total = money(plan['total'])
        refund = money(plan['reported_refund'])
        payment = plan['source_payment']
        fulfilled = plan['source_fulfillment'] in ('DELIVERED', 'SHIPPED')
        if payment == 'AWAITING_PAYMENT' and fulfilled:
            if row.get('balance_decision') != 'confirmed_outstanding' or not required(row.get('balance_evidence')):
                raise ValueError('Delivered order requires independent payment or balance evidence')
        if ((payment == 'REFUNDED' and not 0 < refund == total)
                or (payment == 'PARTIALLY_REFUNDED' and not 0 < refund < total)
                or (refund and payment not in ('REFUNDED', 'PARTIALLY_REFUNDED'))):
            raise ValueError('Refund evidence differs')
        day = plan['created'][:10]
        documents = []
        plan['drafts'] = documents
        if plan['source_fulfillment'] not in ('SHIPPED', 'DELIVERED', 'WILL_NOT_DELIVER',
                'AWAITING_PROCESSING', 'PROCESSING', 'READY_FOR_PICKUP', 'PARTIALLY_SHIPPED'):
            raise ValueError('Unclassified fulfillment requires review')
        if payment == 'CANCELLED':
            if fulfilled or row['events']:
                raise ValueError('Reconcile cancellation')
            continue
        kind = 'Sales Invoice' if fulfilled or refund else 'Sales Order'
        items = []
        for line, original in zip(plan['lines'], order['items']):
            mapping = row['lines'][line['id']]
            if (line['create_item'] or not line['woo_product_id']
                    or mapping['item'] != line['erp_item'] or mapping['woo'] != line['woo_product_id']
                    or mapping['variation'] != original.get('combinationId')):
                raise ValueError('Resolve item or variation mapping')
            line['variation'] = mapping['variation']
            items.append(dict(item_code=line['erp_item'], qty=line['quantity'], rate=line['rate'],
                              uom=required(mapping['uom']), income_account=policy['income']))
        charges = [dict(charge_type='Actual', account_head=policy[key], description=key,
                        tax_amount=plan[key]) for key in ('shipping', 'tax') if money(plan[key])]
        sale = dict(doctype=kind, company=policy['company'], customer=plan['erp_customer'],
                    currency='USD', items=items, taxes=charges, ignore_pricing_rule=1,
                    disable_rounded_total=1, docstatus=0, remarks='History only ' + plan['source_key'])
        if kind == 'Sales Invoice':
            sale.update(posting_date=day, update_stock=0, debit_to=policy['receivable'])
        else:
            sale.update(transaction_date=day, delivery_date=day)
        if not prior or kind != 'Sales Order':
            documents.append(sale)
        expected = [] if payment == 'AWAITING_PAYMENT' else [('payment', total)]
        if refund:
            expected.append(('refund', refund))
        if len(expected) != len(row['events']):
            raise ValueError('Tender evidence required')
        for (event, amount), evidence in zip(expected, row['events']):
            tender = evidence['tender']
            ref = required(evidence['reference'])
            key = (tender, ref)
            posted = date.fromisoformat(evidence['date']).isoformat()
            if (event != evidence['kind'] or key in seen or money(evidence['amount']) != amount
                    or not amount or posted < day or tender not in ('cash', 'clover')):
                raise ValueError('Reconcile payment identity, amount or date')
            seen.add(key)
            if event == 'refund' and tender != row['events'][0]['tender']:
                raise ValueError('Changed refund tender requires review')
            day = posted
            plan[event + '_reference'] = ref
            account = required(policy[tender])
            reverse = event == 'refund'
            if reverse:
                # No inferred tax allocation. Credit notes need invoice linkage after submission.
                documents.append(dict(doctype='Credit review', amount=str(amount), posting_date=day,
                                      original=plan['erp_key'], docstatus=0))
            documents.append(dict(doctype='Payment Entry', company=policy['company'], docstatus=0,
                payment_type='Pay' if reverse else 'Receive', party_type='Customer', party=plan['erp_customer'],
                paid_from=account if reverse else policy['receivable'],
                paid_to=policy['receivable'] if reverse else account, paid_amount=str(amount),
                received_amount=str(amount), reference_no=ref, reference_date=day, posting_date=day))
        for doc in documents:
            if doc.get('posting_date', doc.get('transaction_date')) not in policy['open_dates']:
                raise ValueError('Posting period requires review')
    return dict(schema=1, inputs=digest([source, woo, erp, review]), orders=plans)


def apply(inputs, approved, destinations):
    packet = prepare(*inputs)
    if digest(packet) != approved:
        raise ValueError('Stale review')
    receipts = []
    for row in packet['orders']:
        for name, key in [('woo', 'source_key'), ('erp', 'erp_key')]:
            if name == 'woo' and row.get('prior'):
                receipts.append((name, row[key], row['prior']['woo_id']))
                continue
            target = destinations[name]
            if target.isolated is not True:
                raise ValueError('Disposable targets only')
            payload = json.loads(json.dumps(row))
            current = target.read(row[key])
            if current is None:
                target.insert(row[key], payload)
                current = target.read(row[key])
            if current != row:
                raise ValueError('Destination differs from review')
            receipts.append((name, row[key], digest(current)))
    return receipts


def main():
    import argparse
    from pathlib import Path
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--approved')
    args = parser.parse_args()
    root = args.directory
    os.umask(0o077)
    paths = [root / (name + '.json') for name in ('source', 'woo', 'erp', 'review')]
    if any(p.is_symlink() or p.stat().st_mode & 0o077 for p in [root, *paths]):
        raise ValueError('Private input directory and files required')
    packet = prepare(*(json.loads(p.read_text()) for p in paths))
    path = root / 'packet.json'
    if args.approved:
        if digest(packet) != args.approved or json.loads(path.read_text()) != packet:
            raise ValueError('Stale review')
    else:
        with path.open('x') as stream:
            json.dump(packet, stream, indent=2)
    print(len(packet['orders']), digest(packet))


if __name__ == '__main__':
    main()
