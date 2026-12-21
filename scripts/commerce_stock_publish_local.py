"""Publish reviewed MP stock through the same-host Woo inventory implementation.

Supports both legacy 24-product reviewed cohort mode (default when catalog_mode is unset)
and dynamic_reviewed mode reading versioned active/disable_pending cohorts from MP 074.
No order intake, accounting, dispatch, or external payment requests.
"""
import argparse
import base64
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

PHP = r'''<?php
$input = json_decode(base64_decode('__INPUT__'), true, 512, JSON_THROW_ON_ERROR);
require 'wp-load.php';
wp_set_current_user(1);
if (untrailingslashit(get_option('home')) !== $input['home']
    || !current_user_can('manage_woocommerce')
    || !function_exists('rootedops_mp_enabled') || !rootedops_mp_enabled()
    || !defined('ROOTEDOPS_MP_WOO_CUTOFF') || ROOTEDOPS_MP_WOO_CUTOFF !== $input['cutoff']) {
    throw new RuntimeException('Reviewed Woo stock configuration required');
}
function rootedops_editorial_hash_for_product($p) {
    $seo_title = (string)$p->get_meta('_rootedops_seo_title', true);
    $seo_desc = (string)$p->get_meta('_rootedops_seo_description', true);
    $payload = array(
        trim((string)$p->get_name()),
        trim((string)$p->get_short_description()),
        trim((string)$p->get_description()),
        trim($seo_title),
        trim($seo_desc),
    );
    return hash('sha256', wp_json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES));
}

$snapshot = $input['snapshot'];
$disable_rows = $input['disable_pending'] ?? array();
$disabled_non_publish = array();
foreach ($disable_rows as $drow) {
    $p = wc_get_product($drow['woo_id']);
    if (!$p || $p->get_sku() !== $drow['sku'] || $p->get_parent_id() !== (int)($drow['parent_woo_id'] ?? 0)) {
        throw new RuntimeException('Disabled target identity requires review');
    }
    $owner = $p->get_parent_id() ? wc_get_product($p->get_parent_id()) : $p;
    $status = $p->get_status();
    $owner_status = $owner ? $owner->get_status() : $status;
    if ($status !== 'publish' || $owner_status !== 'publish') {
        if (!$owner || $owner->get_meta('_rootedops_source_key', true) !== $drow['source_key']
            || !is_numeric($p->get_stock_quantity()) || (float)$p->get_stock_quantity() !== 0.0) {
            throw new RuntimeException('Verify zero before draining hidden stock');
        }
        $disabled_non_publish[] = array(
            'ecommerce_id' => $drow['ecommerce_id'],
            'woo_id' => $p->get_id(),
            'sku' => $p->get_sku(),
            'quantity' => 0,
            'mp_available' => 0,
            'woo_status' => $status,
            'woo_title' => (string)$p->get_name(),
            'woo_editorial_hash' => rootedops_editorial_hash_for_product($owner ?: $p),
        );
    } else {
        // Still published: include in atomic rootedops_mp_stock batch with available=0 to halt new sales safely.
        $snapshot['products'][] = array(
            'woo_id' => $drow['woo_id'],
            'parent_woo_id' => $drow['parent_woo_id'] ?? null,
            'sku' => $drow['sku'],
            'source_key' => $drow['source_key'],
            'available' => 0,
            'represented' => $drow['represented'] ?? array(),
        );
    }
}

$result = array('status' => 'published', 'count' => 0, 'revision' => $snapshot['revision']);
if (count($snapshot['products']) > 0) {
    $request = new WP_REST_Request('POST', '/rootedops/v1/inventory');
    $request->set_header('Content-Type', 'application/json');
    $request->set_body(wp_json_encode($snapshot));
    $result = rootedops_mp_stock($request);
    if (($result['status'] ?? '') !== 'published'
        || $result['count'] !== count($snapshot['products'])) {
        throw new RuntimeException('Woo publication was not confirmed');
    }
}
$readback = array();
foreach ($snapshot['products'] as $row) {
    $p = wc_get_product($row['woo_id']);
    $owner = $p->get_parent_id() ? wc_get_product($p->get_parent_id()) : $p;
    $q = $p->get_stock_quantity();
    if (!is_numeric($q) || (float)$q !== (float)(int)$q || $q < 0 || $q > $row['available']) {
        throw new RuntimeException('Invalid Woo stock readback');
    }
    $readback[] = array(
        'woo_id' => $p->get_id(),
        'sku' => $p->get_sku(),
        'quantity' => (int)$q,
        'mp_available' => $row['available'],
        'woo_status' => $p->get_status(),
        'woo_title' => (string)$p->get_name(),
        'woo_editorial_hash' => rootedops_editorial_hash_for_product($owner ?: $p),
    );
}
foreach ($disabled_non_publish as $item) {
    $readback[] = $item;
}
echo wp_json_encode(array('publication' => $result, 'products' => $readback)), PHP_EOL;
'''


