"""Standing authorization across reboots, with the real unit files and policies and a simulated systemd and database."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'integrations/commerce'), str(ROOT / 'tests')]
import commerce_shipping_worker_env as shipping  # noqa: E402
import commerce_standing as standing  # noqa: E402
import deploy_commerce_release_b as deploy  # noqa: E402
from test_commerce_release_b_deploy import SAMPLE_ENV  # noqa: E402

ENV = dict(SAMPLE_ENV, COMMERCE_STOCK_MP_DSN='postgresql://stock:synthetic@127.0.0.1/mp', MP_SHIPPING_DATABASE_URL='postgresql://ship:synthetic@127.0.0.1/mp',
           MP_SHIPPING_USPS_ENVIRONMENT='production')
ORDER = dict(automation_enabled=True, automatic_capture=True, channel_tax_policy=dict(enabled=True, policy_id='tax', prepayment_required=True),
             routine_order_policy=dict(enabled=True, policy_id='ordinary', tax_policy_id='tax'), mappings={'1': {}})
RUNNING = ('checkout-tax', 'operator', 'catalog-requests', 'catalog-metadata', 'admission', 'stock', 'notifications', 'usps-label', 'usps-tracking')
sha = lambda path: hashlib.sha256(Path(path).read_bytes()).hexdigest()  # noqa: E731
timer = lambda component: standing.UNITS[component][0]  # noqa: E731


class Host:
    """systemd, Docker and PostgreSQL as far as this module uses them."""
    def __init__(self, base):
        self.systemd, self.active, self.enabled, self.starts, self.stops = base / 'systemd', set(), {'docker.service'}, [], []
        self.database, self.wordpress, self.refuse_start = dict(system_identifier='7001', database_oid='16384', position='1000'), True, set()
        self.tables, self.extra = {}, {}

    def reboot(self):
        self.active, self.starts, self.stops, self.tables = set(), [], [], {}

    def fragment(self, unit):
        name = unit if (self.systemd / unit).is_file() else unit.partition('@')[0] + '@.' + unit.rpartition('.')[2]
        return self.systemd / name if (self.systemd / name).is_file() else None

    def run(self, argv, *, input=None, **_):
        ok = lambda out='', code=0: SimpleNamespace(returncode=code, stdout=out, stderr='')  # noqa: E731
        if argv[0] == 'nft':
            if argv[1] == '-f':
                self.tables['inet rootedops_order_operator'] = input; return ok()
            return ok(''.join(f'table {t}\n' for t in self.tables)) if argv[1] == 'list' else ok(self.tables[' '.join(argv[4:])])
        if argv[0] != 'systemctl':
            if '--authorize' in argv:
                config, projection = argv[argv.index('--config') + 1], argv[argv.index('--authorize') + 1]
                if not self.wordpress:
                    return SimpleNamespace(returncode=1, stdout='', stderr='Stock publication refused: WordPress does not match this stock policy: shop_configuration_unreadable')
                target = self.database['system_identifier'] + self.database['database_oid']
                return ok(json.dumps(dict(authorization=f'stock:{sha(config)}\nprojection:{sha(projection)}\ntarget:{target}\n', target=target)))
            found = {}
            for line in Path(argv[-1]).read_text().splitlines():
                if standing.DATABASE_SETTING.fullmatch(line.partition('=')[0]):
                    found[line.partition('=')[0]] = dict(self.database, database='mp') if self.database else dict(error='OperationalError')
            return ok(json.dumps(found))
        action, unit = argv[1], argv[-1]
        if action == 'show':
            path, state = self.fragment(unit), 'active' if unit in self.active else 'inactive'
            folders = [self.systemd / (n + '.d') for n in {unit, path.name if path else unit}]
            values = dict(LoadState='loaded' if path else 'not-found', ActiveState=state, FragmentPath=str(path or ''),
                          DropInPaths=' '.join(str(p) for f in folders if f.is_dir() for p in sorted(f.glob('*.conf'))),
                          UnitFileState='enabled' if unit in self.enabled else 'static', TriggeredBy='', Type='simple')
            values.update(self.extra.get(unit, {}))
            return ok(''.join(f'{n}={values[n]}\n' for n in values if n in argv))
        if action == 'start':
            for name in argv[2:]:
                self.starts.append(name)
                if name in self.refuse_start:
                    return ok(code=1)
                self.active.add(name)
        elif action == 'stop':
            self.stops.append(unit); self.active.discard(unit)
        elif action == 'enable':
            self.enabled.update(argv[2:])
        elif action == 'list-units':
            return ok(''.join(f'{u} loaded active running x\n' for u in sorted(self.active)) if '--state=active' in argv else '')
        return ok()


class StandingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.run_dir, self.etc, self.host = self.base / 'run', self.base / 'etc', Host(self.base)
        self.etc.mkdir(); self.dotenv = self.base / '.env'; self.env = dict(ENV, LOCAL_STAGING_PARENT=str(self.base)); self.write_env()
        self.machine = dict(machine_id='m1', serial='51112222')
        # Unit files name /run/rootedops and /etc/rootedops; the module maps both to its directories.
        deploy.install_units(ROOT, self.host.systemd)
        for name in ('label', 'tracking'):
            for kind in ('service', 'timer'):
                shutil.copy(ROOT / f'config/systemd/dank-usps-{name}@.{kind}', self.host.systemd)
        self.private(self.etc / 'commerce-notifications.json', '{"enabled": true}')
        self.private(self.etc / 'commerce-stock.json', '{"catalog_mode": "dynamic_reviewed"}')
        self.private(self.etc / 'commerce-order-operator.json', '{"enabled": true}')
        self.keeper = self.new()

    def new(self, **options):
        return standing.Standing(**dict(dict(state_dir=self.base / 'state', run_dir=self.run_dir, etc_dir=self.etc, runtime_root=self.base, dotenv=self.dotenv,
                                             run=self.host.run, machine=lambda: dict(self.machine), wait=lambda s: None), **options))

    def private(self, path, text):
        path.parent.mkdir(exist_ok=True); path.write_text(text); path.chmod(0o600)

    def write_env(self, **changes):
        self.env.update(changes); self.private(self.dotenv, ''.join(f'{k}={v}\n' for k, v in self.env.items()))

    def activate(self, *components, start=True):
        """The documented manual activation."""
        self.run_dir.mkdir(exist_ok=True)
        configs = {'admission': self.run_dir / 'commerce-order.json', 'checkout-tax': self.run_dir / 'commerce-checkout-tax.json',
                   'notifications': self.etc / 'commerce-notifications.json', 'stock': self.etc / 'commerce-stock.json',
                   'catalog-requests': self.run_dir / 'commerce-catalog-requests.env', 'catalog-metadata': self.run_dir / 'commerce-catalog-metadata.env'}
        for component in components:
            if component.startswith('usps'):
                shipping.project(self.dotenv, self.run_dir / 'mp-shipping.env')
            else:
                deploy.project_roles(self.dotenv, self.run_dir, list(deploy.scoped.COMPONENT_ROLES[component]))
            if component in ('admission', 'checkout-tax'):
                self.private(configs[component], json.dumps(ORDER))
            if component in configs:
                deploy.activate_component(component, self.run_dir, configs[component], sha(configs[component]), etc_dir=self.etc, run=self.host.run)
            else:
                self.private(self.run_dir / self.keeper.markers(component)[0], '')
            if start:
                self.host.run(['systemctl', 'start', timer(component)])

    def enroll(self):
        return self.keeper.enroll(self.keeper.enroll()['enrollment_sha256'])

    def reboot(self, *, orderly=True):
        if orderly:
            self.keeper.observe()
        shutil.rmtree(self.run_dir, ignore_errors=True)
        self.host.reboot(); self.keeper = self.new()

    def assertRunning(self, *components):
        self.assertEqual({timer(c) for c in components}, self.host.active - set(standing.BOOT_UNITS))

    # --- 1. an ordinary reboot
    def test_an_ordinary_reboot_restores_the_production_topology(self):
        self.activate(*RUNNING)
        self.host.tables['inet rootedops_order_operator'] = 'table inet rootedops_order_operator { reviewed }'
        self.assertIn('not enrolled', ' '.join(self.keeper.status()['attention']))
        report = self.enroll()
        self.assertEqual((report['not_covered'], sorted(report['components'])), ({}, sorted(RUNNING)))
        self.assertTrue(set(standing.BOOT_UNITS) <= self.host.enabled)
        self.assertEqual(self.keeper.status()['attention'], [])
        before = {p.name: p.read_bytes() for p in self.run_dir.iterdir() if not p.name.startswith('commerce-session')}
        for _ in range(2):
            self.reboot()
            self.assertEqual(self.host.active, set())
            result = self.keeper.resume()
            self.assertEqual((result['ok'], len(result['started'])), (True, len(RUNNING)), result)
            self.assertRunning(*RUNNING)
            after = {p.name: p.read_bytes() for p in self.run_dir.iterdir() if p.name not in ('commerce-session.json', 'commerce-resume.json')}
            self.assertEqual(before, after)
            self.assertEqual({p.stat().st_mode & 0o077 for p in self.run_dir.iterdir()}, {0})
            self.assertIn('reviewed', self.host.tables['inet rootedops_order_operator'])
            self.assertEqual(len(self.host.starts), len(set(self.host.starts)))
            self.host.run(['systemctl', 'start', standing.OBSERVE])
        # The boot service may run again at any time. It starts nothing twice.
        self.keeper.resume(); self.assertEqual(len(self.host.starts), len(RUNNING) + 1)
        for path in (self.base / 'state').rglob('*'):
            self.assertFalse(path.stat().st_mode & 0o077, path)
        self.assertNotIn('synthetic', (self.base / 'state/standing.json').read_text() + json.dumps(self.keeper.status()) + json.dumps(result))

    # --- 2. late dependencies
    def test_late_docker_database_and_wordpress_are_waited_for(self):
        self.activate('stock', 'admission', 'usps-label'); self.enroll(); self.reboot()
        database, self.host.database = self.host.database, None
        result = self.keeper.resume()
        self.assertEqual((result['ok'], sorted(result['waiting']), result['refused']), (False, ['admission', 'stock', 'usps-label'], {}))
        self.assertEqual((self.host.starts, list(self.run_dir.glob('*-authorized'))), ([], []))
        self.host.database, self.host.wordpress = database, False
        result = self.keeper.resume()
        self.assertEqual(list(result['waiting']), ['stock']); self.assertRunning('admission', 'usps-label')
        self.host.wordpress = True
        self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('stock', 'admission', 'usps-label')
        self.assertEqual(len(self.host.starts), 3)

    def test_a_unit_that_does_not_start_is_tried_again(self):
        self.activate('notifications'); self.enroll(); self.reboot(); self.host.refuse_start = {timer('notifications')}
        self.assertEqual(list(self.keeper.resume()['waiting']), ['notifications'])
        self.host.refuse_start = set(); self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('notifications')

    # --- 3. paused, disabled and revoked components
    def test_what_was_paused_stays_paused(self):
        self.activate('stock', 'admission', 'notifications', 'usps-label'); self.activate('usps-tracking', start=False); self.enroll()
        self.keeper.change('stock', 'held')                              # the command
        self.host.run(['systemctl', 'stop', timer('admission')])         # plain systemctl
        self.reboot(); self.assertTrue(self.keeper.resume()['ok'])
        self.assertRunning('notifications', 'usps-label')
        self.assertTrue((self.run_dir / 'commerce-stock-authorized').is_file())  # paused, not revoked
        self.reboot(orderly=False); self.keeper.resume(); self.assertRunning('notifications', 'usps-label')
        self.assertTrue(self.keeper.change('stock', 'running')['ok'])
        self.host.run(['systemctl', 'start', timer('admission')])
        self.reboot(); self.keeper.resume(); self.assertRunning('notifications', 'usps-label', 'stock', 'admission')

    def test_the_documented_policy_change_keeps_admission_off_until_resume(self):
        """commerce-policy-renewal.md: hold, activate the new policy, resume."""
        self.activate('admission'); self.enroll(); self.keeper.change('admission', 'held')
        self.reboot(orderly=False); self.keeper.resume(); self.assertRunning()
        self.activate('admission', start=False); self.keeper.record('admission')
        self.keeper.change('admission', 'running'); self.assertRunning('admission')
        self.reboot(orderly=False); self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('admission')

    def test_a_pause_between_two_attempts_of_the_boot_service_is_kept(self):
        self.activate('stock', 'admission'); self.enroll(); self.reboot(); self.host.wordpress = False
        self.keeper.resume(); self.assertRunning('admission')
        self.host.run(['systemctl', 'stop', timer('admission')])
        self.host.wordpress = True; self.keeper.resume(); self.assertRunning('stock')

    def test_a_shutdown_before_the_boot_service_finished_is_not_a_pause(self):
        self.activate('stock', 'admission'); self.enroll(); self.reboot()
        database, self.host.database = self.host.database, None
        self.keeper.resume(); self.reboot(); self.host.database = database
        self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('stock', 'admission')

    def test_revoked_components_do_not_come_back(self):
        self.activate('stock', 'admission', 'notifications'); self.enroll()
        self.keeper.forget(['stock']); deploy.rollback_component('stock', self.run_dir); self.host.active.discard(timer('stock'))
        (self.run_dir / 'commerce-order-worker-authorized').unlink()  # removed by hand, as older instructions say
        self.host.active.discard(timer('admission'))
        self.assertIn('Its authorization is missing', ' '.join(self.keeper.status()['attention']))
        self.reboot(); self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('notifications')
        self.assertFalse((self.run_dir / 'commerce-order-worker-authorized').exists())

    def test_a_component_with_a_policy_but_no_authorization_is_never_started(self):
        self.activate('stock'); self.enroll(); self.reboot(); self.keeper.resume()
        self.assertRunning('stock')  # commerce-notifications.json is installed, but nobody activated it
        self.assertEqual([p.name for p in self.run_dir.glob('*-authorized')], ['commerce-stock-authorized'])

    # --- 4. and 5. deployments
    def test_activation_after_enrollment_needs_no_second_enrollment(self):
        self.activate('stock'); self.enroll()
        self.activate('notifications', start=False)
        self.assertEqual(self.keeper.record('notifications'), dict(survives_reboot=True, units={timer('notifications'): 'held'}))
        self.reboot(); self.keeper.resume(); self.assertRunning('stock')
        self.keeper.change('notifications', 'running'); self.assertRunning('stock', 'notifications')
        for _ in range(3):  # repeated upgrades and enrollments change nothing
            self.keeper.record('stock'); self.enroll()
        self.reboot(); self.keeper.resume(); self.assertRunning('stock', 'notifications')

    def test_an_interrupted_deployment_keeps_its_timers_off_until_one_succeeds(self):
        self.activate('stock', 'admission', 'operator'); self.enroll()
        timers = [timer('admission'), timer('stock')]
        self.private(self.run_dir / 'commerce-deploy-paused-timers', '\n'.join(timers))
        self.host.active -= set(timers)
        self.reboot(); self.keeper.resume(); self.assertRunning('stock', 'admission', 'operator')  # nothing had been changed yet
        self.keeper.deployment(timers); self.host.active -= set(timers)
        for _ in range(2):
            self.reboot(); result = self.keeper.resume()
            self.assertEqual((sorted(result['refused']), result['waiting']), (['admission', 'stock'], {})); self.assertRunning('operator')
        self.assertIn('Run it again', ' '.join(self.keeper.status()['attention']))
        self.assertEqual(self.keeper.deployment(), sorted(timers))
        for unit in timers:
            self.host.run(['systemctl', 'start', unit])
        self.keeper.deployment([]); self.assertEqual(self.keeper.status()['attention'], [])
        self.host.active.discard(timer('stock')); self.keeper.record('stock', keep_units=True)  # an upgrade stops it for a moment
        self.assertEqual(self.new().load()['components']['stock']['units'], {timer('stock'): 'running'}); self.host.active.add(timer('stock'))
        self.reboot(); self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('stock', 'admission', 'operator')

    def test_a_hold_during_a_backup_or_upgrade_is_final(self):
        self.activate('stock', 'admission'); self.enroll()
        for name in standing.PAUSED:
            self.private(self.run_dir / name, timer('stock') + '\n' + timer('admission') + '\n')
        self.keeper.deployment([timer('stock'), timer('admission')])
        self.keeper.change('stock', 'held')
        self.assertEqual(self.keeper.deployment(), [timer('admission')])
        for name in standing.PAUSED:  # both tools start only what is still listed
            self.assertEqual((self.run_dir / name).read_text(), timer('admission') + '\n'); (self.run_dir / name).unlink()
        self.keeper.deployment([]); self.host.active.add(timer('stock'))  # even if something started it
        self.reboot(); self.keeper.resume(); self.assertRunning('admission')

    def test_revoking_drops_a_component_from_an_interrupted_upgrade(self):
        self.activate('stock', 'admission'); self.enroll(); self.keeper.deployment([timer('stock'), timer('admission')])
        self.keeper.forget(['stock']); self.assertEqual(self.keeper.deployment(), [timer('admission')])
        self.keeper.fence('restore'); self.assertEqual(self.keeper.deployment(), [])

    def test_both_kinds_of_admission_are_revoked_together(self):
        for kept, named in (('gift-admission', 'admission'), ('admission', 'gift-admission')):
            self.activate('admission'); self.enroll(); record = self.keeper.load()
            record['components'][kept] = record['components'].pop('admission'); self.keeper.save(record)
            self.keeper.forget([named]); self.assertEqual(self.keeper.load()['components'], {})

    def test_an_upgrade_never_drops_a_component_silently(self):
        self.activate('stock'); self.enroll(); database, self.host.database = self.host.database, None
        self.assertFalse(self.keeper.record('stock', keep_units=True)['survives_reboot'])
        self.host.database = database; self.reboot(); self.keeper.resume(); self.assertRunning('stock')

    def test_enrollment_waits_for_a_backup_or_upgrade(self):
        self.activate('stock'); self.private(self.run_dir / standing.PAUSED[1], timer('stock') + '\n'); self.host.active.discard(timer('stock'))
        with self.assertRaisesRegex(standing.Refused, 'has units paused'):
            self.keeper.enroll()

    def test_an_authorization_made_with_touch_is_accepted(self):
        self.activate('operator'); (self.run_dir / 'commerce-order-operator-authorized').chmod(0o644)
        self.assertEqual(self.enroll()['not_covered'], {})

    # --- 6. changed policies, credentials and targets
    def test_changed_policies_and_credentials_keep_only_their_component_off(self):
        self.activate('stock', 'admission', 'notifications', 'operator', 'usps-label'); self.enroll()
        self.private(self.etc / 'commerce-notifications.json', '{"enabled": true, "send_delivered_email": true}')
        self.private(self.etc / 'commerce-order-operator.json', '{"enabled": true, "mode": "review"}')
        self.write_env(MP_SHIPPING_DATABASE_URL='postgresql://ship:rotated@127.0.0.1/mp')
        expected = {'notifications', 'operator', 'usps-label'}
        warned = {a.partition(':')[0] for a in self.keeper.status()['attention']}
        self.assertEqual(warned, expected)  # verify says so before any reboot
        self.reboot(); result = self.keeper.resume()
        self.assertEqual((set(result['refused']), result['waiting']), (expected, {})); self.assertRunning('stock', 'admission')
        self.assertFalse((self.run_dir / 'commerce-notifications-authorized').exists())
        self.assertNotIn('rotated', json.dumps(result))
        self.activate('notifications', 'usps-label', 'operator')  # the reviewed way back
        for component in expected:
            self.assertTrue(self.keeper.record(component)['survives_reboot'])
        self.reboot(); self.assertTrue(self.keeper.resume()['ok'])

    def test_a_damaged_approved_policy_is_refused(self):
        self.activate('admission'); self.enroll(); self.reboot()
        for path in (self.base / 'state/approved').iterdir():
            path.write_text(json.dumps(dict(ORDER, publication_enabled=True)))
        self.assertIn('damaged', self.keeper.resume()['refused']['admission']); self.assertRunning()

    def test_another_or_restored_database_is_refused(self):
        for name, change in dict(server=dict(system_identifier='7002'), recreated=dict(database_oid='99'), older=dict(position='999')).items():
            with self.subTest(name):
                self.doCleanups(); self.setUp()
                self.activate('stock', 'usps-label', 'checkout-tax'); self.enroll(); self.reboot()
                self.host.database.update(change)
                result = self.keeper.resume()
                self.assertEqual(set(result['refused']), {'stock', 'usps-label'}); self.assertRunning('checkout-tax')
                self.assertEqual([p.name for p in self.run_dir.glob('*-authorized')], ['commerce-checkout-tax-authorized'])

    def test_a_setting_that_a_reboot_could_not_rebuild_is_named_at_enrollment(self):
        self.activate('stock', 'notifications', 'admission')
        self.write_env(COMMERCE_STOCK_MP_DSN='postgresql://stock:newer@127.0.0.1/mp')
        folder = self.host.systemd / 'rootedops-commerce-notifications.service.d'; folder.mkdir()
        (folder / 'local.conf').write_text('[Service]\nEnvironmentFile=/run/rootedops/handmade.env\n')
        report = self.keeper.enroll()
        self.assertIn('differs from .env', report['not_covered']['stock'])
        self.assertEqual(sorted(report['components']), ['admission', 'notifications'])
        with self.assertRaisesRegex(standing.Refused, 'would no longer start: stock'):  # never dropped silently
            self.enroll()
        self.keeper.enroll(self.keeper.enroll(drop=['stock'])['enrollment_sha256'], ['stock'])
        self.assertIn('stock: a reboot would leave it off', ' '.join(self.keeper.status()['attention']))

    # --- overrides
    def test_existing_overrides_are_followed_and_never_written(self):
        folder = self.host.systemd / 'rootedops-order-operator.service.d'; folder.mkdir()
        text = '[Service]\nEnvironmentFile=\nEnvironmentFile=/etc/rootedops/commerce-order-operator.env\n'
        (folder / 'standalone.conf').write_text(text)
        self.private(self.etc / 'commerce-order-operator.env', 'COMMERCE_ORDER_OPERATOR_TOKEN=synthetic\n')
        self.activate('operator'); self.enroll(); self.reboot()
        self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('operator')
        self.assertEqual((folder / 'standalone.conf').read_text(), text)
        self.private(self.etc / 'commerce-order-operator.env', 'COMMERCE_ORDER_OPERATOR_TOKEN=other\n')
        self.reboot(); self.assertIn('commerce-order-operator.env changed', self.keeper.resume()['refused']['operator'])

    def test_a_temporary_override_is_not_silently_lost(self):
        self.activate('stock')
        self.host.extra['rootedops-stock-publisher.service'] = dict(DropInPaths='/run/systemd/system/rootedops-stock-publisher.service.d/x.conf')
        self.assertIn('temporary override', self.keeper.enroll()['not_covered']['stock'])

    def test_running_units_that_nothing_starts_again_are_named(self):
        self.host.active.add('dank-handmade.service')
        self.assertIn('dank-handmade.service is running, but nothing starts it', ' '.join(self.keeper.status()['attention']))
        self.host.enabled.add('dank-handmade.service'); self.assertEqual(self.keeper.status()['attention'], [])

    # --- 7. backup and restore
    def test_a_reboot_during_a_backup_starts_what_the_backup_had_stopped(self):
        self.activate('stock', 'admission'); self.enroll()
        self.private(self.run_dir / 'commerce-backup-paused-units', timer('stock') + '\n'); self.host.active.discard(timer('stock'))
        self.reboot(); self.keeper.resume(); self.assertRunning('stock', 'admission')

    def test_nothing_starts_while_a_backup_runs(self):
        import fcntl
        self.activate('stock'); self.enroll(); self.reboot()
        with (self.base / '.rootedops-backup.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('backup', self.keeper.resume()['waiting']['all']); self.assertRunning()
        self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('stock')

    def test_a_same_host_restore_stays_fenced_until_a_reviewed_release(self):
        self.activate(*RUNNING); self.enroll()
        report = self.keeper.fence('restore of 20261224')
        self.assertIn(timer('stock'), report['stopped']); self.assertRunning()
        self.assertEqual(list(self.run_dir.glob('*-authorized')), [])
        for _ in range(2):
            self.reboot(); result = self.keeper.resume()
            self.assertEqual((result['ok'], result['started']), (True, [])); self.assertRunning()
        with self.assertRaisesRegex(standing.Refused, 'fenced'):
            self.keeper.refuse_fenced()
        self.assertFalse(self.keeper.resume(['stock'])['ok']); self.assertRunning()
        review = self.keeper.enroll()
        self.assertIn('restore of 20261224', review['releases_fence']); self.assertEqual(review['forgets'], sorted(RUNNING))
        self.keeper.enroll(review['enrollment_sha256'])
        self.reboot(); self.keeper.resume(); self.assertRunning()  # released, but every component needs its own activation
        self.keeper.refuse_fenced(); self.activate('stock'); self.keeper.record('stock')
        self.reboot(); self.keeper.resume(); self.assertRunning('stock')

    def test_the_fence_waits_for_running_work_and_works_before_any_enrollment(self):
        self.activate('admission'); service = 'rootedops-order-admission.service'; self.host.active.add(service)
        waited = []
        keeper = self.new(wait=lambda s: (waited.append(s), self.host.active.discard(service) if len(waited) == 3 else None))
        keeper.fence('restore'); self.assertEqual(len(waited), 3); self.assertNotIn(service, self.host.stops)
        self.assertEqual(self.keeper.resume()['started'], [])
        with self.assertRaisesRegex(standing.Refused, 'fenced'):
            self.keeper.refuse_fenced()

    def test_a_file_named_fenced_is_enough(self):
        self.activate('stock'); self.enroll(); self.reboot()
        (self.base / 'state/fenced').touch()  # as from a rescue system, before a restored disk boots
        self.assertEqual(self.keeper.resume()['started'], []); self.assertRunning()

    # --- 8. new and cloned hosts
    def test_a_new_installation_starts_nothing(self):
        self.assertEqual(self.keeper.resume()['started'], []); self.assertFalse((self.base / 'state').exists())
        self.assertEqual(self.keeper.observe(), dict(observed=False)); self.assertEqual(self.keeper.status()['attention'], [])

    def test_a_clone_or_reinstalled_host_starts_nothing(self):
        for change in (dict(serial='51113333'), dict(machine_id='m2'), dict(serial='')):
            with self.subTest(change):
                self.doCleanups(); self.setUp()
                self.activate(*RUNNING); self.enroll(); self.reboot(); self.machine.update(change)
                result = self.keeper.resume()
                self.assertIn('This is another', result['refused']['all']); self.assertRunning()
                self.assertEqual(list(self.run_dir.glob('*')) if self.run_dir.is_dir() else [], [])
                with self.assertRaisesRegex(standing.Refused, 'another'):
                    self.keeper.refuse_fenced()

    def test_network_hardware_tells_machines_without_a_serial_apart(self):
        recorded = dict(machine_id='m', serial='', macs=['a', 'b'])
        self.assertIsNone(standing.machine_problem(recorded, dict(machine_id='m', serial='', macs=['b'])))
        self.assertIn('another machine', standing.machine_problem(recorded, dict(machine_id='m', serial='', macs=['c'])))
        self.assertIn('another machine', standing.machine_problem(dict(recorded, macs=[]), dict(machine_id='m', macs=[])))
        for text in ('', 'Not Specified', 'Default string', '0', '0000-0000', 'To Be Filled By O.E.M.'):
            self.assertTrue(standing.PLACEHOLDER_SERIAL.fullmatch(text), text)
        self.assertFalse(standing.PLACEHOLDER_SERIAL.fullmatch('51112222'))

    def test_a_damaged_or_open_record_starts_nothing(self):
        self.activate('stock'); self.enroll(); path = self.base / 'state/standing.json'; good = path.read_text()
        for text, mode in (('{', 0o600), ('{"version": 2, "components": {}}', 0o600), (good, 0o644)):
            self.reboot(orderly=False); path.write_text(text); path.chmod(mode)
            self.assertIn('all', self.keeper.resume()['refused']); self.assertRunning()

    # --- 9. no authorization without a person
    def test_enrollment_records_only_what_was_reviewed(self):
        self.activate('stock'); digest = self.keeper.enroll()['enrollment_sha256']
        self.assertFalse((self.base / 'state/standing.json').exists())
        self.activate('admission')
        with self.assertRaisesRegex(standing.Refused, 'differs from what was reviewed'):
            self.keeper.enroll(digest)
        self.assertFalse((self.base / 'state/standing.json').exists())

    def test_an_interrupted_write_keeps_the_previous_record(self):
        self.activate('stock'); self.enroll(); real = os.replace
        def broken(source, target):
            raise OSError('power loss') if str(target).endswith('standing.json') else real(source, target)
        with mock.patch.object(standing.os, 'replace', broken), self.assertRaises(OSError):
            self.keeper.change('stock', 'held')
        self.reboot(orderly=False); self.assertTrue(self.keeper.resume()['ok']); self.assertRunning('stock')

    def test_the_restore_script_fences_before_it_changes_data(self):
        text = (ROOT / 'backup/restore-stack.sh').read_text()
        self.assertLess(text.index(' fence --reason'), text.index('log "Restoring non-database volumes"'))
        self.assertLess(text.index('sha256sum -c SHA256SUMS'), text.index(' fence --reason'))

    def test_only_the_boot_services_may_be_enabled(self):
        for path in (ROOT / 'config/systemd').iterdir():
            self.assertEqual('WantedBy=' in path.read_text(), path.name in standing.BOOT_UNITS, path.name)
        observed = (ROOT / 'config/systemd' / standing.OBSERVE).read_text()
        for units in standing.UNITS.values():
            for unit in units:
                self.assertIn(unit, observed)  # ordered after every unit, so stopped before them


if __name__ == '__main__':
    unittest.main()
