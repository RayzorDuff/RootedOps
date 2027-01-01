#!/usr/bin/env python3
"""Idempotent private staging tool for reviewed Christmas / owner-distribution gift batches.

Extracts exact shipping method instances, coupon evidence, normalized destination
identities and product classifications from authenticated WooCommerce order exports
without inventing missing tax, freight, retail delivery fee or accounting approvals.

Outputs:
- `review-packet.json` (0600): single consolidated summary of extracted evidence and
  any outstanding human approvals required.
- When all approvals are present and valid, also writes `batch-manifest.json`,
  `worker.json`, and `erp-policy.json` (0600, atomic, idempotent) via
  `commerce_gift_policy.render()`.
"""
import argparse
from decimal import Decimal
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
from destination_jurisdiction import address_identity  # noqa: E402
from private_config import read_private_json  # noqa: E402
from commerce_gift_policy import render as render_gift_policy  # noqa: E402

REQUIRED_DESTINATION_APPROVALS = (
    'evidence_id',
    'source_reference',
    'freight_review_reference',
    'fee_review_reference',
)


def atomic_write_private_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def extract_shipping_method(order: dict) -> str:
    lines = order.get('shipping_lines') or []
    if len(lines) != 1:
        raise ValueError(f"Order {order.get('id')} must have exactly one shipping line")
    line = lines[0]
    method_id = str(line.get('method_id') or '').strip()
    instance_id = str(line.get('instance_id') or '').strip()
    if not method_id or not instance_id.isdigit():
        raise ValueError(f"Order {order.get('id')} missing exact shipping method instance")
    return f'{method_id}:{instance_id}'


def extract_coupons(order: dict) -> list:
    return sorted({
        str(c.get('code') or '').strip().lower()
        for c in (order.get('coupon_lines') or [])
        if str(c.get('code') or '').strip()
    })


