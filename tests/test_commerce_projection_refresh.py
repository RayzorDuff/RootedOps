"""Renewing runtime settings during an upgrade, with the simulated host of the standing authorization tests."""
import json
import unittest

import test_commerce_standing as base  # a module import, so that its own tests do not run twice
from test_commerce_standing import deploy, standing, timer
import commerce_projection_refresh as projections

ERP, SHIP = 'ERP_AUTHORIZATION', 'MP_SHIPPING_USPS_'
AUTHORIZED = {'admission', 'stock', 'catalog-requests', 'usps-label', 'usps-tracking'}


class RefreshTests(unittest.TestCase):
    setUp, new, private, write_env, activate, enroll, reboot, assertRunning = (
        getattr(base.StandingTests, n) for n in ("setUp", "new", "private", "write_env", "activate", "enroll", "reboot", "assertRunning"))

    def upgrade(self, *, fail=None):
        """What deploy_commerce.sh does: drain the timers, renew, record, start them again."""
        timers = [u for u in self.keeper.deployment()] or [u for u in sorted(self.host.active) if u.endswith('.timer')]
        self.keeper.deployment(timers); self.host.active -= set(timers)
        if fail:
            fail()
        renewed = projections.refresh(self.keeper)
        for component in renewed['refreshed']:
            self.assertTrue(self.keeper.record(component, keep_units=True)['survives_reboot'], component)
        for unit in timers:
            self.host.run(['systemctl', 'start', unit])
        self.keeper.deployment([])
        return renewed

    def rotate(self):
        self.write_env(**{ERP: 'token order:rotated-secret', 'COMMERCE_STOCK_MP_DSN': 'postgresql://stock:rotated-secret@127.0.0.1/mp',
                          SHIP + 'PICKUP_ENABLED': 'false', SHIP + 'PICKUP_PRODUCTION_AUTHORIZED': 'false', SHIP + 'PICKUP_PHONE': '5555550100',
                          SHIP + 'TRACKING_ENABLED': 'true', SHIP + 'TRACKING_API_VERSION': '3'})

    def test_an_upgrade_renews_rotated_credentials_and_a_reboot_still_works(self):
        self.activate(*AUTHORIZED); self.enroll(); markers = {p.name for p in self.run_dir.glob('*-authorized')}
        self.assertEqual(projections.review(self.keeper), dict(refresh={}, refused={}, finishing=[], endpoints_to_start=[]))
        self.rotate(); found = projections.review(self.keeper)
        self.assertEqual((set(found['refresh']), found['refused']), (AUTHORIZED, {}))
        self.assertEqual(found['refresh']['catalog-requests'], [ERP]); self.assertIn(SHIP + 'PICKUP_ENABLED', found['refresh']['usps-label'])
        self.assertNotIn('rotated-secret', json.dumps(found))
        self.assertTrue(self.keeper.status()['attention'])  # before: a reboot would leave them off
        self.assertEqual(set(self.upgrade()['refreshed']), AUTHORIZED)
        self.assertRunning(*AUTHORIZED); self.assertEqual({p.name for p in self.run_dir.glob('*-authorized')}, markers)
        self.assertEqual(self.keeper.status()['attention'], [])
        for name in ('commerce-order-worker.env', 'commerce-catalog-requests.env', 'commerce-stock.env'):
            self.assertIn('rotated-secret', (self.run_dir / name).read_text())
        self.assertNotIn('rotated-secret', (self.base / 'state/standing.json').read_text())
        self.reboot(); self.assertTrue(self.keeper.resume()['ok']); self.assertRunning(*AUTHORIZED)
        stops = len(self.host.stops); self.assertEqual(self.upgrade()['refreshed'], {})  # a repeat changes nothing
        self.assertEqual(len(self.host.stops), stops); self.assertRunning(*AUTHORIZED)

    def test_a_wider_change_is_named_and_changes_nothing(self):
        self.activate(*AUTHORIZED - {'usps-tracking'}); self.enroll(); good = dict(self.env)
        for component, name, value in (
                ('usps-label', SHIP + 'PICKUP_ENABLED', 'true'), ('usps-label', SHIP + 'PICKUP_PRODUCTION_AUTHORIZED', '"true"'),
                ('usps-label', SHIP + 'TRACKING_ENABLED', 'true'), ('usps-label', SHIP + 'ACCOUNT_NUMBER', '99'),
                ('stock', 'COMMERCE_STOCK_MP_DSN', 'postgresql://stock:synthetic@127.0.0.2/mp'),
                ('stock', 'COMMERCE_STOCK_MP_DSN', 'postgresql://other:synthetic@127.0.0.1/mp'),
                ('catalog-requests', 'COMMERCE_CATALOG_ERP_ORIGIN', 'https://other.example'), ('admission', 'CLOVER_LIVE_MERCHANT_ID', 'OTHER')):
            with self.subTest(name=name, value=value):
                before = {p.name: p.read_bytes() for p in self.run_dir.iterdir()}
                self.write_env(**{name: value, 'COMMERCE_CATALOG_REQUESTS_TOKEN': 'r' * 48})
                found = projections.review(self.keeper)
                self.assertIn(name, found['refused'][component]); self.assertTrue(projections.blockers(found))
                with self.assertRaisesRegex(standing.Refused, 'reviewed activation'):
                    projections.refresh(self.keeper)
                self.assertEqual({p.name: p.read_bytes() for p in self.run_dir.iterdir()}, before)
                self.env = dict(good); self.write_env()

    def test_what_was_off_stays_off(self):
        self.activate('admission', 'stock', 'usps-label'); self.enroll(); self.keeper.change('stock', 'held')
        deploy.project_roles(self.dotenv, self.run_dir, ['catalog-requests'])  # installed, never authorized
        unauthorized = (self.run_dir / 'commerce-catalog-requests.env').read_bytes()
        self.rotate(); self.env.pop(SHIP + 'TRACKING_ENABLED'); self.env.pop(SHIP + 'TRACKING_API_VERSION'); self.write_env()
        self.assertEqual(set(self.upgrade()['refreshed']), {'admission', 'stock', 'usps-label'})
        self.assertRunning('admission', 'usps-label')
        self.assertEqual((self.run_dir / 'commerce-catalog-requests.env').read_bytes(), unauthorized)
        self.assertFalse((self.run_dir / 'catalog-requests-authorized').exists())
        self.reboot(); self.keeper.resume(); self.assertRunning('admission', 'usps-label')
        self.keeper.change('stock', 'running'); self.assertRunning('admission', 'usps-label', 'stock')

    def test_an_interrupted_upgrade_is_finished_by_the_next_one(self):
        for point in range(1, 14):
            for reboot in (False, True):
                with self.subTest(point=point, reboot=reboot):
                    self.doCleanups(); self.setUp(); self.activate(*AUTHORIZED); self.enroll(); self.rotate()
                    count, real = [0], standing.write_private
                    def broken(path, data):
                        count[0] += 1
                        if count[0] == point:
                            raise KeyboardInterrupt
                        real(path, data)
                    def arm():
                        standing.write_private = broken
                    try:
                        self.upgrade(fail=arm); interrupted = False
                    except KeyboardInterrupt:
                        interrupted = True
                    finally:
                        standing.write_private = real
                    if interrupted and reboot:
                        self.reboot(orderly=False); self.keeper.resume()
                        self.assertFalse(self.host.active & {timer(c) for c in AUTHORIZED if c != 'catalog-requests'})
                    found = projections.review(self.keeper); markers = sorted(p.name for p in self.run_dir.glob('*authorized')); blocked = []
                    deploy.upgrade_authorizations(self.run_dir, self.etc, markers, blocked, found['finishing'])
                    self.assertEqual((blocked, found['refused']), ([], {}))
                    if not (interrupted and reboot):
                        self.upgrade(); self.assertRunning(*AUTHORIZED)
                        self.assertEqual(self.keeper.status()['attention'], [])
                        self.reboot(); self.assertTrue(self.keeper.resume()['ok']); self.assertRunning(*AUTHORIZED)

    def test_a_running_timer_or_an_unreadable_stock_target_stops_before_any_change(self):
        self.activate('admission', 'stock'); self.enroll(); self.rotate()
        before = {p.name: p.read_bytes() for p in self.run_dir.iterdir()}
        with self.assertRaisesRegex(standing.Refused, 'timer must be stopped'):
            projections.refresh(self.keeper)
        self.host.active.clear(); self.host.database['database_oid'] = '99'
        with self.assertRaisesRegex(standing.Refused, 'another target'):
            projections.refresh(self.keeper)
        self.assertEqual({p.name: p.read_bytes() for p in self.run_dir.iterdir()}, before)

    def test_local_overrides_are_followed_and_never_written(self):
        folder = self.host.systemd / 'dank-usps-label@production.service.d'; folder.mkdir()
        (folder / 'local.conf').write_text('[Service]\nEnvironment=LOCAL=1\n')
        self.activate('usps-label'); self.enroll(); self.write_env(**{SHIP + 'CLIENT_SECRET': 'rotated'}); self.upgrade()
        self.assertEqual((folder / 'local.conf').read_text(), '[Service]\nEnvironment=LOCAL=1\n'); self.assertRunning('usps-label')

    def test_an_approved_component_is_dropped_only_by_name(self):
        self.activate('stock', 'admission'); self.enroll(); (self.run_dir / 'commerce-stock-authorized').unlink()
        self.assertEqual(self.keeper.enroll()['needs_a_decision'], ['stock'])
        with self.assertRaisesRegex(standing.Refused, 'no longer start: stock'):
            self.enroll()
        self.assertIn('stock', self.keeper.load()['components'])
        self.keeper.enroll(self.keeper.enroll(drop=['stock'])['enrollment_sha256'], ['stock']); self.assertNotIn('stock', self.keeper.load()['components'])


if __name__ == '__main__':
    unittest.main()
