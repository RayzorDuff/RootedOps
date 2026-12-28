"""Publish reviewed MP stock through the same-host Woo inventory implementation.

Supports both legacy 24-product reviewed cohort mode (default when catalog_mode is unset)
and dynamic_reviewed mode reading versioned active/disable_pending cohorts from MP 074.
No order intake, accounting, dispatch, or external payment requests.
"""
import argparse
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

AUTHORIZATION = Path('/run/rootedops/commerce-stock-authorized')
LEGACY_UNITS = ('dank-woo-stock.timer', 'dank-woo-stock.service')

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
function rootedops_editorial_hash($values) {
    return hash('sha256', wp_json_encode($values, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_LINE_TERMINATORS));
}
function rootedops_editorial_texts($p) {
    return array(
        'title' => trim((string)$p->get_name()),
        'short_description' => trim((string)$p->get_short_description()),
        'full_description' => trim((string)$p->get_description()),
        'seo_title' => trim((string)$p->get_meta('_rootedops_seo_title', true)),
        'seo_description' => trim((string)$p->get_meta('_rootedops_seo_description', true)),
    );
}
// A family variation owns only its description; MushroomProcess recorded it in the form the REST API returns,
// which is formatted. Hashing the parent here reported drift for every verified variation.
function rootedops_variation_description($p) {
    return trim((string)wc_format_content($p->get_description()));
}
function rootedops_editorial_hash_for_product($p) {
    if ($p->get_parent_id()) {
        return rootedops_editorial_hash(array('', '', rootedops_variation_description($p), '', ''));
    }
    return rootedops_editorial_hash(array_values(rootedops_editorial_texts($p)));
}
// One hash per field, so a later change can be named. A variation also depends on its parent's texts.
function rootedops_editorial_fields($p, $owner) {
    $texts = rootedops_editorial_texts($owner);
    if ($p->get_parent_id()) {
        $texts['variation_description'] = rootedops_variation_description($p);
    }
    return array_map(fn($text) => hash('sha256', $text), $texts);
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
        if (!$owner || ($p->get_meta('_rootedops_source_key', true) ?: $owner->get_meta('_rootedops_source_key', true)) !== $drow['source_key']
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
            'woo_editorial_hash' => rootedops_editorial_hash_for_product($p),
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
        'woo_editorial_hash' => rootedops_editorial_hash_for_product($p),
        'woo_fields' => rootedops_editorial_fields($p, $owner ?: $p),
    );
}
foreach ($disabled_non_publish as $item) {
    $readback[] = $item;
}
echo wp_json_encode(array('publication' => $result, 'products' => $readback)), PHP_EOL;
'''


# Reads only. A command line run must not take WP-Cron's lock, hence doing_wp_cron.
SHOP_PHP = r"""<?php $_GET['doing_wp_cron'] = 'inspect'; $in = json_decode(base64_decode('__INPUT__'), true); require 'wp-load.php';
wp_set_current_user(1); $cutoff = defined('ROOTEDOPS_MP_WOO_CUTOFF') ? ROOTEDOPS_MP_WOO_CUTOFF : null;
$out = array('home' => untrailingslashit(get_option('home')), 'cutoff' => $cutoff, 'cutoff_type' => gettype($cutoff),
  'enabled' => function_exists('rootedops_mp_enabled') && rootedops_mp_enabled() === true, 'manager' => current_user_can('manage_woocommerce'),
  'missing' => array_values(array_filter(array('rootedops_mp_enabled', 'rootedops_mp_stock', 'wc_get_product'), fn($f) => !function_exists($f))),
  'products' => array());
foreach (function_exists('wc_get_product') ? $in : array() as $m) { $p = wc_get_product($m['woo_id']); $why = null;
  if (!$p) $why = 'missing'; elseif ($p->get_sku() !== $m['sku']) $why = 'sku';
  elseif (!$p->managing_stock()) $why = 'stock_not_managed';
  else { $o = $p->get_parent_id() ? wc_get_product($p->get_parent_id()) : $p;
    if (!$o || ($p->get_meta('_rootedops_source_key', true) ?: $o->get_meta('_rootedops_source_key', true)) !== $m['source_key']) $why = 'source_key'; }
  if ($why) $out['products'][] = $m['woo_id'] . ':' . $why; }
echo PHP_EOL, wp_json_encode($out);"""


def shop_check(config, dest=None, *, mappings=(), run=subprocess.run):
    """Compare the proposed policy with what the running WordPress really uses. Changes neither.

    The publication itself refuses the same differences, but by then the previous publisher is already off."""
    dest = dest or destination(config)
    cutoff, _ = reviewed_config(config, dest)
    encoded = base64.b64encode(json.dumps(list(mappings)).encode()).decode()
    result = run(['docker', 'exec', '-i', '-w', '/var/www/html', dest.wordpress_container, 'php'],
                 input=SHOP_PHP.replace('__INPUT__', encoded), text=True, capture_output=True)
    try:
        shop = json.loads(result.stdout.strip().splitlines()[-1])
        problems = ['shop_function_missing:' + name for name in shop['missing']]
        problems += ['shop_product:' + p for p in shop['products']]
        found = {k: shop[k] for k in ('home', 'enabled', 'manager', 'cutoff', 'cutoff_type')}
    except (ValueError, IndexError, KeyError, TypeError):
        return dict(ok=False, problems=['shop_configuration_unreadable'], proposed_cutoff=cutoff, shop=None)
    if found['home'] != dest.woo_origin:
        problems.append('shop_origin_differs')
    if found['enabled'] is not True:
        problems.append('shop_integration_disabled')
    if found['manager'] is not True:
        problems.append('shop_user_cannot_manage_stock')
    if found['cutoff_type'] != 'integer':
        problems.append('shop_cutoff_is_not_an_integer:' + str(found['cutoff_type']))
    elif type(found['cutoff']) is not int or found['cutoff'] != cutoff:
        problems.append(f"shop_cutoff_differs:policy={cutoff},shop={found['cutoff']}")
    return dict(ok=not problems, problems=problems, proposed_cutoff=cutoff, shop=found)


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


class NotAuthorized(ValueError):
    """The activation does not cover what this run would use."""


def projected_dsn(raw):
    """The stock DSN from the exact bytes of the staged role projection."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from commerce_catalog_endpoint import environment_value
    values = [line.partition('=')[2] for line in raw.decode().splitlines()
              if line.partition('=')[0].strip() == 'COMMERCE_STOCK_MP_DSN']
    if len(values) != 1 or not environment_value(values[0]):
        raise ValueError('Restricted stock DSN required')
    return environment_value(values[0])


def target_identity(config, dsn, *, connect=None, restricted=False):
    """Where this configuration really publishes from and to, read from the database server itself.

    restricted: also refuse a login that can do more than publish stock (checked at activation)."""
    from psycopg.conninfo import conninfo_to_dict
    dest = destination(config)
    reviewed_config(config, dest)
    from isolated_target import database_identity, verify_database
    info = conninfo_to_dict(dsn)
    if info.get('dbname') != dest.mp_database:
        raise ValueError('Unexpected MP database')
    if connect is None:
        import psycopg
        connect = psycopg.connect
    with connect(dsn, connect_timeout=10) as db:
        verify_database(dest, info, db)
        identity = database_identity(db)
        if restricted:
            from stock_identity import problems
            found = problems(db)
            if found:
                raise ValueError('The stock login is not the restricted publisher identity: ' + '; '.join(found))
    if identity['database'] != dest.mp_database:
        raise ValueError('Unexpected MP database')
    return dict(identity, destination=dest.name, woo_origin=dest.woo_origin,
                wordpress_container=dest.wordpress_container, database_host=info.get('host', ''),
                database_port=str(info.get('port', '')))


def authorization_text(config_raw, projection_raw, identity):
    """The marker of one activation: exact policy bytes, exact DSN projection and the reached target."""
    target = json.dumps(identity, sort_keys=True).encode()
    return ''.join(f'{name}:{hashlib.sha256(raw).hexdigest()}\n' for name, raw in
                   (('stock', config_raw), ('projection', projection_raw), ('target', target)))


def authorized_run(credentials, *, connect=None):
    """Configuration and DSN of this run, only when the activation covers exactly these bytes and this target.

    systemd copies the marker, policy and projection at each start, so the bytes checked are the bytes used.
    """
    credentials = Path(credentials)
    config_raw = (credentials / 'commerce-stock.json').read_bytes()
    projection_raw = (credentials / 'commerce-stock.env').read_bytes()
    approved = dict(line.split(':', 1) for line in (credentials / 'authorized').read_text().splitlines() if ':' in line)
    # Compare the files before connecting anywhere: an unreviewed DSN is never used.
    for name, raw in (('stock', config_raw), ('projection', projection_raw)):
        if approved.get(name) != hashlib.sha256(raw).hexdigest():
            raise NotAuthorized(f'The authorization does not match the installed {name} configuration; '
                                'review it and activate again')
    config, dsn = json.loads(config_raw), projected_dsn(projection_raw)
    expected = authorization_text(config_raw, projection_raw, target_identity(config, dsn, connect=connect))
    if (credentials / 'authorized').read_text() != expected:
        raise NotAuthorized('The authorization does not cover this publication target; review it and activate again')
    return config, {'COMMERCE_LIVE_MP_DSN': dsn}


def unit_property(name, prop, run):
    result = run(['systemctl', 'show', '--value', '-p', prop, name], text=True, capture_output=True)
    if result.returncode:
        raise NotAuthorized('Cannot verify that the previous stock publisher is stopped')
    return result.stdout.strip()


def refuse_legacy_publisher(*, activation=False, run=subprocess.run):
    """One stock publisher per host. An unknown state counts as running."""
    for unit in LEGACY_UNITS:
        if unit_property(unit, 'ActiveState', run) not in ('inactive', 'failed'):
            raise NotAuthorized(f'The previous stock publisher is running: {unit}')
        # An enabled timer would start again at the next boot.
        if activation and unit_property(unit, 'UnitFileState', run).startswith('enabled'):
            raise NotAuthorized(f'The previous stock publisher is still enabled: {unit}')


def publish(config, worker, state, *, run=subprocess.run, interface=False):
    """interface: use only MushroomProcess's stock publisher function, as the dedicated login must."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
    dest = destination(config)
    from isolated_target import verify_database
    cutoff, legacy_mappings = reviewed_config(config, dest)
    dsn = worker['COMMERCE_LIVE_MP_DSN']
    info = conninfo_to_dict(dsn)
    if info.get('dbname') != dest.mp_database:
        raise ValueError('Unexpected MP database')

    def connect():
        db = psycopg.connect(dsn, options='-c jit=off -c statement_timeout=30000 -c lock_timeout=10000')
        try:
            verify_database(dest, info, db)
        except Exception:
            db.close()
            raise
        return db

    mp = SimpleNamespace(connect=connect, stock_interface=interface)
    from catalog_mapping import publication_guard
    with publication_guard(mp):
        return _locked(mp, config, state, run, legacy_mappings, cutoff, dest)


def _locked(mp, config, state, run, legacy_mappings, cutoff, dest=None):
    from mp_publication import inventory_snapshot
    from catalog_mapping import confirm_stock, load_reviewed_cohort, record_stock_visibility, stock_call, stock_interface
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
        if stock_interface(mp):
            rev = stock_call(mp, 'inventory', site, ecommerce_ids=[])['revision']
        else:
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--credentials-dir', type=Path,
                      help='systemd credentials of rootedops-stock-publisher.service: policy, DSN projection, authorization')
    mode.add_argument('--worker-env', type=Path,
                      help='Previous dank-woo-stock unit only: private JSON with COMMERCE_LIVE_MP_DSN')
    mode.add_argument('--authorize', type=Path, metavar='PROJECTION',
                      help='Print the authorization for --config and this DSN projection; publishes nothing')
    mode.add_argument('--preflight', action='store_true',
                      help='Compare --config with the running WordPress; publishes nothing and works while another publisher runs')
    parser.add_argument('--config', type=Path)
    parser.add_argument('--state-dir', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if (args.credentials_dir is None) != (args.config is not None):
        parser.error('--config belongs to --worker-env, --authorize and --preflight only')
    if args.authorize is None and not args.preflight and args.state_dir is None:
        parser.error('--state-dir is required')
    for path in (args.config, args.worker_env, args.authorize):
        if path is not None and path.stat().st_mode & 0o077:
            raise ValueError('Private configuration files required')
    if args.preflight:
        report = shop_check(json.loads(args.config.read_bytes()))
        print(json.dumps(report))
        sys.exit(0 if report['ok'] else 1)
    if args.authorize is not None:
        refuse_legacy_publisher(activation=True)
        config_raw, projection_raw = args.config.read_bytes(), args.authorize.read_bytes()
        identity = target_identity(json.loads(config_raw), projected_dsn(projection_raw), restricted=True)
        shop = shop_check(json.loads(config_raw))
        if not shop['ok']:
            raise NotAuthorized('WordPress does not match this stock policy: ' + ', '.join(shop['problems']))
        print(json.dumps(dict(authorization=authorization_text(config_raw, projection_raw, identity), target=identity)))
        return
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.state_dir.stat().st_mode & 0o077:
        raise ValueError('Private publisher state directory required')
    with (args.state_dir / 'publisher.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Stock publication already running')
            return
        if args.credentials_dir is not None:
            refuse_legacy_publisher()
            config, worker = authorized_run(args.credentials_dir)
            interface = True
        else:
            if AUTHORIZATION.exists():
                raise NotAuthorized('The rootedops-stock-publisher component is authorized on this host')
            config, worker = json.loads(args.config.read_text()), json.loads(args.worker_env.read_text())
            interface = False  # the previous unit keeps its own login and its direct reads
        print(json.dumps(publish(config, worker, args.state_dir, interface=interface)))


if __name__ == '__main__':
    try:
        main()
    except NotAuthorized as exc:
        sys.exit(f'Stock publication refused: {exc}')
