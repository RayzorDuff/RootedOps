"""Complete a reviewed list of delivered Woo orders that predate the standing completion policies.

``preview`` changes nothing and prints a confirmation digest. ``apply`` repeats the preview and continues only
when the digest still matches. Each order then goes through the same code as the unattended worker: the
installed paid, cash or zero-balance policy, MushroomProcess evidence, package receipts and, for card orders, a
Clover read made just before signing. A cash order needs the receipt that ERPNext posted, never Clover. The only difference is that the policy start date is ignored for the
listed orders. Policy exceptions, treatments and end dates still apply. ``verify`` reads the result back.
"""
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import re

import completion_policy
import paid_completion
import shipment_notifications as notifications
import zero_balance_completion
from completion_clearance import (CASH_SCOPE, PAID_SCOPE, authorize_cash_policy, authorize_paid_policy,
                                  authorize_zero_balance_policy, cash_key, paid_key, zero_balance_key)

EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)
READY = ('complete', 'repair_local_claim')
# Woo's policy check, signing scope, its key, and the payment reference the order must carry.
MODES = dict(zero_balance=('zero_balance_check', 'zero-balance-v1', zero_balance_key, None),
             paid=('paid_completion_check', PAID_SCOPE, paid_key, 'processor_payment_id'),
             cash=('cash_completion_check', CASH_SCOPE, cash_key, 'cash_receipt_id'))


def read_manifest(value):
    if (not isinstance(value, dict)
            or set(value) != {'version', 'orders', 'suppress_email', 'reviewer', 'reference'}
            or value['version'] != 1 or type(value['suppress_email']) is not bool):
        raise ValueError('Manifest needs version 1, orders, suppress_email, reviewer and reference')
    orders = value['orders']
    if (not isinstance(orders, list) or not 1 <= len(orders) <= 200 or len(set(map(str, orders))) != len(orders)
            or not all(isinstance(o, str) and re.fullmatch('[1-9][0-9]*', o) for o in orders)):
        raise ValueError('orders must list 1 to 200 distinct order IDs as strings')
    if not all(isinstance(value[k], str) and value[k].strip() and 'REPLACE' not in value[k]
               for k in ('reviewer', 'reference')):
        raise ValueError('reviewer and reference are required')
    return value


def _check(db, records, order_id, loaded, *, manifest, policies, origin, cutoff_iso, authorize_paid, now):
    """One order: what apply would do, or why it will not."""
    row = dict(order_id=order_id, action='exception')

    def stop(reason):
        return dict(row, reason=reason)

    if order_id not in loaded:
        return stop('not_eligible_or_unreadable')  # Absent, refunded, disputed, cancelled or before the cutoff.
    snap, remote = loaded[order_id]
    mode = snap['payment_mode']
    row.update(mode=mode, total=snap['total'])
    if remote.get('order_status') == 'completed':
        outcome = notifications.saved_completion(db, order_id, remote, False)
        if outcome == 'already_completed':
            return dict(row, action='already_completed')
        if outcome == 'repair_local_claim':
            return dict(row, action=outcome)
        return stop(outcome)
    if remote.get('completion_state') != 'pending':
        return stop('woo_partial_completion')
    policy = policies.get(mode)
    if policy is None:
        return stop(f'{mode}_policy_not_installed')
    try:
        completion_policy.require_current(policy, now)
    except completion_policy.PolicyInactive as reason:
        return stop(str(reason))
    if order_id in policy['exceptions']:
        return stop('policy_exception')
    if manifest['suppress_email'] and remote.get('completion_email_suppression') is not True:
        return stop('woo_plugin_cannot_suppress_email')
    if mode == 'zero_balance':
        if records is None or not records.available():
            return stop('completion_records_unavailable')
        checked = records.evidence(order_id)
        if checked.get('ready') is not True:
            return stop(checked.get('reason') or 'evidence_unavailable')
        if checked['evidence']['treatment'] not in policy['treatments']:
            return stop('policy_treatment')
    elif not snap.get('payment_digest') or not snap.get(MODES[mode][3]):
        return stop('payment_evidence_required')
    event, sent, _ = notifications.ready_completion(snap, remote, cutoff_iso)
    if event is None:
        return stop('delivery_or_package_receipts')
    field, scope, key, _ = MODES[mode]
    if remote.get(field) != completion_policy.site_check(policy['policy_id'], key(), scope):
        return stop('woo_policy_not_ready')
    if mode == 'paid':
        try:  # Reads Clover. The signature is discarded.
            authorize_paid(event, remote['order_number'], snap['processor_payment_id'], snap['total'], origin, sent,
                           policy=policy)
        except (ValueError, KeyError):
            return stop('payment_review')
        except (OSError, RuntimeError):
            return stop('clover_unavailable')
    return dict(row, action='complete', evidence_sha256=event['evidence_sha256'], terminal_email_sent=sent,
                completion_email='already_sent' if sent else 'suppressed' if manifest['suppress_email'] else 'will_send')