def destination(config):
    """The production pin, or a host-declared isolated acceptance target (integrations/commerce/isolated_target.py)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
    from isolated_target import resolve
    dest = resolve(config)
    if dest.isolated and not dest.wordpress_container:
        raise ValueError('Isolated target declares no WordPress container')
    return dest


def reviewed_config(config, dest=None):
    from datetime import datetime, timezone
    dest = dest or destination(config)
    if (config.get('mode') != 'review' or config.get('woo_origin') != dest.woo_origin
            or config.get('mp_database') != dest.mp_database):
        raise ValueError('Exact installed Woo/MP review configuration required')
    cutoff = int(datetime.strptime(config['not_before_gmt'], '%Y-%m-%dT%H:%M:%S')
                 .replace(tzinfo=timezone.utc).timestamp())
    catalog_mode = config.get('catalog_mode', 'legacy_24')
    if catalog_mode == 'dynamic_reviewed':
        return cutoff, None
    if catalog_mode != 'legacy_24':
        raise ValueError(f'Unsupported catalog_mode: {catalog_mode}')
    mappings = config.get('published_inventory')
    if not isinstance(mappings, list) or len(mappings) != 24:
        raise ValueError('Reviewed 24-product inventory cohort required')
    if {m['ecommerce_id'] for m in mappings} != set(range(62, 86)):
        raise ValueError('Inventory cohort differs from reviewed owner handoff')
    if len({m['woo_id'] for m in mappings}) != 24:
        raise ValueError('Duplicate Woo stock target')
    return cutoff, mappings


def publish(config, worker, state, *, run=subprocess.run):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
    from catalog_mapping import load_reviewed_cohort
    from mp_publication import inventory_snapshot
    dest = destination(config)
    cutoff, legacy_mappings = reviewed_config(config, dest)
    dsn = worker['COMMERCE_LIVE_MP_DSN']
    if conninfo_to_dict(dsn).get('dbname') != dest.mp_database:
        raise ValueError('Unexpected MP database')

    def connect():
        return psycopg.connect(dsn, options='-c jit=off -c statement_timeout=30000 -c lock_timeout=10000')

    mp = SimpleNamespace(connect=connect)
    from catalog_mapping import publication_guard
    with publication_guard(mp):
        return _locked(mp, config, state, run, legacy_mappings, cutoff, dest)


def _locked(mp, config, state, run, legacy_mappings, cutoff, dest=None):
    from mp_publication import inventory_snapshot
    from catalog_mapping import confirm_stock, load_reviewed_cohort, record_stock_visibility
    connect = mp.connect
    site = config.get('site_key', 'danks.store')
    catalog_mode = config.get('catalog_mode', 'legacy_24')

    if catalog_mode == 'dynamic_reviewed':
        cohort = load_reviewed_cohort(mp, config, site=site)
        mappings = cohort['active_mappings']
        disable_pending = cohort['disable_pending_mappings']
    else:
        # Enforces legacy_24 rollback preconditions whenever MP 074 has dynamic state
        cohort = load_reviewed_cohort(mp, config, site=site)
        mappings = legacy_mappings
        disable_pending = []

    snapshot = inventory_snapshot(mp, mappings, site) if mappings else {'revision': 0, 'products': []}
    if not mappings and disable_pending:
        with connect() as db:
            rev = db.execute("SELECT nextval('public.mp_commerce_inventory_revision')").fetchone()[0]
            snapshot = {'revision': int(rev), 'products': []}

    # Build lookup from woo_id -> ecommerce_id for readback persistence
    woo_to_ec = {m['woo_id']: m['ecommerce_id'] for m in (mappings + disable_pending)}
    expected_count = len(mappings) + len(disable_pending)

    (state / 'last-snapshot.json').write_text(json.dumps({
        'catalog_mode': catalog_mode,
        'cohort_revision': cohort['cohort_revision'] if cohort else 'legacy-24-62-85',
        'snapshot': snapshot,
        'disable_pending': disable_pending,
    }, indent=2) + '\n')

    if dest is None:
        dest = destination(config)
    encoded = base64.b64encode(json.dumps(dict(
        home=dest.woo_origin,
        cutoff=cutoff,
        snapshot=snapshot,
        disable_pending=disable_pending,
    )).encode()).decode()
    result = run(['docker', 'exec', '-i', '-w', '/var/www/html',
                  dest.wordpress_container, 'php'],
                 input=PHP.replace('__INPUT__', encoded), text=True, capture_output=True)
    if result.returncode:
        # Configuration/identity errors only; never log connection strings or private environment.
        (state / 'last-error.log').write_text(result.stderr)
        raise RuntimeError('Woo publication failed; private last-error.log retained')
    receipt = json.loads(result.stdout)
    if receipt.get('publication', {}).get('status') != 'published' or len(receipt.get('products', [])) != expected_count:
        raise ValueError('Woo publication receipt differs')
    (state / 'last-readback.json').write_text(json.dumps(receipt, indent=2) + '\n')

    # In dynamic_reviewed mode, persist verified stock & editorial readback back into MP 074
    if catalog_mode == 'dynamic_reviewed':
        confirm_stock(mp, site, snapshot, mappings, disable_pending, receipt, "stock-publisher-local")
        record_stock_visibility(mp, site, mappings, receipt, "stock-publisher-local")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--worker-env', type=Path,
                        help='Private JSON with COMMERCE_LIVE_MP_DSN; without it COMMERCE_STOCK_MP_DSN is read from the environment '
                             '(rootedops-stock-publisher.service projection)')
    parser.add_argument('--state-dir', required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    for path in (args.config, args.worker_env):
        if path is not None and path.stat().st_mode & 0o077:
            raise ValueError('Private configuration files required')
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.state_dir.stat().st_mode & 0o077:
        raise ValueError('Private publisher state directory required')
    with (args.state_dir / 'publisher.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Stock publication already running')
            return
        if args.worker_env is not None:
            worker = json.loads(args.worker_env.read_text())
        elif os.environ.get('COMMERCE_STOCK_MP_DSN'):
            worker = {'COMMERCE_LIVE_MP_DSN': os.environ['COMMERCE_STOCK_MP_DSN']}
        else:
            raise ValueError('Restricted stock DSN required')
        receipt = publish(json.loads(args.config.read_text()), worker, args.state_dir)
        print(json.dumps(receipt))


if __name__ == '__main__':
    main()
