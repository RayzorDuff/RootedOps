#!/usr/bin/env python3
"""Move stock publication and order admission from the fixed 24-product list to the reviewed catalog.

``plan``      checks everything while the current services keep running, and stores the candidate policies.
``apply``     needs the plan's SHA-256. Stops and drains the previous publisher and order admission, then
              activates the scoped publisher and admission with one catalog mode. Safe to repeat: every step
              looks at the real state first, so an interrupted run continues after a failure or a reboot.
``status``    shows the recorded steps and which stock publisher is allowed to run.
``rollback``  restores the previous policies and publisher, only while MushroomProcess still allows it.

It never bootstraps a cohort, enables a mapping, or changes the cutoff, accounting, tax or admission settings.
Everything it keeps is private to root in the state directory. Run with the commerce virtual environment as root.
"""
import argparse
import base64
import contextlib
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'integrations/commerce'), str(ROOT / 'scripts')]
import catalog_mapping  # noqa: E402
import commerce_component_deploy as scoped  # noqa: E402
import commerce_credentials as credentials  # noqa: E402
import commerce_standing as standing  # noqa: E402
import commerce_stock_publish_local as publisher  # noqa: E402
import deploy_commerce_release_b as deploy  # noqa: E402
import isolated_target  # noqa: E402
from commerce_order_worker_env import dotenv_dsn  # noqa: E402

LEGACY_TIMER, LEGACY_SERVICE = 'dank-woo-stock.timer', 'dank-woo-stock.service'
STOCK, ADMISSION = 'rootedops-stock-publisher', 'rootedops-order-admission'
STOCK_FIELDS = ('mode', 'site_key', 'woo_origin', 'mp_database', 'not_before_gmt', 'isolated_target', 'min_active_mappings')


class Stopped(RuntimeError):
    """A named reason that is safe to print."""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def body(value):
    return json.dumps(value, indent=2).encode() + b'\n'