def stage_gift_batch(orders: list, classifications: dict, worker_config: dict, *,
                     policy_id: str, erp_site: str, valid_from: str, valid_through: str,
                     coupon_code: str, max_discount: str, review_reference: str = '',
                     approvals: dict = None) -> dict:
    """Build consolidated review packet and (when complete) render worker + ERP gift configs."""
    approvals = approvals or {}
    dest_approvals = approvals.get('destinations') or {}
    coupon = coupon_code.strip().lower()
    limit = Decimal(max_discount)
    if not limit.is_finite() or limit <= 0:
        raise ValueError('max_discount must be positive')

    shipping_methods = set()
    item_classes = {}
    destinations_by_id = {}
    missing_decisions = []
    ineligible_orders = []
    included_orders = []

    for order in orders:
        oid = str(order.get('id') or '')
        total = Decimal(str(order.get('total', '0')))
        discount = Decimal(str(order.get('discount_total', '0')))
        coupons = extract_coupons(order)
        reasons = []
        if total != Decimal('0'):
            reasons.append('non_zero_payable_balance')
        if coupon not in coupons:
            reasons.append('coupon_mismatch')
        if discount > limit:
            reasons.append('exceeds_max_discount')
        try:
            method = extract_shipping_method(order)
        except ValueError:
            method = ''
            reasons.append('missing_shipping_method_instance')
        else:
            if not method.startswith('free_shipping:'):
                reasons.append('non_free_shipping_method')
        if reasons:
            ineligible_orders.append(dict(order_id=oid, reasons=reasons))
            continue

        shipping_methods.add(method)
        shipping = order.get('shipping') or {}
        _, identity = address_identity(shipping)
        if identity not in destinations_by_id:
            approved = dest_approvals.get(identity) or {}
            missing_fields = [f for f in REQUIRED_DESTINATION_APPROVALS if not str(approved.get(f) or '').strip()]
            if missing_fields:
                missing_decisions.append(dict(
                    kind='destination_approval',
                    destination_identity=identity,
                    state=shipping.get('state'),
                    postcode=shipping.get('postcode'),
                    missing_fields=missing_fields,
                ))
            destinations_by_id[identity] = dict(
                destination_identity=identity,
                address={k: shipping.get(k, '') for k in ('address_1', 'address_2', 'city', 'state', 'postcode', 'country')},
                **{f: str(approved.get(f) or '').strip() for f in REQUIRED_DESTINATION_APPROVALS},
            )

        for line in order.get('line_items') or []:
            sku = str(line.get('sku') or '').strip()
            erp_item = str(line.get('erp_item_code') or sku).strip()
            if not erp_item:
                missing_decisions.append(dict(kind='missing_item_identity', order_id=oid))
                continue
            cls = classifications.get(erp_item)
            if cls not in ('grocery_food', 'cultivation_supply', 'other_reviewed'):
                missing_decisions.append(dict(kind='item_classification_review', erp_item_code=erp_item))
            else:
                item_classes[erp_item] = cls

        included_orders.append(oid)

    if len(shipping_methods) > 1:
        missing_decisions.append(dict(kind='multiple_shipping_methods', methods=sorted(shipping_methods)))
    elif not shipping_methods:
        missing_decisions.append(dict(kind='no_eligible_orders'))
    if not review_reference.strip():
        missing_decisions.append(dict(kind='accounting_review_reference',
                                      detail='Explicit owner_distribution accounting review_reference required'))

    ready = (not missing_decisions) and bool(included_orders)
    packet = dict(
        policy_id=policy_id,
        treatment='owner_distribution',
        coupon_code=coupon,
        valid_from=valid_from,
        valid_through=valid_through,
        max_discount=str(limit),
        review_reference=review_reference.strip() or None,
        shipping_methods=sorted(shipping_methods),
        included_order_ids=sorted(included_orders),
        ineligible_orders=ineligible_orders,
        item_classes=item_classes,
        destination_identities=sorted(destinations_by_id),
        missing_decisions=missing_decisions,
        ready_to_render=ready,
    )

    rendered = None
    if ready:
        batch = dict(
            policy_id=policy_id,
            erp_site=erp_site,
            valid_from=valid_from,
            valid_through=valid_through,
            coupon_code=coupon,
            review_reference=review_reference.strip(),
            shipping_method=next(iter(shipping_methods)),
            max_discount=str(limit),
            item_classes=item_classes,
            destinations=[
                {k: v for k, v in destinations_by_id[ident].items() if k != 'destination_identity'}
                for ident in sorted(destinations_by_id)
            ],
        )
        worker, erp = render_gift_policy(worker_config, batch)
        rendered = dict(batch_manifest=batch, worker=worker, erp=erp)
    return dict(review_packet=packet, rendered=rendered)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--orders', type=Path, required=True)
    parser.add_argument('--classifications', type=Path, required=True)
    parser.add_argument('--worker-config', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--approvals', type=Path)
    parser.add_argument('--policy-id', required=True)
    parser.add_argument('--erp-site', required=True)
    parser.add_argument('--valid-from', required=True)
    parser.add_argument('--valid-through', required=True)
    parser.add_argument('--coupon-code', required=True)
    parser.add_argument('--max-discount', required=True)
    parser.add_argument('--review-reference', default='')
    args = parser.parse_args()

    if args.output_dir.exists() and (stat.S_IMODE(args.output_dir.stat().st_mode) & 0o077):
        parser.error('Output directory must be private (0700)')
    orders = read_private_json(args.orders)
    classifications = read_private_json(args.classifications)
    worker_config = read_private_json(args.worker_config)
    approvals = read_private_json(args.approvals) if args.approvals else {}

    result = stage_gift_batch(
        orders, classifications, worker_config,
        policy_id=args.policy_id, erp_site=args.erp_site,
        valid_from=args.valid_from, valid_through=args.valid_through,
        coupon_code=args.coupon_code, max_discount=args.max_discount,
        review_reference=args.review_reference, approvals=approvals,
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(args.output_dir, 0o700)
    atomic_write_private_json(args.output_dir / 'review-packet.json', result['review_packet'])
    if result['rendered']:
        atomic_write_private_json(args.output_dir / 'batch-manifest.json', result['rendered']['batch_manifest'])
        atomic_write_private_json(args.output_dir / 'worker.json', result['rendered']['worker'])
        atomic_write_private_json(args.output_dir / 'erp-policy.json', result['rendered']['erp'])
    print(json.dumps(dict(
        ready_to_render=result['review_packet']['ready_to_render'],
        included_orders=len(result['review_packet']['included_order_ids']),
        missing_decisions=len(result['review_packet']['missing_decisions']),
    ), sort_keys=True))


if __name__ == '__main__':
    main()
