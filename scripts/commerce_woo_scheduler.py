#!/usr/bin/env python3
"""Keep WooCommerce background work moving on a shop without visitors.

WordPress runs its scheduled work only when somebody opens a page, and WooCommerce sends each order webhook
once, from that same queue. On a quiet shop an order can therefore wait, and one lost delivery is never
repeated. This worker:

* runs the due WordPress and WooCommerce actions in the reviewed container;
* compares recent WooCommerce orders with the durable order inbox (read only) and asks WooCommerce to send
  its own signed webhook again for a change that never arrived;
* turns the order webhook on again after such a delivery succeeds, if WooCommerce had disabled it because of
  repeated failures.

It holds no payment, ERPNext or WooCommerce API credential and creates no order data. The receiver checks the
signature and ignores duplicates. A restored host defines DISABLE_WP_CRON, and the worker then refuses to run.
"""
import argparse
import base64
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from isolated_target import resolve, verify_database  # noqa: E402

MAX_ATTEMPTS = 5
BATCH = 20
FIELDS = {'version', 'enabled', 'site_key', 'inbox_database', 'isolated_target', 'redelivery'}
REDELIVERY = {'enabled', 'grace_minutes', 'window_days'}

PHP = r'''<?php
$input = json_decode(base64_decode('__INPUT__'), true, 16, JSON_THROW_ON_ERROR);
// This load must not start WP-Cron itself: that takes the one-minute cron lock and then depends on a request the
// shop sends to its own public address. Where that request fails, repeated loads would hold the lock forever.
$_GET['doing_wp_cron'] = 'rootedops';
require 'wp-load.php';
if (untrailingslashit(get_option('home')) !== $input['home'] || !function_exists('WC'))
    throw new RuntimeException('Reviewed WooCommerce site required');
$hooks = array();
$ids = WC_Data_Store::load('webhook')->search_webhooks(array('limit' => -1));
foreach ($ids as $id) {
    $w = wc_get_webhook($id);
    if ($w && str_ends_with((string) wp_parse_url($w->get_delivery_url(), PHP_URL_PATH), '/webhooks/woocommerce/' . $input['site_key'])) $hooks[] = $w;
}
$out = array('cron_disabled' => defined('DISABLE_WP_CRON') && DISABLE_WP_CRON);
if ($input['step'] === 'run' && !$out['cron_disabled']) {
    // The WooCommerce queue claims its actions in the database, so a second runner is safe.
    $out['actions'] = ActionScheduler::runner()->run('WP Cron');
    $ready = wp_get_ready_cron_jobs();
    $out['cron_overdue_seconds'] = $ready ? max(0, time() - (int) min(array_keys($ready))) : 0;
    $lock = (float) get_transient('doing_cron');
    // A lock is honoured for a minute, unless events have been due for so long that its holder is not working.
    $run_cron = $ready && ($lock + WP_CRON_LOCK_TIMEOUT <= microtime(true) || $out['cron_overdue_seconds'] > 300);
    $out['cron_run'] = (bool) $run_cron;
} elseif ($input['step'] === 'orders') {
    $out['overdue_actions'] = (int) ActionScheduler::store()->query_actions(array('status' => 'pending',
        'date' => as_get_datetime_object('-10 minutes'), 'date_compare' => '<='), 'count');
    $cutoff = defined('ROOTEDOPS_MP_WOO_CUTOFF') && is_int(ROOTEDOPS_MP_WOO_CUTOFF) ? ROOTEDOPS_MP_WOO_CUTOFF : PHP_INT_MAX;
    $out['orders'] = array();
    foreach (wc_get_orders(array('type' => 'shop_order', 'limit' => 200, 'orderby' => 'modified', 'order' => 'DESC',
            'date_modified' => $input['after'] . '...' . $input['before'],
            'status' => array('processing', 'completed', 'on-hold', 'cancelled', 'refunded', 'failed'))) as $order) {
        if (!$order->get_date_created() || $order->get_date_created()->getTimestamp() < $cutoff) continue;
        $out['orders'][] = array('id' => (string) $order->get_id(), 'modified' => $order->get_date_modified()->getTimestamp());
    }
} elseif ($input['step'] === 'redeliver') {
    $hook = null;
    foreach ($hooks as $w) {
        if ($w->get_topic() !== 'order.updated' || $w->get_status() === 'paused') continue;
        // WooCommerce disables a webhook after repeated failures. One that a person disabled stays disabled.
        if ($w->get_status() === 'disabled' && $w->get_failure_count() <= 5) continue;
        $hook = $w;
        break;
    }
    $out['redelivered'] = array();
    $out['webhook'] = $hook ? $hook->get_id() : null;
    $was_disabled = $hook && $hook->get_status() === 'disabled';
    $code = 0;
    add_action('woocommerce_webhook_delivery', function ($request, $response) use (&$code) {
        $code = (int) wp_remote_retrieve_response_code($response);
    }, 10, 2);
    foreach ($hook ? $input['ids'] : array() as $id) {
        $code = 0;
        $hook->deliver((int) $id);
        $ok = $code >= 200 && $code < 300;
        $out['redelivered'][] = array('id' => (string) $id, 'ok' => $ok);
        if (!$ok) break;
        if ($was_disabled) {
            $hook->set_status('active');
            $hook->save();
            $was_disabled = false;
            $out['webhook_enabled_again'] = true;
        }
    }
}
$out['webhooks'] = array_map(function ($w) {
    return array('id' => $w->get_id(), 'topic' => $w->get_topic(), 'status' => $w->get_status(), 'failures' => $w->get_failure_count());
}, $hooks);
echo "\nROOTEDOPS-RESULT:" . wp_json_encode($out) . "\n";
if (!empty($run_cron)) {
    $doing_wp_cron = sprintf('%.22F', microtime(true));
    set_transient('doing_cron', $doing_wp_cron);
    require ABSPATH . 'wp-cron.php';
}
'''