def private_bytes(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise Stopped(f'{path} must be a private (0600) regular file')
    return path.read_bytes()


def identity(row):
    return dict(woo_id=str(row['woo_id']), sku=row['sku'], source_key=row.get('source_key'))


class Host:
    """Everything outside this process: systemd, containers, databases and ERPNext."""
    def __init__(self, args, run=subprocess.run):
        self.args, self.run = args, run

    def systemctl(self, *argv, check=True):
        result = self.run(['systemctl', *argv], text=True, capture_output=True)
        if check and result.returncode:
            raise Stopped(f'systemctl {" ".join(argv)} failed')
        return result.stdout.strip()

    def show(self, unit, prop):
        return self.systemctl('show', '--value', '-p', prop, unit)

    def drain(self, unit):
        """Wait for a running one-shot; never stop it in the middle of its work."""
        deadline = time.monotonic() + self.args.drain_seconds
        while self.show(unit, 'ActiveState') not in ('inactive', 'failed'):
            if time.monotonic() > deadline:
                raise Stopped(f'{unit} is still running. Look at it, then run the command again')
            time.sleep(1)

    def settings(self):
        return credentials.settings(credentials.read(self.args.dotenv)[0])

    def connection(self, name, dest):
        value = self.settings().get(name)
        if not credentials.usable(value):
            raise Stopped(f'{name} is not set in the private .env')
        dsn = dotenv_dsn(value)
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        info = conninfo_to_dict(dsn)
        if info.get('dbname') != dest.mp_database:
            raise Stopped(f'{name} names another database')

        def connect():
            db = psycopg.connect(dsn, connect_timeout=10, options='-c statement_timeout=30000')
            try:
                isolated_target.verify_database(dest, info, db)
            except Exception:
                db.close()
                raise
            return db
        return SimpleNamespace(connect=connect, stock_interface=name == 'COMMERCE_STOCK_MP_DSN')

    def shop(self, stock, dest, mappings=()):
        return publisher.shop_check(stock, dest, mappings=mappings, run=self.run)

    def erp_items(self, dest, codes):
        """Names of the enabled ERPNext Items among codes."""
        found = self.settings()
        name = next((n for n in ('COMMERCE_CATALOG_ERP_AUTHORIZATION', 'ERP_AUTHORIZATION') if credentials.usable(found.get(n))), None)
        if not name:
            raise Stopped('No ERPNext credential is set for the Item check')
        query = 'fields=' + quote('["name"]') + '&limit_page_length=0&filters=' + \
            quote(json.dumps([['name', 'in', codes], ['disabled', '=', 0]]))
        argv = ['curl', '--disable', '--config', '-', '--silent', '--max-time', '30', '--proto', '=https']
        if dest.isolated and dest.ca_file:
            argv += ['--cacert', dest.ca_file]
        elif found.get('COMMERCE_ERP_LOCAL_TLS', '').strip('\'"') == '1' and not dest.isolated:
            argv += ['--resolve', f'{dest.erp_site}:443:127.0.0.1', '--noproxy', dest.erp_site]
        result = self.run([*argv, f'{dest.erp_origin}/api/resource/Item?{query}'], text=True, capture_output=True,
                          input='header = ' + json.dumps('Authorization: ' + found[name].strip('\'"')) + '\n')
        try:
            return {row['name'] for row in json.loads(result.stdout)['data']}
        except (ValueError, KeyError, TypeError):
            raise Stopped('ERPNext did not answer the read-only Item check') from None

    def admission_config(self, config, mp):
        from production_order import pilot_config
        return pilot_config(config, mp=mp)

    def identity_problems(self, mp):
        from stock_identity import problems
        with mp.connect() as db:
            return problems(db)


def established_cutoff(args, order):
    """(not_before_gmt, source) of stock publication. It is a setting of its own and may differ from order admission.

    Taken from an explicit option or the previous publisher's own policy. The plan always compares it with
    WordPress and never copies a value from there."""
    if args.stock_not_before_gmt:
        return args.stock_not_before_gmt, 'option --stock-not-before-gmt'
    unit = args.systemd_dir / LEGACY_SERVICE
    if unit.is_file():
        words = [w for line in unit.read_text().splitlines() if line.startswith('ExecStart=') for w in line.split()]
        if '--config' in words[:-1]:
            policy = Path(words[words.index('--config') + 1])
            value = json.loads(private_bytes(policy)).get('not_before_gmt')
            if value:
                return value, 'policy of the previous stock publisher'
    return order['not_before_gmt'], 'order policy'


def candidates(order, installed_stock, cutoff):
    """(order policy, stock policy). Orders change catalog_mode only."""
    stock = {k: order[k] for k in STOCK_FIELDS if k in order}
    stock.update(catalog_mode='dynamic_reviewed', automation_enabled=False, not_before_gmt=cutoff)
    if installed_stock and all(installed_stock.get(k) == v for k, v in stock.items() if k != 'automation_enabled'):
        stock = installed_stock  # already reviewed for this cutover
    return dict(order, catalog_mode='dynamic_reviewed'), stock


def compare(order, cohort, admission):
    """(blockers, review): the fixed list against the reviewed catalog."""
    blockers, review = [], {}
    active = {int(m['ecommerce_id']): m for m in cohort['active_mappings']}
    fixed = {int(m['ecommerce_id']): identity(m) for m in order.get('published_inventory') or []}
    static = {str(k): v for k, v in (order.get('mappings') or {}).items() if v.get('enabled') is not False}
    for woo_id, entry in static.items():
        fixed.setdefault(int(entry['ecommerce_id']), dict(woo_id=woo_id, sku=entry.get('sku'), source_key=None))
    if not fixed:
        blockers.append('order_policy_has_no_fixed_product_list')
    changed = []
    for ec, old in sorted(fixed.items()):
        new = active.get(ec)
        if new and (str(new['woo_id']) != old['woo_id'] or new['sku'] != old['sku']
                    or old['source_key'] not in (None, new.get('source_key'))):
            changed.append(ec)
    for woo_id, entry in static.items():
        new = admission['mappings'].get(woo_id)
        if new and (new['erp_item_code'] != entry.get('erp_item_code') or new['sku'] != entry.get('sku')
                    or ('product_id' in entry and new.get('product_id') != entry['product_id'])):
            changed.append(int(entry['ecommerce_id']))
    if changed:
        blockers.append('identity_differs_from_the_fixed_list:' + ','.join(map(str, sorted(set(changed)))))
    # Not blockers: the reviewed catalog decides. The operator sees what the switch adds and removes.
    review['no_longer_published'] = sorted(set(fixed) - set(active))
    review['newly_published'] = sorted(set(active) - set(fixed))
    review['paused'] = sorted(int(m['ecommerce_id']) for m in cohort['paused_mappings'])
    review['waiting_for_zero_stock'] = sorted(int(m['ecommerce_id']) for m in cohort['disable_pending_mappings'])
    review['open_orders'] = {str(m['ecommerce_id']): int(m.get('open_order_count') or 0) for m in cohort['order_mappings']
                             if int(m.get('open_order_count') or 0)}
    classes = set((order.get('channel_tax_policy') or {}).get('item_classes') or {})
    review['items_without_tax_class'] = sorted(set(admission['items']) - classes)
    return blockers, review


def plan(args, host):
    order_raw = private_bytes(args.order_policy)
    order = json.loads(order_raw)
    dest = isolated_target.resolve(order)
    staged, stock_path = args.run_dir / 'commerce-order.json', args.etc_dir / 'commerce-stock.json'
    blockers, review = [], {}
    if args.run_dir in args.order_policy.parents:
        blockers.append('order_policy_is_not_persistent')
    if order.get('catalog_mode', 'legacy_24') != 'legacy_24':
        blockers.append('order_policy_is_already_dynamic')
    if order.get('publication_enabled') is True:
        blockers.append('order_worker_still_publishes_stock')
    if staged.exists() and private_bytes(staged) != order_raw:
        blockers.append('staged_order_policy_differs_from_the_installed_one')
    marker = args.run_dir / 'commerce-order-worker-authorized'
    component = marker.read_text().split(':')[0] if marker.exists() else None
    if component not in (None, 'admission', 'gift-admission'):
        blockers.append('unknown_order_admission_authorization')
    installed = json.loads(private_bytes(stock_path)) if stock_path.exists() else None
    not_before, source = established_cutoff(args, order)
    new_order, new_stock = candidates(order, installed, not_before)
    if installed is not None and new_stock is not installed:
        blockers.append('another_stock_policy_is_installed')
    shop = host.shop(new_stock, dest)  # first, and even when the database checks below cannot run
    blockers += shop['problems']
    cohort_revision = None
    try:
        mp = host.connection('COMMERCE_STOCK_MP_DSN', dest)
        blockers += ['stock_login:' + p for p in host.identity_problems(mp)]
        cohort = catalog_mapping.load_reviewed_cohort(mp, new_stock, site=new_stock.get('site_key', 'danks.store'))
        cohort_revision = cohort['cohort_revision']
        if not cohort['active_mappings']:
            blockers.append('reviewed_catalog_is_empty')
        else:
            from mp_publication import inventory_snapshot
            # Also proves that each listing owns its stock pool. It uses up one revision number.
            inventory_snapshot(mp, cohort['active_mappings'], new_stock.get('site_key', 'danks.store'))
            admission = host.admission_config(new_order, host.connection('COMMERCE_LIVE_MP_DSN', dest))
            found, review = compare(order, cohort, dict(mappings=admission['mappings'], items=admission['pilot_items']))
            blockers += found
            wanted = [dict(identity(m), woo_id=int(m['woo_id'])) for m in cohort['active_mappings']]
            blockers += [p for p in host.shop(new_stock, dest, wanted)['problems'] if p not in shop['problems']]
            codes = sorted(admission['pilot_items'])
            missing = sorted(set(codes) - host.erp_items(dest, codes))
            if missing:
                blockers.append('erp_item_missing_or_disabled:' + ','.join(missing))
    except (Stopped, ValueError) as exc:
        blockers.append('check_stopped:' + str(exc)[:300])
    except Exception as exc:  # a driver message may repeat the DSN
        blockers.append('check_stopped:' + type(exc).__name__)
    services = scoped_plan(args, component)
    blockers += ['stock_component:' + b for b in services['stock']['blockers'] if not b.startswith('legacy_stock_publisher_active')]
    if services['admission']:
        blockers += ['admission_component:' + b for b in services['admission']['blockers'] if not b.startswith('selected_component_')]
    order_body, stock_body = body(new_order), body(new_stock)
    facts = dict(version=1, destination=dest.name, component=component, cohort_revision=cohort_revision,
                 order_before=sha(order_raw), order_after=sha(order_body), stock_after=sha(stock_body))
    digest = sha(json.dumps(facts, sort_keys=True).encode())
    report = dict(ok=not blockers, blockers=blockers, plan_sha256=digest, review=review, changes=dict(
        order_policy={'catalog_mode': [order.get('catalog_mode', 'legacy_24'), 'dynamic_reviewed']},
        stock_policy='unchanged' if installed is not None else {k: new_stock[k] for k in sorted(new_stock)}),
        preserved=dict(not_before_gmt=order.get('not_before_gmt'), other_order_settings_changed=False), facts=facts,
        stock_cutoff=dict(not_before_gmt=not_before, source=source, policy=shop['proposed_cutoff'], shop=shop['shop']),
        services={name: found['changes'] for name, found in services.items() if found})
    return report, order_body, stock_body


def scoped_plan(args, component):
    render = lambda path: deploy.render_unit(path, args.runtime_root, args.runtime_user)  # noqa: E731
    def one(name):
        return scoped.scoped_plan(repo=ROOT, systemd_dir=args.systemd_dir, run_dir=args.run_dir, dotenv=args.dotenv, components=[name],
                                  render=render, project=deploy.project_env, validate_roles=deploy.validate_dotenv_for_roles,
                                  runtime_root=args.runtime_root, check_runtime=deploy.check_venv_psycopg)
    return dict(stock=one('stock'), admission=one(component) if component else None)


class Journal:
    def __init__(self, directory):
        self.path, self.directory = directory / 'journal.json', directory
        self.data = json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self, **changes):
        self.data = dict(self.data or {}, **changes)
        deploy.atomic_write_private(self.path, json.dumps(self.data, indent=2) + '\n')

    def step(self, name, **facts):
        steps = [s for s in self.data.get('steps', []) if s['step'] != name]
        self.save(steps=steps + [dict(step=name, at=datetime.now(timezone.utc).isoformat(timespec='seconds'), **facts)])
        print(json.dumps(dict(step=name, **facts)), file=sys.stderr)


