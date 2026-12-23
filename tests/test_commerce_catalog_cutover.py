"""Cutover to the reviewed catalog: one publisher at any moment, resumable after any interruption, guarded rollback."""
import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'integrations/commerce'), str(ROOT / 'scripts')]
import commerce_catalog_cutover as cut  # noqa: E402

LEGACY, STOCK, ADMISSION = cut.LEGACY_TIMER, cut.STOCK + '.timer', cut.ADMISSION + '.timer'


def mapping(ec):
    return dict(ecommerce_id=ec, woo_id=ec - 50, sku=f'S{ec}', source_key=f'k{ec}', revision=1, erp_item_code=f'I{ec}', product_id=ec - 50)


class Interrupted(Exception):
    pass


class FakeHost(cut.Host):
    """A host whose state lives in memory. Every change of a unit is one point at which a run can be interrupted."""
    def __init__(self, case):
        super().__init__(case.args, run=self.command)
        self.case, self.fail_at, self.count = case, None, 0
        self.units = {LEGACY: dict(LoadState='loaded', ActiveState='active', UnitFileState='enabled'),
                      ADMISSION: dict(LoadState='loaded', ActiveState='active', UnitFileState='static'),
                      STOCK: dict(LoadState='loaded', ActiveState='inactive', UnitFileState='static')}

    def command(self, argv, **_):
        if argv[:2] == ['systemctl', 'show']:
            unit, prop = argv[-1], argv[-2]
            default = dict(LoadState='loaded', ActiveState='inactive', UnitFileState='', Result='success', ConditionResult='no')  # systemd has forgotten a finished unit
            return SimpleNamespace(returncode=0, stdout=self.units.get(unit, default).get(prop, default[prop]) + '\n', stderr='')
        if argv[0] == 'systemctl':
            self.point()
            action, unit = argv[1], argv[-1]
            if unit in self.units:
                self.units[unit].update({'stop': dict(ActiveState='inactive'), 'start': dict(ActiveState='active'),
                                         'disable': dict(UnitFileState='disabled'), 'enable': dict(UnitFileState='enabled')}[action])
            if (action, unit) == ('start', cut.STOCK + '.service'):
                if self.case.stock_run_fails:
                    return SimpleNamespace(returncode=1, stdout='', stderr='')
                if not self.case.stock_run_silent:
                    self.case.publish()
            self.case.one_publisher()
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        raise AssertionError(argv)

    def point(self):
        self.count += 1
        if self.fail_at == self.count:
            raise Interrupted(self.count)

    def connection(self, name, dest):
        return SimpleNamespace(name=name, connect=lambda: None)

    def shop(self, stock, dest, mappings=()):
        answer = dict(self.case.shop, products=self.case.shop_products if mappings else [])
        return cut.publisher.shop_check(stock, dest, mappings=mappings, run=lambda *a, **k: SimpleNamespace(
            stdout='notice\n' + json.dumps(answer), returncode=0))

    def erp_items(self, dest, codes):
        return set(codes) - self.case.erp_missing

    def admission_config(self, config, mp):
        if self.case.admission_error:
            raise ValueError(self.case.admission_error)
        rows = self.case.cohort['active_mappings']
        return dict(mappings={str(m['woo_id']): dict(m, enabled=True) for m in rows}, pilot_items=frozenset(m['erp_item_code'] for m in rows))

    def identity_problems(self, mp):
        return list(self.case.login_problems)


class CutoverTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.args = SimpleNamespace(order_policy=base / 'etc/commerce-order.json', etc_dir=base / 'etc', run_dir=base / 'run',
                                    systemd_dir=base / 'systemd', state_dir=base / 'state', stock_state=base / 'stock', dotenv=base / '.env',
                                    runtime_root=base, runtime_user='x', drain_seconds=1, stock_not_before_gmt=None, confirm_plan_sha256=None, backup_lock=base / 'none')
        for path in (self.args.etc_dir, self.args.run_dir, self.args.systemd_dir, self.args.stock_state):
            path.mkdir()
        rows = [mapping(ec) for ec in range(62, 86)]
        self.cohort = dict(cohort_revision='r1', active_mappings=rows, paused_mappings=[], disable_pending_mappings=[],
                           order_mappings=[dict(m, enabled=True, open_order_count=1 if m['ecommerce_id'] == 62 else 0) for m in rows],
                           disabled_ecommerce_ids=[])
        self.order = dict(mode='review', woo_origin='https://dankmushrooms.net', mp_database='mushroomprocess_bridge',
                          not_before_gmt='2026-12-21T00:00:00', site_key='danks.store', publication_enabled=False, automation_enabled=True,
                          shipment_delivery_enabled=False, channel_tax_policy=dict(item_classes={m['erp_item_code']: 'food' for m in rows}),
                          published_inventory=[{k: m[k] for k in ('ecommerce_id', 'woo_id', 'sku', 'source_key')} for m in rows],
                          mappings={str(m['woo_id']): {k: m[k] for k in ('ecommerce_id', 'sku', 'erp_item_code', 'product_id')} for m in rows},
                          approved_item_codes=[m['erp_item_code'] for m in rows])
        self.write_order(self.order)
        self.write(self.args.run_dir / 'commerce-order-worker-authorized', 'admission:x\n')
        self.write(self.args.systemd_dir / LEGACY, 'legacy')
        self.stock_run_fails = self.stock_run_silent = False
        for unit in (cut.STOCK, cut.ADMISSION):
            self.write(self.args.systemd_dir / (unit + '.service'), (ROOT / 'config/systemd' / (unit + '.service')).read_text())
        self.projections = ('commerce-stock.env', 'commerce-order-worker.env')  # what the installer writes
        self.shop = dict(home='https://dankmushrooms.net', enabled=True, manager=True, cutoff=1797811200, cutoff_type='integer', missing=[])
        self.shop_products, self.erp_missing, self.login_problems, self.admission_error = [], set(), [], None
        self.component_blockers, self.legacy_checks = [], 0
        self.host = FakeHost(self)
        for target, name, value in (
                (cut.scoped, 'scoped_plan', lambda **k: dict(ok=not self.component_blockers, blockers=list(self.component_blockers), changes={}, units=[], projections=[], binds=[])),
                (cut.scoped, 'scoped_install', lambda *a, **k: [self.write(self.args.run_dir / name, '') for name in self.projections]),
                (cut.catalog_mapping, 'read_cohort', lambda *a: copy.deepcopy(self.cohort)),
                (cut.deploy, 'activate_component', self.activate)):
            p = patch.object(target, name, value); p.start(); self.addCleanup(p.stop)
        import mp_publication
        p = patch.object(mp_publication, 'inventory_snapshot', lambda *a: dict(revision=1, products=[])); p.start(); self.addCleanup(p.stop)

    def write(self, path, text):
        path.write_text(text); path.chmod(0o600)

    def write_order(self, order):
        for path in (self.args.order_policy, self.args.run_dir / 'commerce-order.json'):
            self.write(path, json.dumps(order))

    def activate(self, component, run_dir, path, digest, **_):
        self.assertEqual(cut.sha(path.read_bytes()), digest)
        self.host.point()
        for name in cut.deploy.COMPONENT_MARKERS[component]:
            self.write(run_dir / name, f'{component}:{digest}\n')

    def publish(self, authorized=True):
        self.assertTrue(not authorized or (self.args.run_dir / 'commerce-stock-authorized').exists())
        self.write(self.args.stock_state / 'last-readback.json', json.dumps(dict(
            publication=dict(status='published', revision=9), products=[dict(woo_id=m['woo_id']) for m in self.cohort['active_mappings']])))

    def one_publisher(self):
        units = self.host.units
        self.assertFalse(units[LEGACY]['ActiveState'] == 'active' and units[STOCK]['ActiveState'] == 'active')
        if units[ADMISSION]['ActiveState'] == 'active' and units[STOCK]['ActiveState'] == 'active':
            self.assertEqual(json.loads((self.args.run_dir / 'commerce-order.json').read_text())['catalog_mode'], 'dynamic_reviewed')

    def cli(self, command, **extra):
        out = []
        argv = ['x', command, *(['--confirm-plan-sha256', self.args.confirm_plan_sha256] if command in ('apply', 'rollback') else [])]
        for name in ('dotenv', 'order-policy', 'state-dir', 'stock-state', 'etc-dir', 'run-dir', 'systemd-dir', 'runtime-root', 'backup-lock'):
            argv += ['--' + name, str(getattr(self.args, name.replace('-', '_')))]
        with patch.object(sys, 'argv', argv), patch.object(cut, 'Host', lambda args: self.host), patch('builtins.print', lambda text, **k: out.append(text)):
            try:
                cut.main()
            except SystemExit as exc:
                code = exc.code
        return code, json.loads(out[-1])

    def planned(self):
        code, report = self.cli('plan')
        self.assertEqual(code, 0, report['blockers'])
        self.args.confirm_plan_sha256 = report['plan_sha256']
        return report

    def test_plan_changes_nothing_and_shows_the_difference(self):
        extra = mapping(90); self.cohort['active_mappings'] = self.cohort['active_mappings'][1:] + [extra]
        before = self.args.order_policy.read_bytes()
        report = self.planned()
        self.assertEqual((report['review']['no_longer_published'], report['review']['newly_published']), ([62], [90]))
        self.assertEqual(report['review']['items_without_tax_class'], ['I90'])
        self.assertEqual(report['review']['open_orders'], {'62': 1})
        self.assertEqual(self.host.count, 0); self.assertEqual(self.args.order_policy.read_bytes(), before)
        candidate = json.loads((Path(report['candidates']) / 'commerce-order.json').read_text())
        self.assertEqual(candidate, dict(self.order, catalog_mode='dynamic_reviewed'))
        stock = json.loads((Path(report['candidates']) / 'commerce-stock.json').read_text())
        self.assertEqual((stock['not_before_gmt'], stock['catalog_mode']), ('2026-12-21T00:00:00', 'dynamic_reviewed'))
        self.assertNotIn('channel_tax_policy', stock)

    def test_blockers(self):
        def identity(): self.cohort['active_mappings'][0]['sku'] = 'other'
        def item(): self.cohort['active_mappings'][1]['erp_item_code'] = 'other'
        def empty(): self.cohort.update(active_mappings=[], order_mappings=[])
        def writer(): self.write_order(dict(self.order, publication_enabled=True))
        def staged(): self.write(self.args.run_dir / 'commerce-order.json', '{}')
        def policy(): self.write(self.args.etc_dir / 'commerce-stock.json', '{"catalog_mode": "legacy_24"}')
        def already(): self.write_order(dict(self.order, catalog_mode='dynamic_reviewed'))
        cases = ((identity, 'identity_differs_from_the_fixed_list:62'), (item, 'identity_differs_from_the_fixed_list:63'),
                 (empty, 'check_stopped'), (writer, 'order_worker_still_publishes_stock'),
                 (staged, 'staged_order_policy_differs'), (policy, 'another_stock_policy_is_installed'), (already, 'order_policy_is_already_dynamic'),
                 (lambda: self.shop_products.append('12:source_key'), 'shop_product:12:source_key'),
                 (lambda: self.erp_missing.add('I70'), 'erp_item_missing_or_disabled:I70'),
                 (lambda: self.login_problems.append('the login is worker'), 'stock_login:the login is worker'),
                 (lambda: self.component_blockers.append('role_environment_requirements'), 'stock_component:role_environment'),
                 (lambda: setattr(self, 'admission_error', 'Admission mappings differ'), 'check_stopped:Admission mappings differ'))
        for change, expected in cases:
            self.tearDown(); self.doCleanups(); self.setUp()
            change()
            with self.subTest(expected):
                code, report = self.cli('plan')
                self.assertEqual(code, 1); self.assertTrue(any(b.startswith(expected) for b in report['blockers']), report['blockers'])
                self.assertEqual(self.host.count, 0); self.assertNotIn('candidates', report)

    def test_shop_settings_are_compared_before_anything_stops(self):
        for change, expected in ((dict(cutoff=1795402930), 'shop_cutoff_differs:policy=1797811200,shop=1795402930'),
                                 (dict(cutoff='1797811200', cutoff_type='string'), 'shop_cutoff_is_not_an_integer:string'),
                                 (dict(cutoff=None, cutoff_type='NULL'), 'shop_cutoff_is_not_an_integer:NULL'),
                                 (dict(home='https://other.example'), 'shop_origin_differs'), (dict(enabled=False), 'shop_integration_disabled'),
                                 (dict(manager=False), 'shop_user_cannot_manage_stock'),
                                 (dict(missing=['rootedops_mp_stock']), 'shop_function_missing:rootedops_mp_stock')):
            good = self.shop
            with self.subTest(expected):
                self.shop = dict(good, **change)
                code, report = self.cli('plan')
                self.assertEqual((code, report['blockers']), (1, [expected]))
                self.shop = good
                self.planned()
                self.shop = dict(good, **change)  # changed after the review
                with self.assertRaisesRegex(cut.Stopped, expected):
                    self.cli('apply')
            self.shop = good
            # The previous publisher and admission never noticed.
            self.assertEqual(self.host.count, 0)
            self.assertEqual((self.host.units[LEGACY]['ActiveState'], self.host.units[LEGACY]['UnitFileState']), ('active', 'enabled'))
            self.assertEqual(self.host.units[ADMISSION]['ActiveState'], 'active')
            self.assertTrue((self.args.run_dir / 'commerce-order-worker-authorized').exists())

    def test_the_established_stock_cutoff_is_kept_apart_from_order_admission(self):
        self.shop['cutoff'] = 1795402930  # 2026-11-23T03:02:10
        policy = self.args.etc_dir / 'orders.json'
        self.write(policy, json.dumps(dict(not_before_gmt='2026-11-23T03:02:10')))
        self.write(self.args.systemd_dir / cut.LEGACY_SERVICE, f'[Service]\nExecStart=/x/python publish.py --config {policy} --worker-env y\n')
        report = self.planned()
        self.assertEqual((report['stock_cutoff']['source'], report['stock_cutoff']['policy']), ('policy of the previous stock publisher', 1795402930))
        self.cli('apply')
        self.assertEqual(json.loads((self.args.etc_dir / 'commerce-stock.json').read_text())['not_before_gmt'], '2026-11-23T03:02:10')
        self.assertEqual(json.loads(self.args.order_policy.read_text())['not_before_gmt'], '2026-12-21T00:00:00')

    def test_apply_repeat_and_rollback(self):
        self.planned()
        code, report = self.cli('apply')
        self.assertEqual((code, report['state']), (0, 'complete'))
        self.assertEqual({k: (v['ActiveState'], v['UnitFileState']) for k, v in self.host.units.items()},
                         {LEGACY: ('inactive', 'disabled'), ADMISSION: ('active', 'static'), STOCK: ('active', 'static')})
        order = json.loads(self.args.order_policy.read_text())
        self.assertEqual(order, dict(self.order, catalog_mode='dynamic_reviewed'))
        count = self.host.count
        code, report = self.cli('apply')
        self.assertTrue(report['already_complete']); self.assertEqual(self.host.count, count)
        self.assertTrue(self.cli('status')[1]['one_stock_publisher'])
        # The previous list is refused once the catalog moved on, and nothing stops because of the attempt.
        keep = self.cohort['active_mappings']
        self.cohort['active_mappings'] = keep + [mapping(90)]
        with self.assertRaisesRegex(cut.Stopped, 'non-legacy active.*continue with apply'):
            self.cli('rollback')
        self.assertEqual(self.host.count, count); self.assertEqual(self.host.units[STOCK]['ActiveState'], 'active')
        self.cohort['active_mappings'] = keep
        self.assertEqual(self.cli('rollback')[1]['state'], 'rolled_back')
        self.assertEqual(json.loads(self.args.order_policy.read_text()), self.order)
        self.assertFalse((self.args.etc_dir / 'commerce-stock.json').exists())
        self.assertFalse((self.args.run_dir / 'commerce-stock-authorized').exists())
        self.assertEqual((self.host.units[LEGACY]['ActiveState'], self.host.units[LEGACY]['UnitFileState']), ('active', 'enabled'))
        self.assertEqual(self.host.units[ADMISSION]['ActiveState'], 'active')
        self.planned(); self.assertEqual(self.cli('apply')[1]['state'], 'complete')

    def test_every_interruption_can_be_resumed_or_rolled_back(self):
        self.planned(); self.cli('apply'); total = self.host.count
        self.assertGreater(total, 8)
        for finish in ('apply', 'rollback'):
            for reboot in (False, True):
                for point in range(1, total + 1):
                    self.doCleanups(); self.setUp(); self.planned()
                    self.host.fail_at = point
                    with self.subTest(finish=finish, reboot=reboot, point=point):
                        with self.assertRaises(Interrupted):
                            self.cli('apply')
                        self.host.fail_at = None
                        if reboot:  # tmpfs is empty and only enabled timers start
                            for path in self.args.run_dir.iterdir():
                                path.unlink()
                            for unit in self.host.units.values():
                                unit['ActiveState'] = 'active' if unit['UnitFileState'] == 'enabled' else 'inactive'
                        self.one_publisher()
                        code, report = self.cli(finish)
                        self.assertEqual((code, report['state']), (0, 'complete' if finish == 'apply' else 'rolled_back'))
                        self.assertEqual(self.host.units[LEGACY]['ActiveState'] == 'active', finish == 'rollback')
                        self.assertEqual(self.host.units[ADMISSION]['ActiveState'], 'active')

    def test_apply_refuses_what_was_not_reviewed(self):
        self.args.confirm_plan_sha256 = '0' * 64
        with self.assertRaisesRegex(cut.Stopped, 'No stored plan'):
            self.cli('apply')
        self.planned(); self.cohort['cohort_revision'] = 'r2'
        with self.assertRaisesRegex(cut.Stopped, 'changed since the plan'):
            self.cli('apply')
        self.assertEqual(self.host.count, 0)

    def test_a_policy_edited_during_an_interruption_is_never_overwritten(self):
        self.planned(); self.host.fail_at = 3
        with self.assertRaises(Interrupted):
            self.cli('apply')
        self.host.fail_at = None
        edited = dict(self.order, not_before_gmt='2027-01-01T00:00:00'); self.write_order(edited)
        with self.assertRaisesRegex(cut.Stopped, 'changed after the plan'):
            self.cli('apply')
        self.assertEqual(json.loads(self.args.order_policy.read_text()), edited)
        self.assertNotEqual(self.host.units[STOCK]['ActiveState'], 'active')

    def test_a_failed_publication_leaves_both_publishers_and_admission_off(self):
        self.planned()
        self.publish = lambda: self.write(self.args.stock_state / 'last-readback.json', '{"publication":{"status":"published","revision":1},"products":[]}')
        with self.assertRaisesRegex(cut.Stopped, 'does not cover'):
            self.cli('apply')
        self.assertEqual({v['ActiveState'] for v in self.host.units.values()}, {'inactive'})

    def test_a_stock_run_that_failed_or_did_nothing_is_not_accepted(self):
        self.planned(); self.publish(authorized=False)  # an old readback must not count
        for change, reason in (('stock_run_fails', 'did not succeed'), ('stock_run_silent', 'no new readback')):
            setattr(self, change, True)
            with self.subTest(change), self.assertRaisesRegex(cut.Stopped, reason):
                self.cli('apply')
            setattr(self, change, False)
        (self.args.run_dir / 'commerce-stock.env').unlink(); self.projections = ()
        with self.assertRaisesRegex(cut.Stopped, 'commerce-stock.env is missing'):
            self.cli('apply')
        self.projections = ('commerce-stock.env', 'commerce-order-worker.env')
        self.assertEqual(self.cli('apply')[0], 0)

    def test_admission_that_was_off_stays_off(self):
        (self.args.run_dir / 'commerce-order-worker-authorized').unlink(); self.host.units[ADMISSION]['ActiveState'] = 'inactive'
        self.planned(); code, report = self.cli('apply')
        self.assertEqual((code, report['order_admission']), (0, 'was not authorized before; left off'))
        self.assertEqual(self.host.units[ADMISSION]['ActiveState'], 'inactive')

    def test_a_running_backup_blocks_the_cutover(self):
        import fcntl
        self.args.backup_lock.mkdir()
        with (self.args.backup_lock / '.rootedops-backup.lock').open('a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            with self.assertRaisesRegex(cut.Stopped, 'backup'):
                self.cli('plan')


if __name__ == '__main__':
    unittest.main()
