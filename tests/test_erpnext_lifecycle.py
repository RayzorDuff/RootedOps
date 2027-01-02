import gzip
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import erpnext_lifecycle as lifecycle  # noqa: E402

OLD, NEW = 'a' * 40, 'b' * 40
NONE = dict(changed=[], extra=[], missing=[])


class FakeHost:
    """The machine as the lifecycle sees it; `fail` names the operation that raises."""
    site, tag = 'erp.test', 'rootedops-erpnext:version-16'

    def __init__(self):
        self.running, self.image_at = OLD, {self.tag: 'base'}
        self.hold = dict(maintenance_mode=0, pause_scheduler=1)  # an existing operator hold
        self.active = ['dank-customer-sync.timer']
        self.fail, self.calls, self.difference = None, [], dict(NONE)

    def act(self, name):
        self.calls.append(name)
        if self.fail == name:
            raise lifecycle.Stopped(f'{name} failed')

    def check_source(self, revision):
        self.act('check_source')

    def installed_apps(self):
        return ['rootedops_commerce', 'rootedops_payroll']

    def image(self, reference):
        return dict(id=self.image_at[reference], source_revision=OLD)

    def discover(self, apps, hints, named=None):
        return named or self.running, self.difference

    def assets_served(self):
        return not getattr(self, 'assets_missing', False)

    def parity(self, revision, apps):
        return [] if revision == self.running and self.image_at[self.tag] != 'base' else ['differs']

    def wheel(self, revision, folder, supplied=None):
        self.act('wheel')

    def build(self, revision, tag, base_id, wheel, source=None):
        self.act('build')
        self.image_at[tag] = 'rollback' if source else 'release'
        return self.image_at[tag]

    url = 'https://erp.test:443'

    def public_url(self):
        return self.url, 'https://erp.test:443'

    def writers(self):
        return ['dank-customer-sync.timer'], list(self.active)

    def hold_state(self):
        return dict(self.hold)

    def set_hold(self, values):
        self.act('set_hold')
        self.hold = dict(values)

    def fence(self):
        self.active = []
        self.act('fence')

    def start(self, units):
        self.act('start')
        self.active = list(units)

    def drain(self):
        self.act('drain')

    def backup(self, folder, name):
        self.act('backup')
        return dict(sha256='x')

    def preserve(self, paths, folder):
        self.act('preserve')

    def promote(self, tag, release_id, base_id):
        self.act('promote')
        self.image_at[self.tag] = release_id

    def deploy(self, revision, apps):
        self.act('deploy')
        self.running = revision

    def accept(self, revision, apps):
        self.act('accept')

    def health(self, ask=True):
        self.act('health')

    def restore_code(self, rollback_id, revision, apps):
        self.act('restore_code')
        self.image_at[self.tag], self.running = rollback_id, revision


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.host = FakeHost()
        self.tool = lifecycle.Lifecycle(self.host, Path(folder.name))

    def reviewed(self, **options):
        self.tool.prepare(NEW)
        found = self.tool.plan(**options)
        self.assertEqual('ready', found['state'], found)
        lifecycle.write(self.tool.state / 'accepted-plan.json', found)
        return found['plan_sha256']

    def assert_held(self):
        self.assertEqual(dict(maintenance_mode=1, pause_scheduler=1), self.host.hold)
        self.assertEqual([], self.host.active)

    def test_success_restores_exactly_what_was_active_before(self):
        result = self.tool.apply(self.reviewed())
        self.assertEqual('complete', result['status'])
        self.assertEqual(dict(maintenance_mode=0, pause_scheduler=1), self.host.hold)
        self.assertEqual(['dank-customer-sync.timer'], self.host.active)
        order = [c for c in self.host.calls if c in ('backup', 'promote', 'deploy', 'accept', 'health', 'start')]
        self.assertEqual(['backup', 'promote', 'deploy', 'accept', 'health', 'start'], order)

    def test_each_failure_keeps_holds_and_the_same_plan_resumes(self):
        for operation, promoted in (('drain', False), ('backup', False), ('promote', False), ('deploy', True), ('accept', True),
                                    ('health', True)):
            with self.subTest(operation):
                self.setUp()
                confirm = self.reviewed()
                self.host.fail = operation
                with self.assertRaises(lifecycle.Stopped):
                    self.tool.apply(confirm)
                self.assert_held()
                self.assertEqual('failed', self.tool.latest()['status'])
                self.assertEqual(promoted, self.host.image_at[self.host.tag] == 'release')
                self.assertNotIn('start', self.host.calls)
                self.host.fail = None
                backups = self.host.calls.count('backup')
                self.assertEqual('complete', self.tool.apply(confirm)['status'])
                # A completed backup is not repeated, and the original holds survive the resume.
                self.assertEqual(backups + (operation in ('drain', 'backup')), self.host.calls.count('backup'))
                self.assertEqual(dict(maintenance_mode=0, pause_scheduler=1), self.host.hold)
                self.assertEqual(['dank-customer-sync.timer'], self.host.active)

    def test_interruption_is_recorded_and_blocks_a_different_plan(self):
        confirm = self.reviewed()

        def interrupt(*_):
            raise KeyboardInterrupt

        self.host.deploy = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.tool.apply(confirm)
        receipt = self.tool.latest()
        self.assertEqual(('failed', 'running'), (receipt['status'], receipt['steps']['deploy']))
        with self.assertRaisesRegex(lifecycle.Stopped, 'unfinished'):
            self.tool.apply('0' * 64)

    def test_failed_preflight_changes_nothing(self):
        confirm = self.reviewed()
        self.host.fail = 'check_source'
        with self.assertRaises(lifecycle.Stopped):
            self.tool.apply(confirm)
        self.assertIsNone(self.tool.latest())
        self.assertNotIn('set_hold', self.host.calls)

    def test_a_changed_image_invalidates_the_reviewed_plan(self):
        confirm = self.reviewed()
        self.host.image_at[self.host.tag] = 'other'
        with self.assertRaisesRegex(lifecycle.Stopped, 'persistent image changed'):
            self.tool.apply(confirm)

    def test_drift_needs_acceptance_and_is_part_of_the_plan(self):
        self.host.difference = dict(changed=['rootedops_commerce/x.py'], extra=['rootedops_commerce/y.py'], missing=[])
        self.tool.prepare(NEW)
        self.assertEqual('blocked', self.tool.plan()['state'])
        found = self.tool.plan(allow_drift=True)
        self.assertEqual(['rootedops_commerce/x.py', 'rootedops_commerce/y.py'], found['plan']['unexpected_files'])

    def test_repeating_a_completed_deployment_changes_nothing(self):
        confirm = self.reviewed()
        self.tool.apply(confirm)
        before = list(self.host.calls)
        self.assertTrue(self.tool.apply(confirm)['repeated'])
        self.assertEqual(before, self.host.calls)
        self.assertEqual('current', self.tool.plan()['state'])
        self.tool.host.assets_missing = True
        self.assertNotEqual('current', self.tool.plan()['state'], 'same code, no served assets')
        self.tool.host.assets_missing = False

    def test_a_wrong_public_url_is_planned_and_never_reported_current(self):
        self.host.url = 'https://erp.test:8000'
        self.tool.prepare(NEW)
        self.assertEqual({'current': 'https://erp.test:8000', 'after': 'https://erp.test:443'},
                         self.tool.plan()['plan']['public_url'])
        self.host.running, self.host.image_at[self.host.tag] = NEW, 'release'
        self.assertEqual('blocked', self.tool.plan()['state'])

    def test_rollback_before_promotion_replaces_no_files(self):
        confirm = self.reviewed()
        self.host.fail = 'backup'
        with self.assertRaises(lifecycle.Stopped):
            self.tool.apply(confirm)
        self.host.fail = None
        self.assertEqual('rolled-back', self.tool.rollback(confirm)['status'])
        self.assertNotIn('restore_code', self.host.calls)
        self.assertEqual(['dank-customer-sync.timer'], self.host.active)

    def test_rollback_after_failure_and_after_success(self):
        for failing in ('accept', None):
            with self.subTest(failing=failing):
                self.setUp()
                confirm = self.reviewed()
                self.host.fail = failing
                if failing:
                    with self.assertRaises(lifecycle.Stopped):
                        self.tool.apply(confirm)
                else:
                    self.tool.apply(confirm)
                with self.assertRaises(lifecycle.Stopped):
                    self.tool.rollback('0' * 64)
                self.host.fail = None
                result = self.tool.rollback(confirm)
                self.assertEqual('rolled-back', result['status'])
                self.assertEqual((OLD, 'rollback'), (self.host.running, self.host.image_at[self.host.tag]))
                self.assertEqual(dict(maintenance_mode=0, pause_scheduler=1), self.host.hold)
                self.assertEqual(['dank-customer-sync.timer'], self.host.active)
                self.assertTrue(self.tool.rollback(confirm)['repeated'])


