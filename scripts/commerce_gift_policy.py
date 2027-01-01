"""Render private worker and ERP settings from one approved gift batch manifest."""
import argparse
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from destination_jurisdiction import address_identity


def render(base, batch):
    if base.get('mode') != 'review' or base.get('enabled') is not True:
        raise ValueError('Use the existing approved multi-order intake configuration')
    if base.get('routine_order_policy', {}).get('enabled') or base.get('cash_accounting_config'):
        raise ValueError('Do not replace an active routine or cash accounting policy')
    dates = {key: batch[key] for key in ('valid_from', 'valid_through')}
    if date.fromisoformat(dates['valid_from']) > date.fromisoformat(dates['valid_through']):
        raise ValueError('Invalid gift policy dates')
    item_classes = batch['item_classes']
    allowed_classes = {'grocery_food', 'cultivation_supply', 'other_reviewed'}
    if not item_classes or set(item_classes.values()) - allowed_classes:
        raise ValueError('Supply approved ERP Item tax classifications')
    limit = Decimal(batch['max_discount'])
    if not limit.is_finite() or limit <= 0:
        raise ValueError('Supply a positive approved per-order discount limit')
    coupon, reference, method = (batch[key].strip() for key in ('coupon_code', 'review_reference', 'shipping_method'))
    if not coupon or coupon != coupon.lower() or not reference or not method.startswith('free_shipping:') or not method.split(':')[1].isdigit():
        raise ValueError('Supply a Woo coupon, accounting review and exact free-shipping method instance')
    policy_id = batch['policy_id'].strip()
    if not policy_id:
        raise ValueError('Supply a unique approved batch policy identity')
    shipping = base['draft_policy']['shipping_item']
    rules = {}
    for recipient in batch['destinations']:
        _, identity = address_identity(recipient['address'])
        evidence, source, freight, fee = (recipient[key].strip() for key in
            ('evidence_id', 'source_reference', 'freight_review_reference', 'fee_review_reference'))
        if identity in rules or not all((evidence, source, freight, fee)):
            raise ValueError('Each reviewed destination needs unique address and complete evidence')
        rules[identity] = dict(**dates, evidence_id=evidence, rounding='line', rates={},
            source_references=[source], freight_review_reference=freight,
            retail_delivery_fee=dict(disposition='not_due', review_reference=fee),
            shipping_methods=[method], classes={name: dict(rate_ids=[], zero_reason='zero_net_amount')
                                                for name in {*item_classes.values(), 'shipping'}})
    if not rules:
        raise ValueError('At least one destination review is required')
    site = base.get('site_key', 'danks.store')
    tax = dict(**dates, version=2, enabled=True, gift_only=True, policy_id=policy_id + '-checkout',
               site_key=site, address_basis='shipping', shipping_item=shipping,
               item_classes=item_classes, approved_coupons=[coupon], destinations=rules)
    routine = dict(enabled=True, version=1, gift_only=True, policy_id=policy_id,
                   tax_policy_id=tax['policy_id'], posting_date_basis='same_utc_checkout_and_paid_day')
    erp = dict(commerce_channel_tax_policy=tax, commerce_routine_order=dict(
        **routine, **dates, erp_site=batch['erp_site'], site_key=site,
        **{key: base['draft_policy'][key] for key in ('company', 'selling_price_list', 'guest_customer')},
        owner_distribution=dict(coupon_code=coupon, review_reference=reference, items=sorted(item_classes),
            max_discount=str(limit), destinations={key: rule['evidence_id'] for key, rule in rules.items()})))
    worker = dict(base, automation_enabled=True, automatic_capture=False, publication_enabled=False,
                  channel_tax_policy=tax, routine_order_policy=dict(routine, gift_coupon_code=coupon))
    return worker, erp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('worker_config', 'approved_batch', 'output_directory'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    for path in (args.worker_config, args.approved_batch, args.output_directory):
        if path.stat().st_mode & 0o077:
            parser.error('Inputs and output directory must be private')
    worker, erp = render(*(json.loads(path.read_text()) for path in (args.worker_config, args.approved_batch)))
    for name, value in (('worker.json', worker), ('erp-policy.json', erp)):
        with (args.output_directory / name).open('x', opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
            json.dump(value, handle, indent=2, sort_keys=True)


if __name__ == '__main__':
    main()