@contextlib.contextmanager
def exclusive(args):
    """One cutover at a time, and never during a backup: its fence would start a timer again that was stopped here."""
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.state_dir.stat().st_mode & 0o077:
        raise Stopped('The state directory must be private')
    parent = args.backup_lock or Path(os.environ.get('LOCAL_STAGING_PARENT') or credentials.settings(
        credentials.read(args.dotenv)[0]).get('LOCAL_STAGING_PARENT', '').strip('\'"') or '/var/tmp/rootedops-backups')
    locks = [args.state_dir / 'lock']
    if parent.is_dir():  # otherwise no backup has run on this host
        locks.append(parent / '.rootedops-backup.lock')
        if not locks[1].exists():  # the backup user must be able to open it later
            locks[1].touch(mode=0o644)
            os.chown(locks[1], parent.stat().st_uid, parent.stat().st_gid)
    with contextlib.ExitStack() as stack:
        for path in locks:
            handle = stack.enter_context(path.open('a'))
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Stopped('A backup, deployment or another cutover is running') from None
        yield


def keep_previous(args, host, journal, saved):
    """Private rollback evidence, written once before anything stops."""
    if journal.data.get('previous'):
        return
    keep = {'order_policy': args.order_policy, 'staged_order': args.run_dir / 'commerce-order.json',
            'stock_policy': args.etc_dir / 'commerce-stock.json', 'legacy_timer': args.systemd_dir / LEGACY_TIMER,
            'legacy_service': args.systemd_dir / LEGACY_SERVICE}
    kept = {}
    for name, path in keep.items():
        if path.exists():
            data = path.read_bytes()
            fd = os.open(saved / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
            kept[name] = sha(data)
    units = {unit: dict(active=host.show(unit, 'ActiveState'), enabled=host.show(unit, 'UnitFileState'))
             for unit in (LEGACY_TIMER, ADMISSION + '.timer')}
    journal.save(previous=dict(files=kept, units=units))


def replace_policy(path, wanted, allowed, label):
    """Write the reviewed bytes unless someone changed the file after the plan."""
    current = private_bytes(path) if path.exists() else None
    if current == wanted:
        return False
    if (sha(current) if current is not None else None) not in allowed:
        raise Stopped(f'The {label} was changed after the plan. Nothing was overwritten; plan again')
    deploy.atomic_write_private(path, wanted.decode())
    return True


def keeper(args):
    return standing.Standing(state_dir=args.standing_dir, run_dir=args.run_dir, etc_dir=args.etc_dir, runtime_root=args.runtime_root, dotenv=args.dotenv)


def revoke(args, component):
    keeper(args).forget([component])  # a reboot in the middle leaves it off; the same apply then continues
    for name in deploy.COMPONENT_MARKERS[component]:
        (args.run_dir / name).unlink(missing_ok=True)


def run_once(args, host, unit):
    """Run the one-shot now and require success. The caller starts its timer afterwards.

    While its timer is stopped, systemd forgets a finished unit, so its ConditionResult cannot be read back.
    A start whose conditions are not met also returns 0, therefore the conditions are checked here.
    """
    for path in re.findall(r'^ConditionPathExists=/run/rootedops/(\S+)$', (args.systemd_dir / (unit + '.service')).read_text(), re.M):
        if not (args.run_dir / path).exists():
            raise Stopped(f'{unit}.service would not run: {args.run_dir / path} is missing')
    started = host.run(['systemctl', 'start', unit + '.service'], text=True, capture_output=True)
    host.drain(unit + '.service')
    if started.returncode or host.show(unit + '.service', 'Result') != 'success':
        raise Stopped(f'{unit}.service did not succeed; see journalctl -u {unit}.service')


def stock_receipt(args, cohort):
    receipt = json.loads((args.stock_state / 'last-readback.json').read_text())
    rows = {str(p['woo_id']): p for p in receipt['products']}
    wanted = {str(m['woo_id']) for m in cohort['active_mappings'] + cohort['disable_pending_mappings']}
    if receipt['publication']['status'] != 'published' or set(rows) != wanted:
        raise Stopped('The stock readback does not cover the reviewed catalog')
    return dict(revision=receipt['publication']['revision'], products=len(rows))


def healthy(args, host, facts):
    """Named problems of the finished state. Reads only."""
    found, stock = [], args.etc_dir / 'commerce-stock.json'
    if host.show(LEGACY_TIMER, 'ActiveState') == 'active' or host.show(LEGACY_TIMER, 'UnitFileState').startswith('enabled'):
        found.append('previous_stock_publisher_can_run')
    if not stock.exists() or json.loads(private_bytes(stock)).get('catalog_mode') != 'dynamic_reviewed':
        found.append('stock_policy')
    if not (args.run_dir / 'commerce-stock-authorized').exists():
        found.append('stock_not_authorized')
    if host.show(STOCK + '.timer', 'ActiveState') != 'active' or host.show(STOCK + '.service', 'Result') != 'success':
        found.append('stock_publisher')
    if facts['component']:
        staged = args.run_dir / 'commerce-order.json'
        policy = json.loads(private_bytes(staged)) if staged.exists() else {}
        if policy.get('catalog_mode') != 'dynamic_reviewed' or policy.get('publication_enabled') is True:
            found.append('order_policy')
        if not (args.run_dir / 'commerce-order-worker-authorized').exists():
            found.append('admission_not_authorized')
        if host.show(ADMISSION + '.timer', 'ActiveState') != 'active' or host.show(ADMISSION + '.service', 'Result') != 'success':
            found.append('order_admission')
    return found


def apply(args, host):
    saved = args.state_dir / args.confirm_plan_sha256[:16]
    journal = Journal(saved)
    if not journal.data or journal.data['plan_sha256'] != args.confirm_plan_sha256:
        raise Stopped('No stored plan has this SHA-256. Run plan and review it')
    facts = journal.data['facts']
    if journal.data.get('state') == 'complete':
        return dict(ok=not healthy(args, host, facts), already_complete=True, problems=healthy(args, host, facts),
                    note='Nothing was changed')
    if journal.data.get('state') == 'rolled_back':
        raise Stopped('This plan was rolled back. Plan again')
    order_body, stock_body = private_bytes(saved / 'commerce-order.json'), private_bytes(saved / 'commerce-stock.json')
    if (sha(order_body), sha(stock_body)) != (facts['order_after'], facts['stock_after']):
        raise Stopped('The stored candidate policies differ from the reviewed plan')
    order, stock = json.loads(order_body), json.loads(stock_body)
    dest, component = isolated_target.resolve(order), facts['component']
    if not journal.data.get('previous'):  # nothing touched yet: everything must still be as reviewed
        fresh, _, _ = plan(args, host)
        if fresh['blockers'] or fresh['plan_sha256'] != args.confirm_plan_sha256:
            raise Stopped('The situation changed since the plan: ' + (', '.join(fresh['blockers']) or 'different catalog or policy'))
    shop = host.shop(stock, dest)
    if not shop['ok']:
        raise Stopped('WordPress does not match the stock policy: ' + ', '.join(shop['problems']))
    keeper(args).refuse_fenced()
    keep_previous(args, host, journal, saved)
    journal.save(state='applying')
    site = stock.get('site_key', 'danks.store')

    if component:
        host.systemctl('stop', ADMISSION + '.timer')
        host.drain(ADMISSION + '.service')
        revoke(args, component)
    journal.step('order_admission_stopped')
    if host.show(LEGACY_TIMER, 'LoadState') == 'loaded':
        host.systemctl('stop', LEGACY_TIMER)
        host.drain(LEGACY_SERVICE)
        host.systemctl('disable', LEGACY_TIMER)
    if host.show(LEGACY_TIMER, 'ActiveState') == 'active' or host.show(LEGACY_TIMER, 'UnitFileState').startswith('enabled'):
        raise Stopped('The previous stock publisher could still start')
    journal.step('previous_publisher_disabled')

    if host.show(STOCK + '.timer', 'LoadState') == 'loaded':
        host.systemctl('stop', STOCK + '.timer')
        host.drain(STOCK + '.service')
    revoke(args, 'stock')
    mp = host.connection('COMMERCE_STOCK_MP_DSN', dest)
    cohort = catalog_mapping.load_reviewed_cohort(mp, stock, site=site)
    published = any(s['step'] == 'stock_published' for s in journal.data['steps'])
    if not published and cohort['cohort_revision'] != facts['cohort_revision']:
        raise Stopped('The reviewed catalog changed after the plan. Both publishers are stopped; run rollback, then plan again')
    before = facts['order_before']
    replace_policy(args.order_policy, order_body, {before}, 'order policy')
    replace_policy(args.run_dir / 'commerce-order.json', order_body, {before, None}, 'staged order policy')
    replace_policy(args.etc_dir / 'commerce-stock.json', stock_body, {None}, 'stock policy')
    render = lambda path: deploy.render_unit(path, args.runtime_root, args.runtime_user)  # noqa: E731
    for name, ready in scoped_plan(args, component).items():
        if ready is None:
            continue
        if not ready['ok']:
            raise Stopped(f'The {name} component cannot be installed: ' + ', '.join(ready['blockers']))
        scoped.scoped_install(ready, repo=ROOT, systemd_dir=args.systemd_dir, run_dir=args.run_dir, dotenv=args.dotenv,
                              project=deploy.project_env, atomic_write=deploy.atomic_write_private, render=render)
    journal.step('policies_and_units_installed')

    installed = args.etc_dir / 'commerce-stock.json'
    deploy.activate_component('stock', args.run_dir, installed, facts['stock_after'], etc_dir=args.etc_dir, runtime_root=args.runtime_root, run=host.run)
    journal.step('stock_authorized', policy_sha256=facts['stock_after'])
    readback = args.stock_state / 'last-readback.json'
    earlier = readback.stat().st_mtime_ns if readback.exists() else None
    run_once(args, host, STOCK)
    if readback.stat().st_mtime_ns == earlier:
        raise Stopped('The stock publisher recorded no new readback')
    receipt = stock_receipt(args, cohort)
    host.systemctl('start', STOCK + '.timer')
    journal.step('stock_published', **receipt)

    if component:
        host.admission_config(order, host.connection('COMMERCE_LIVE_MP_DSN', dest))
        deploy.activate_component(component, args.run_dir, args.run_dir / 'commerce-order.json', facts['order_after'],
                                  etc_dir=args.etc_dir, runtime_root=args.runtime_root, run=host.run)
        run_once(args, host, ADMISSION)
        host.systemctl('start', ADMISSION + '.timer')
    for name in filter(None, ('stock', component)):
        keeper(args).record(name)
    journal.step('order_admission_ready', component=component)
    problems = healthy(args, host, facts)
    if problems:
        raise Stopped('The final check failed: ' + ', '.join(problems))
    journal.save(state='complete')
    return dict(ok=True, state='complete', stock=receipt, order_admission=component or 'was not authorized before; left off',
                evidence=str(saved))


def rollback(args, host):
    saved = args.state_dir / args.confirm_plan_sha256[:16]
    journal = Journal(saved)
    if not journal.data or not journal.data.get('previous'):
        raise Stopped('This plan changed nothing, so there is nothing to roll back')
    if journal.data.get('state') == 'rolled_back':
        return dict(ok=True, state='rolled_back', already_complete=True)
    facts, previous = journal.data['facts'], journal.data['previous']
    old_order = private_bytes(saved / 'order_policy')
    if sha(old_order) != facts['order_before']:
        raise Stopped('The saved order policy differs from the plan')
    order = json.loads(old_order)
    dest, component = isolated_target.resolve(order), facts['component']

    def refuse_unsafe():
        try:
            result = catalog_mapping.validate_legacy_24_rollback(host.connection('COMMERCE_STOCK_MP_DSN', dest), order,
                                                                 site=order.get('site_key', 'danks.store'))
            if result.get('checked') is not True:
                raise ValueError('The reviewed catalog could not be checked')
        except ValueError as exc:
            raise Stopped(f'{exc}. The fixed list is not restored; continue with apply') from None
    refuse_unsafe()  # before anything stops
    if host.show(STOCK + '.timer', 'LoadState') == 'loaded':
        host.systemctl('stop', STOCK + '.timer')
        host.drain(STOCK + '.service')
    revoke(args, 'stock')
    host.systemctl('stop', ADMISSION + '.timer', check=bool(component))
    if component:
        host.drain(ADMISSION + '.service')
        revoke(args, component)
    refuse_unsafe()  # the catalog may have changed while the services drained
    allowed = {facts['order_after'], facts['order_before']}
    replace_policy(args.order_policy, old_order, allowed, 'order policy')
    replace_policy(args.run_dir / 'commerce-order.json', old_order, allowed | {None}, 'staged order policy')
    stock_policy = args.etc_dir / 'commerce-stock.json'
    if 'stock_policy' not in previous['files'] and stock_policy.exists():
        if sha(private_bytes(stock_policy)) != facts['stock_after']:
            raise Stopped('The stock policy was changed after the cutover. It was left in place; review it')
        stock_policy.unlink()
    units = previous['units']
    if units[LEGACY_TIMER]['enabled'].startswith('enabled'):
        host.systemctl('enable', LEGACY_TIMER)
    if units[LEGACY_TIMER]['active'] == 'active':
        host.systemctl('start', LEGACY_TIMER)
    if component:
        # Its projection is on tmpfs; after a reboot it has to be installed again.
        ready = scoped_plan(args, component)['admission']
        if not ready['ok']:
            raise Stopped('Order admission cannot be installed again: ' + ', '.join(ready['blockers']))
        scoped.scoped_install(ready, repo=ROOT, systemd_dir=args.systemd_dir, run_dir=args.run_dir, dotenv=args.dotenv, project=deploy.project_env,
                              atomic_write=deploy.atomic_write_private, render=lambda p: deploy.render_unit(p, args.runtime_root, args.runtime_user))
        deploy.activate_component(component, args.run_dir, args.run_dir / 'commerce-order.json', facts['order_before'],
                                  etc_dir=args.etc_dir, runtime_root=args.runtime_root, run=host.run)
        if units[ADMISSION + '.timer']['active'] == 'active':
            host.systemctl('start', ADMISSION + '.timer')
        keeper(args).record(component)
    journal.step('rolled_back')
    journal.save(state='rolled_back')
    return dict(ok=True, state='rolled_back', previous_publisher=host.show(LEGACY_TIMER, 'ActiveState'), order_admission=component)


def status(args, host):
    plans = []
    for path in sorted(args.state_dir.glob('[0-9a-f]*/journal.json')) if args.state_dir.is_dir() else []:
        data = json.loads(path.read_text())
        plans.append(dict(plan_sha256=data['plan_sha256'], state=data.get('state', 'planned'),
                          steps=[s['step'] for s in data.get('steps', [])],
                          problems=healthy(args, host, data['facts']) if data.get('state') == 'complete' else None))
    legacy = host.show(LEGACY_TIMER, 'ActiveState') == 'active' or host.show(LEGACY_TIMER, 'UnitFileState').startswith('enabled')
    scoped_on = (args.run_dir / 'commerce-stock-authorized').exists()
    return dict(plans=plans, stock_publishers=[n for n, on in (('dank-woo-stock', legacy), (STOCK, scoped_on)) if on],
                one_stock_publisher=not (legacy and scoped_on))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('plan', 'apply', 'status', 'rollback'))
    parser.add_argument('--dotenv', type=Path, default=ROOT / '.env')
    parser.add_argument('--order-policy', type=Path, default=Path('/etc/rootedops/commerce-order.json'))
    parser.add_argument('--stock-not-before-gmt', metavar='YYYY-MM-DDTHH:MM:SS',
                        help="plan: the established stock cutoff (default: the previous publisher's policy)")
    parser.add_argument('--confirm-plan-sha256', help='apply, rollback: the SHA-256 of the reviewed plan')
    parser.add_argument('--state-dir', type=Path, default=Path('/var/lib/rootedops-catalog-cutover'))
    parser.add_argument('--stock-state', type=Path, default=Path('/var/lib/rootedops-stock'))
    parser.add_argument('--standing-dir', type=Path, default=standing.STATE_DIR)
    parser.add_argument('--etc-dir', type=Path, default=Path('/etc/rootedops'))
    parser.add_argument('--run-dir', type=Path, default=Path('/run/rootedops'))
    parser.add_argument('--systemd-dir', type=Path, default=Path('/etc/systemd/system'))
    parser.add_argument('--runtime-root', type=Path, default=deploy.PRODUCTION_ROOT)
    parser.add_argument('--runtime-user', default=deploy.PRODUCTION_USER)
    parser.add_argument('--backup-lock', type=Path, metavar='DIRECTORY',
                        help='Backup staging directory (default: LOCAL_STAGING_PARENT, as the backup resolves it)')
    parser.add_argument('--drain-seconds', type=int, default=300)
    args = parser.parse_args()
    os.umask(0o077)
    host = Host(args)
    if args.command == 'status':
        report = status(args, host)
    elif args.command == 'plan':
        with exclusive(args):
            report, order_body, stock_body = plan(args, host)
            saved = args.state_dir / report['plan_sha256'][:16]
            if report['ok'] and saved.exists() and Journal(saved).data.get('state') == 'rolled_back':
                saved.rename(saved.with_name(f'{saved.name}.rolled-back-{int(time.time())}'))
            if report['ok'] and not saved.exists():
                staging = args.state_dir / '.new'
                shutil.rmtree(staging, ignore_errors=True)
                staging.mkdir(mode=0o700)
                (staging / 'commerce-order.json').write_bytes(order_body)
                (staging / 'commerce-stock.json').write_bytes(stock_body)
                Journal(staging).save(plan_sha256=report['plan_sha256'], facts=report['facts'], state='planned')
                staging.rename(saved)
            if report['ok']:
                report['candidates'] = str(saved)
    else:
        if not args.confirm_plan_sha256:
            parser.error('--confirm-plan-sha256 is required')
        with exclusive(args):
            report = (apply if args.command == 'apply' else rollback)(args, host)
    print(json.dumps(report, indent=2))
    sys.exit(0 if report.get('ok', True) else 1)


if __name__ == '__main__':
    try:
        main()
    except (Stopped, isolated_target.IsolatedTargetError, ValueError) as exc:
        sys.exit(f'Stopped: {exc}')