class BackupAndContractTests(unittest.TestCase):
    def archive(self, folder, dump, names=('s-files.tar', 's-private-files.tar')):
        def add(outer, name, data):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            outer.addfile(info, io.BytesIO(data))

        inner = io.BytesIO()
        with tarfile.open(fileobj=inner, mode='w') as handle:
            add(handle, 'a.txt', b'a')
        path = Path(folder) / 'backup.tar'
        with tarfile.open(path, 'w') as outer:
            add(outer, './s-database.sql.gz', dump)
            for name in names:
                add(outer, './' + name, inner.getvalue())
        return path

    def test_backup_must_be_complete(self):
        good = gzip.compress(b'CREATE TABLE x;\n-- Dump completed on 2026-12-28\n')
        with tempfile.TemporaryDirectory() as folder:
            self.assertIn('sha256', lifecycle.verify_backup(self.archive(folder, good)))
            for dump, names in ((gzip.compress(b'CREATE TABLE x;\n'), ('s-files.tar', 's-private-files.tar')),
                                (good, ('s-files.tar',))):
                with self.assertRaises(lifecycle.Stopped):
                    lifecycle.verify_backup(self.archive(folder, dump, names))
            with self.assertRaises((OSError, EOFError)):
                lifecycle.verify_backup(self.archive(folder, good[:-8]))

    def test_writer_units_are_the_ones_the_fence_drains(self):
        fence = (ROOT / 'backup/commerce-timer-fence.sh').read_text()
        for unit in lifecycle.WRITER_UNITS:
            self.assertIn(unit, fence)

    def test_assets_check_result_decides_whether_the_image_is_served(self):
        host = lifecycle.Host('erp.test', root=ROOT)
        host.check_assets = lambda: None
        self.assertTrue(host.assets_served())
        host.check_assets = lambda: (_ for _ in ()).throw(lifecycle.Stopped('ASSETS_FAILED'))
        self.assertFalse(host.assets_served())

    def test_rollback_clears_the_hooks_cached_by_the_newer_code(self):
        calls = []
        host = lifecycle.Host('erp.test', root=ROOT)
        host.images.docker = lambda *a, **k: calls.append('tag')
        host.call = lambda argv, **k: calls.append('clear-cache' if 'clear-cache' in argv else 'up' if 'up' in argv else argv)
        host.parity = lambda *a: calls.append('parity') or []
        with patch.object(lifecycle.parity, 'sync', lambda *a: calls.append('sync')):
            host.restore_code('sha256:old', OLD, ['rootedops_payroll'])
        self.assertEqual(['tag', 'sync', 'up', 'clear-cache', 'parity'], calls)

    def test_pinned_wheel_checksum_is_enforced(self):
        with tempfile.TemporaryDirectory() as folder:
            wheel = Path(folder) / lifecycle.WHEEL
            wheel.write_bytes(b'not the wheel')
            host = lifecycle.Host('erp.test', root=ROOT)
            host.git = lambda *a: (ROOT / 'docker/erpnext-apps-overlay.Dockerfile').read_text()
            with self.assertRaisesRegex(lifecycle.Stopped, 'checksum'):
                host.wheel(NEW, Path(folder))


if __name__ == '__main__':
    unittest.main()