class Refused(ValueError):
    """The run is not safe or not reviewed."""


def validate(config):
    """Reviewed settings only; returns the destination this configuration may use."""
    redelivery = config.get('redelivery') if isinstance(config, dict) else None
    if (not isinstance(redelivery, dict) or set(config) - FIELDS or set(redelivery) != REDELIVERY
            or config.get('version') != 1 or config.get('enabled') is not True
            or not isinstance(config.get('site_key'), str) or not isinstance(config.get('inbox_database'), str)
            or type(redelivery['enabled']) is not bool
            or type(redelivery['grace_minutes']) is not int or not 5 <= redelivery['grace_minutes'] <= 1440
            or type(redelivery['window_days']) is not int or not 1 <= redelivery['window_days'] <= 30):
        raise Refused('An enabled, complete WooCommerce scheduler configuration is required')
    dest = resolve(config)
    if not dest.wordpress_container:
        raise Refused('The isolated target declares no WordPress container')
    return dest


def wordpress(dest, step, *, run=subprocess.run, **values):
    payload = base64.b64encode(json.dumps(dict(values, step=step, home=dest.woo_origin)).encode()).decode()
    result = run(['docker', 'exec', '-i', '--user', 'www-data', '-w', '/var/www/html', dest.wordpress_container, 'php'],
                 input=PHP.replace('__INPUT__', payload), text=True, capture_output=True, timeout=120)
    line = [x for x in result.stdout.splitlines() if x.startswith('ROOTEDOPS-RESULT:')]
    if result.returncode or len(line) != 1:
        raise RuntimeError(f'WooCommerce {step} check failed')
    return json.loads(line[0].partition(':')[2])


def missing_receipts(db, site, orders):
    """Orders whose latest WooCommerce change has no receipt in the durable inbox."""
    if not orders:
        return []
    received = dict(db.execute("""SELECT external_order_id, max(revision) FROM commerce_inbox
        WHERE provider = 'woocommerce' AND site_key = %s AND external_order_id = ANY(%s)
        GROUP BY external_order_id""", (site, [o['id'] for o in orders])).fetchall())
    return [o for o in orders if received.get(o['id'], 0) < o['modified']]


def due(missing, attempts):
    """Oldest change first, a bounded number of attempts for each change."""
    rows = [o for o in missing if attempts.get(f"{o['id']}:{o['modified']}", 0) < MAX_ATTEMPTS]
    return sorted(rows, key=lambda o: o['modified'])[:BATCH]


