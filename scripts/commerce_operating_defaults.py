#!/usr/bin/env python3
"""Prepare the ordinary commerce operating policy for review. Nothing here is installed or activated.

``plan`` compares the private policies in /etc/rootedops with the maintained operating defaults, prints the
exact changes and writes complete candidate files (0600) to a new directory. The operator reviews them, copies
them into place and activates each component with ``deploy_commerce_release_b.py activate``.
``status`` reports what is authorized and running, and any local systemd overrides that a reinstall must keep.

Only the settings listed here are compared. Every other value in a policy is copied unchanged and never shown.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'integrations/commerce'), str(ROOT / 'scripts')]
import completion_policy  # noqa: E402

UNITS = {
    'admission': ('commerce-order.json', 'commerce-order-worker-authorized', 'rootedops-order-admission'),
    'notifications': ('commerce-notifications.json', 'commerce-notifications-authorized', 'rootedops-commerce-notifications'),
    'stock': ('commerce-stock.json', 'commerce-stock-authorized', 'rootedops-stock-publisher'),
    'woo-scheduler': ('commerce-woo-scheduler.json', 'commerce-woo-scheduler-authorized', 'rootedops-woo-scheduler'),
}
LEGACY_STOCK = ('dank-woo-stock.timer', 'dank-woo-stock.service')
# Reported when off; turning them on is a separate reviewed decision with its own acceptance.
ORDER_DECISIONS = ('enabled', 'automation_enabled', 'automatic_capture')


def read(path):
    if not path.exists():
        return None
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError(f'{path} must be a private (0600) regular file')
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(f'{path} must contain a JSON object')
    return value


def defaults(config, zero_balance=None, paid=None, cash=None):
    """(candidates by file name, changes, notes)."""
    order, notices = read(config / 'commerce-order.json'), read(config / 'commerce-notifications.json')
    wanted, notes = {}, []
    if order is None:
        notes.append('commerce-order.json is missing: install the reviewed order policy first')
    else:
        wanted['commerce-order.json'] = dict(shipment_delivery_enabled=True, publication_enabled=False)
        if not order.get('woo_origin'):
            notes.append('commerce-order.json needs woo_origin before shipment delivery can be activated')
        for name in ORDER_DECISIONS:
            if order.get(name) is not True:
                notes.append(f'commerce-order.json keeps {name} off; that is a separate operator decision')
    if notices is None:
        notes.append('commerce-notifications.json is missing: install the reviewed notifications policy first')
    else:
        wanted['commerce-notifications.json'] = dict(enabled=True, send_delivered_email=True, send_collected_email=True)
        if zero_balance:
            wanted['commerce-notifications.json']['zero_balance_completion'] = zero_balance
        elif not (notices.get('zero_balance_completion') or {}).get('enabled'):
            notes.append('Zero-balance completion stays off: no reviewed policy was given')
        if 'zero_balance_completion_policy' in notices:
            wanted['commerce-notifications.json']['zero_balance_completion_policy'] = None
        if paid:
            start = notices.get('completion_start_iso') or paid.get('valid_from')
            wanted['commerce-notifications.json'].update(paid_completion=paid, complete_orders=True,
                                                         completion_start_iso=start)
        elif not (notices.get('paid_completion') or {}).get('enabled'):
            notes.append('Paid orders stay in processing until the operator completes them after the Clover review')
        if cash:
            wanted['commerce-notifications.json']['cash_completion'] = cash
        elif (((order or {}).get('routine_order_policy') or {}).get('cash') or {}).get('enabled') is True \
                and not (notices.get('cash_completion') or {}).get('enabled'):
            notes.append('Orders paid in cash stay in processing: no reviewed cash_completion policy was given')
    if order and order.get('inbox_database') and order.get('site_key', (notices or {}).get('site_key')):
        wanted['commerce-woo-scheduler.json'] = dict(
            version=1, enabled=True, site_key=order.get('site_key') or notices['site_key'], inbox_database=order['inbox_database'],
            redelivery=dict(enabled=True, grace_minutes=10, window_days=14))
        if order.get('isolated_target'):
            wanted['commerce-woo-scheduler.json']['isolated_target'] = order['isolated_target']
    candidates, changes = {}, []
    for name, values in wanted.items():
        current = read(config / name)
        candidate = dict(current or {})
        for key, value in values.items():
            if name == 'commerce-woo-scheduler.json' and current and key == 'redelivery':
                continue  # an installed schedule keeps its reviewed limits
            if candidate.get(key) != value:
                changes.append(dict(file=name, setting=key, current=candidate.get(key), proposed=value))
            if value is None:
                candidate.pop(key, None)
            else:
                candidate[key] = value
        candidates[name] = candidate
    if not (config / 'commerce-stock.json').exists():
        notes.append('commerce-stock.json is missing: the scoped stock publisher is not configured')
    if 'commerce-notifications.json' in candidates:
        completion_policy.load(candidates['commerce-notifications.json'])
        completion_policy.load_paid(candidates['commerce-notifications.json'])
        completion_policy.load_cash(candidates['commerce-notifications.json'])
    return candidates, changes, notes


def plan(config, output, zero_balance=None, paid=None, cash=None):
    candidates, changes, notes = defaults(config, zero_balance, paid, cash)
    changed = sorted({c['file'] for c in changes})
    output.mkdir(mode=0o700)
    files = {}
    for name in changed:
        body = json.dumps(candidates[name], indent=2).encode() + b'\n'
        fd = os.open(output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(body)
        files[name] = hashlib.sha256(body).hexdigest()
    return dict(changes=changes, candidates=files, directory=str(output), notes=notes, activated=False)


def _systemctl(*args, run=subprocess.run):
    return run(['systemctl', *args], text=True, capture_output=True, check=False).stdout.strip()


def status(config, run_dir=Path('/run/rootedops'), systemd=Path('/etc/systemd/system'), *, run=subprocess.run):
    report = {}
    for component, (policy, marker, unit) in UNITS.items():
        overrides = []
        for suffix in ('.service', '.timer'):
            directory = systemd / f'{unit}{suffix}.d'
            overrides += sorted(str(p) for p in directory.glob('*.conf')) if directory.is_dir() else []
            installed, source = systemd / f'{unit}{suffix}', ROOT / 'config/systemd' / f'{unit}{suffix}'
            if installed.exists() and installed.read_bytes() != source.read_bytes():
                overrides.append(f'{installed} differs from this checkout')
        ran = _systemctl('show', '-p', 'ExecMainExitTimestamp', '--value', unit + '.service', run=run)
        report[component] = dict(policy_installed=(config / policy).exists(), authorized=(run_dir / marker).exists(),
                                 timer=_systemctl('is-active', unit + '.timer', run=run),
                                 last_run=ran or None,
                                 last_result=_systemctl('show', '-p', 'Result', '--value', unit + '.service', run=run) if ran else None,
                                 local_overrides=overrides)
        timer = report[component]['timer']
        report[component]['attention'] = (
            f'Authorized but not running. Start it with: sudo systemctl start {unit}.timer'
            if report[component]['authorized'] and timer not in ('active', 'activating') else
            'The last run failed. Inspect: sudo journalctl -u ' + unit + '.service -n 50'
            if report[component]['authorized'] and report[component]['last_result'] not in (None, 'success') else None)
    order = read(config / 'commerce-order.json') or {}
    legacy = [u for u in LEGACY_STOCK if _systemctl('is-active', u, run=run) in ('active', 'activating')
              or _systemctl('is-enabled', u, run=run) == 'enabled']
    writers = (['stock component'] if report['stock']['authorized'] else []) + \
        (['order worker'] if order.get('publication_enabled') else []) + legacy
    return dict(components=report, stock_writers=writers, one_stock_writer=len(writers) <= 1,
                shipment_delivery_enabled=order.get('shipment_delivery_enabled') is True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('plan', 'status'))
    parser.add_argument('--config-dir', type=Path, default=Path('/etc/rootedops'))
    parser.add_argument('--run-dir', type=Path, default=Path('/run/rootedops'))
    parser.add_argument('--systemd-dir', type=Path, default=Path('/etc/systemd/system'))
    parser.add_argument('--output', type=Path, help='New private directory for the candidate files (plan)')
    parser.add_argument('--zero-balance-review', type=Path,
                        help='Private JSON file with the reviewed zero_balance_completion block (plan)')
    parser.add_argument('--paid-completion-review', type=Path,
                        help='Private JSON file with the reviewed paid_completion block (plan)')
    parser.add_argument('--cash-completion-review', type=Path,
                        help='Private JSON file with the reviewed cash_completion block (plan)')
    args = parser.parse_args()
    if args.command == 'status':
        report = status(args.config_dir, run_dir=args.run_dir, systemd=args.systemd_dir)
    else:
        if not args.output:
            parser.error('plan needs --output')
        report = plan(args.config_dir, args.output,
                      read(args.zero_balance_review) if args.zero_balance_review else None,
                      read(args.paid_completion_review) if args.paid_completion_review else None,
                      read(args.cash_completion_review) if args.cash_completion_review else None)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