def preview(db, records, loaded_orders, *, manifest, policies, origin, cutoff_iso,
            authorize_paid=authorize_paid_policy, now=None):
    loaded = {snap['order_id']: (snap, remote) for snap, remote in loaded_orders}
    rows = [_check(db, records, order_id, loaded, manifest=manifest, policies=policies, origin=origin,
                   cutoff_iso=cutoff_iso, authorize_paid=authorize_paid, now=now) for order_id in manifest['orders']]
    bound = dict(manifest=manifest, rows=rows,
                 policies={mode: policy and policy['sha256'] for mode, policy in policies.items()})
    ready = [row for row in rows if row['action'] in READY]
    return dict(orders=rows, ready=len(ready), already_completed=sum(r['action'] == 'already_completed' for r in rows),
                exceptions=sum(r['action'] == 'exception' for r in rows),
                ready_total=f"{sum(round(float(r['total']) * 100) for r in ready) / 100:.2f}",
                confirm=hashlib.sha256(json.dumps(bound, sort_keys=True, separators=(',', ':')).encode()).hexdigest())


def apply(db, records, loaded_orders, *, plan, confirm, manifest, policies, origin, cutoff_iso, deliver, reconcile,
          authorize_paid=authorize_paid_policy, authorize_zero=authorize_zero_balance_policy,
          authorize_cash=authorize_cash_policy, now=None):
    if confirm != plan['confirm']:
        raise notifications.NotificationBlocked('The orders changed or the digest is wrong. Run the preview again.')
    loaded = {snap['order_id']: (snap, remote) for snap, remote in loaded_orders}
    suppress = manifest['suppress_email']
    results = []
    for row in plan['orders']:
        if row['action'] not in READY:
            continue
        order_id = row['order_id']
        snap, remote = loaded[order_id]
        try:
            if row['action'] == 'repair_local_claim':
                outcome = notifications.saved_completion(db, order_id, remote, True)
                results.append(dict(order_id=order_id, completion='completed' if outcome == 'local_claim_repaired'
                                    else 'review', reason=outcome))
                continue
            # Only the start date is lifted, only in memory, only for this listed order. The digest is unchanged.
            policy = dict(policies[row['mode']], start=EPOCH)
            common = dict(policy=policy, origin=origin, cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile,
                          now=now)
            if row['mode'] == 'paid':
                results.append(paid_completion.complete(
                    db, snap, remote, authorize=partial(authorize_paid, suppress_email=suppress), **common))
            elif row['mode'] == 'cash':
                results.append(paid_completion.complete_cash(
                    db, snap, remote, authorize=partial(authorize_cash, suppress_email=suppress), **common))
            else:
                common['policy'] = dict(policy, reviewer=manifest['reviewer'], review_reference=manifest['reference'])
                results.append(zero_balance_completion.complete(
                    db, records, snap, remote, authorize=partial(authorize_zero, suppress_email=suppress), **common))
        except Exception as error:  # One failed order is reported and does not stop the others.
            results.append(dict(order_id=order_id, completion='review', reason=type(error).__name__))
    return results


def main(argv=None):
    import argparse
    import os
    from pathlib import Path
    import sqlite3

    import psycopg

    from private_config import read_private_json
    from runtime_authorization import require as require_authorization

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('preview', 'apply', 'verify'))
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--authorization', required=True, type=Path)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--ledger', required=True, type=Path)
    parser.add_argument('--confirm', help='Digest printed by the preview')
    args = parser.parse_args(argv)
    if (args.command == 'apply') != bool(args.confirm):
        parser.error('--confirm is required for apply and only for apply')

    cfg = read_private_json(args.config, expected_credential_names={'commerce-notifications.json'})
    require_authorization(args.authorization, args.config, ('notifications',))
    manifest = read_manifest(read_private_json(args.manifest, expected_credential_names={'historical-manifest.json'}))
    policies = dict(paid=completion_policy.load_paid(cfg), cash=completion_policy.load_cash(cfg),
                    zero_balance=completion_policy.load(cfg))
    if cfg.get('site_key') != 'danks.store' or cfg.get('isolated_target') or cfg.get('enabled') is not True:
        parser.error('The enabled production notifications policy is required')
    origin = notifications._validate_woo_origin(cfg.get('woo_origin', ''))
    deliver, reconcile = notifications.woo_event_transport(origin, os.environ['WOO_AUTHORIZATION'])
    db = sqlite3.connect(args.ledger.resolve().as_uri() + '?mode=' + ('rw' if args.command == 'apply' else 'ro'),
                         uri=True)
    try:
        with psycopg.connect(os.environ['COMMERCE_LIVE_MP_DSN']) as pg, notifications._audit_connection() as audit:
            pg.read_only = True
            records = zero_balance_completion.Records(audit, cfg['site_key'])

            def load():
                return notifications._load_order_snapshots(pg, cfg, origin, os.environ['WOO_AUTHORIZATION'],
                                                           order_ids=manifest['orders'])

            def plan_for(loaded):
                return preview(db, records, loaded, manifest=manifest, policies=policies, origin=origin,
                               cutoff_iso=cfg['cutoff_iso'])

            loaded = load()
            plan = plan_for(loaded)
            report = dict(command=args.command, reference=manifest['reference'], **plan)
            if args.command == 'apply':
                report['results'] = apply(db, records, loaded, plan=plan, confirm=args.confirm, manifest=manifest,
                                          policies=policies, origin=origin, cutoff_iso=cfg['cutoff_iso'],
                                          deliver=deliver, reconcile=reconcile)
                after = plan_for(load())
                report.update(orders=after['orders'], already_completed=after['already_completed'],
                              exceptions=after['exceptions'], ready=after['ready'])
                report.pop('confirm')
            report['verified'] = report['already_completed'] == len(manifest['orders'])
            print(json.dumps(report, indent=2))
            if args.command != 'preview' and not report['verified']:
                raise SystemExit(1)
    finally:
        db.close()


if __name__ == '__main__':
    main()