def connect_inbox(dest, config):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    dsn = os.environ['COMMERCE_OPERATOR_INBOX_DSN']
    info = conninfo_to_dict(dsn)
    if info.get('dbname') != config['inbox_database']:
        raise Refused('Unexpected order inbox database')
    db = psycopg.connect(dsn, connect_timeout=10, options='-c statement_timeout=20000 -c default_transaction_read_only=on')
    try:
        verify_database(dest, info, db)
    except Exception:
        db.close()
        raise
    return db


def cycle(config, dest, state, *, connect=connect_inbox, run=subprocess.run, now=None):
    now = int((now or datetime.now(timezone.utc)).timestamp())
    settings = config['redelivery']
    ran = wordpress(dest, 'run', site_key=config['site_key'], run=run)
    if ran['cron_disabled']:
        raise Refused('DISABLE_WP_CRON is set in WordPress: this is a restored or fenced site')
    report = dict(actions=ran['actions'], cron_run=ran['cron_run'], cron_overdue_seconds=ran['cron_overdue_seconds'], attention=[])
    found = wordpress(dest, 'orders', site_key=config['site_key'], run=run, after=now - settings['window_days'] * 86400,
                      before=now - settings['grace_minutes'] * 60)
    report.update(overdue_actions=found['overdue_actions'], webhooks=found['webhooks'])
    with connect(dest, config) as db:
        missing = missing_receipts(db, config['site_key'], found['orders'])
    path = state / 'redelivery.json'
    saved = json.loads(path.read_text()) if path.is_file() else {}
    # Forget changes that arrived or were replaced by a newer one.
    current = {f"{o['id']}:{o['modified']}" for o in missing}
    attempts = {key: count for key, count in saved.items() if key in current}
    selected = due(missing, attempts) if settings['enabled'] else []
    report.update(missing_receipts=len(missing), redelivered=[])
    if selected:
        for order in selected:
            key = f"{order['id']}:{order['modified']}"
            attempts[key] = attempts.get(key, 0) + 1
        path.write_text(json.dumps(attempts))
        sent = wordpress(dest, 'redeliver', site_key=config['site_key'], ids=[o['id'] for o in selected], run=run)
        report.update(redelivered=sent['redelivered'], webhooks=sent['webhooks'])
        if sent.get('webhook_enabled_again'):
            report['webhook_enabled_again'] = True
        if sent['webhook'] is None:
            report['attention'].append('no_usable_order_updated_webhook')
        elif not all(row['ok'] for row in sent['redelivered']):
            report['attention'].append('order_receiver_refused_redelivery')
        tried = {row['id'] for row in sent['redelivered']}
        for order in selected:
            if order['id'] not in tried:
                attempts[f"{order['id']}:{order['modified']}"] -= 1
    path.write_text(json.dumps(attempts))
    if any(count >= MAX_ATTEMPTS for count in attempts.values()):
        report['attention'].append('order_changes_not_received')
    topics = {w['topic'] for w in report['webhooks'] if w['status'] == 'active'}
    report['attention'] += [f'webhook_not_active:{topic}' for topic in ('order.created', 'order.updated') if topic not in topics]
    if found['overdue_actions']:
        report['attention'].append('overdue_woocommerce_actions')
    return report


def private_json(path):
    info = path.stat()
    # systemd credentials are 0400 and belong to the service user.
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise Refused('A private configuration file is required')
    return json.loads(path.read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('run', 'verify-config'))
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--authorization', type=Path)
    parser.add_argument('--state-dir', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    config = private_json(args.config)
    dest = validate(config)
    if args.command == 'verify-config':
        print(json.dumps(dict(ok=True, destination=dest.name, woo_origin=dest.woo_origin,
                              wordpress_container=dest.wordpress_container, redelivery=config['redelivery'])))
        return
    if not args.authorization or not args.state_dir:
        parser.error('run requires --authorization and --state-dir')
    from runtime_authorization import require
    require(args.authorization, args.config, ('woo-scheduler',))
    with (args.state_dir / 'scheduler.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('WooCommerce scheduler already running')
            return
        report = cycle(config, dest, args.state_dir)
        (args.state_dir / 'last-report.json').write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report))


if __name__ == '__main__':
    try:
        main()
    except Refused as exc:
        sys.exit(f'WooCommerce scheduler refused: {exc}')
