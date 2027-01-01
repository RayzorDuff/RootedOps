"""External mount validation, consumer recovery and configuration migration. Synthetic data only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import backup_health  # noqa: E402
import external_mounts as mounts  # noqa: E402

REMOTE = 'gdrive2:BookWorksSupplements/RootedPsycheBoard'
POINT = '/mnt/rootedpsyche-board'


def spec(**changes):
    value = mounts.declaration('rootedpsyche-board')
    value.pop('operator', None)
    value.update(changes)
    return value


def line(point=POINT, fstype='fuse.rclone', source=REMOTE, options='ro,nosuid,nodev',
         extra='ro,user_id=0,group_id=0,default_permissions,allow_other', number=40):
    return '%d 30 0:50 / %s %s shared:1 - %s %s %s\n' % (number, point, options, fstype, source, extra)


ROOT_LINE = '30 1 8:1 / / rw - ext4 /dev/sda rw\n'


class IdentityTests(unittest.TestCase):
    def assert_code(self, code, table):
        with self.assertRaises(mounts.MountError) as caught:
            mounts.check_identity(spec(), mounts.mount_table(ROOT_LINE + table))
        self.assertEqual(caught.exception.code, code)

    def test_expected_read_only_rclone_mount_passes(self):
        entry = mounts.check_identity(spec(), mounts.mount_table(ROOT_LINE + line()))
        self.assertEqual(entry['source'], REMOTE)

    def test_missing_wrong_or_unsafe_mounts_fail(self):
        self.assert_code('not-mounted', '')
        self.assert_code('wrong-filesystem', line(fstype='ext4', source='/dev/sdb'))
        self.assert_code('wrong-remote', line(source='gdrive2:'))
        self.assert_code('writable', line(options='rw,nosuid'))
        self.assert_code('unsafe-options', line(extra='ro,user_id=0,allow_other'))
        self.assert_code('shadowed', line() + line(point=POINT + '/Meeting\\040Minutes', fstype='tmpfs',
                                                   source='none', number=41))

    def test_later_stacked_mount_is_the_effective_one(self):
        self.assert_code('wrong-remote', line() + line(source='gdrive2:Other', number=41))

    def test_fallback_directory_and_unprotected_local_volume_under_mnt(self):
        entries = mounts.mount_table(ROOT_LINE)
        with self.assertRaises(mounts.MountError) as caught:
            mounts.check_other('/mnt/GoogleDrive/board', True, entries)
        self.assertEqual(caught.exception.code, 'not-mounted')
        entries = mounts.mount_table(ROOT_LINE + line(point='/mnt/volume', fstype='ext4', source='/dev/sdb'))
        with self.assertRaises(mounts.MountError) as caught:
            mounts.check_other('/mnt/volume/board', True, entries)
        self.assertEqual(caught.exception.code, 'wrong-filesystem')

    def test_only_dedicated_and_mnt_sources_are_external(self):
        declared, other = mounts.plan([
            {'source': POINT, 'destination': '/srv/rootedpsyche-board-supplements'},
            {'source': '/srv/local', 'destination': '/data'},
            {'source': '/mnt/GoogleDrive-x/Board', 'destination': '/srv/rootedpsyche-board-meetings'}])
        self.assertEqual([d['name'] for d in declared], ['rootedpsyche-board'])
        self.assertEqual(other, [('/mnt/GoogleDrive-x/Board', True)])

    def test_errors_are_classified_and_hung_probes_return(self):
        self.assertEqual(mounts.classify(1, 'ls: x: Input/output error'), 'io-error')
        self.assertEqual(mounts.classify(1, 'x: Permission denied'), 'permission-denied')
        self.assertEqual(mounts.classify(1, 'Transport endpoint is not connected'), 'disconnected')
        started = time.time()
        self.assertEqual(mounts.classify(*mounts.bounded(['sleep', '20'], 0.2)[::2]), 'hung')
        self.assertLess(time.time() - started, 10)


class RemountTests(unittest.TestCase):
    def test_restart_that_reuses_the_mount_id_is_still_detected(self):
        binds = [{'source': POINT, 'destination': '/srv/rootedpsyche-board-supplements'}]
        with mock.patch.object(mounts, 'validate', return_value={'id': '40'}), \
                mock.patch.object(mounts, 'unit_invocation', side_effect=['first', 'first', 'second']):
            identity = mounts.check_binds(binds)
            mounts.confirm_binds(binds, identity)
            with self.assertRaises(mounts.MountError) as caught:
                mounts.confirm_binds(binds, identity)
        self.assertEqual(caught.exception.code, 'remounted')


class ReconcileTests(unittest.TestCase):
    def run_reconcile(self, state, policy='unless-stopped', access=None):
        record = {'State': state, 'HostConfig': {'RestartPolicy': {'Name': policy}}}
        access = access or [None]
        with mock.patch.object(mounts, 'validate'), mock.patch.object(mounts, 'check_access'), \
                mock.patch.object(mounts, 'consumer_container', return_value='wp'), \
                mock.patch.object(mounts, 'inspect', return_value=[record]), \
                mock.patch.object(mounts, 'check_container', side_effect=access), \
                mock.patch.object(mounts, 'docker_action') as action:
            mounts.reconcile(spec())
        return [c.args[0] for c in action.call_args_list]

    def test_failed_boot_start_is_started(self):
        self.assertEqual(self.run_reconcile({'Running': False,
                         'Error': 'bind source path does not exist: ' + POINT + '/Meeting Minutes'}), ['start'])

    def test_deliberate_stop_and_unrelated_failures_are_left_alone(self):
        self.assertEqual(self.run_reconcile({'Running': False, 'Error': ''}), [])
        self.assertEqual(self.run_reconcile({'Running': False, 'Error': 'port already allocated'}), [])
        self.assertEqual(self.run_reconcile({'Running': False, 'Error': POINT}, policy='no'), [])

    def test_stale_bind_is_restarted_and_healthy_consumer_is_not(self):
        stale = mounts.MountError('container-disconnected', 'x')
        self.assertEqual(self.run_reconcile({'Running': True}, access=[stale, None]), ['restart'])
        self.assertEqual(self.run_reconcile({'Running': True}), [])

    def test_legacy_binding_needs_recreation_not_restart(self):
        with self.assertRaises(mounts.MountError):
            self.run_reconcile({'Running': True}, access=[mounts.MountError('legacy-binding', 'x')])

    def test_privacy_failure_never_starts_the_consumer(self):
        with mock.patch.object(mounts, 'validate'), \
                mock.patch.object(mounts, 'check_access',
                                  side_effect=mounts.MountError('unrelated-account-access', 'x')), \
                mock.patch.object(mounts, 'docker_action') as action:
            with self.assertRaises(mounts.MountError):
                mounts.reconcile(spec())
        action.assert_not_called()


class ConfigurationTests(unittest.TestCase):
    def test_env_migration_is_idempotent_private_and_touches_only_board_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / '.env'
            original = ('KEEP="a b"\nROOTEDPSYCHE_BOARD_MEETINGS_HOST_PATH="/mnt/old/Meeting Minutes"\n'
                        'ROOTEDPSYCHE_BOARD_SUPPLEMENTS_HOST_PATH=/mnt/old\n')
            env.write_text(original)
            self.assertIn('updated', mounts.migrate_env(spec(), env))
            values = mounts.env_values(env)
            self.assertEqual(values['ROOTEDPSYCHE_BOARD_MEETINGS_HOST_PATH'], POINT + '/Meeting Minutes')
            self.assertEqual(values['ROOTEDPSYCHE_BOARD_SUPPLEMENTS_HOST_PATH'], POINT)
            self.assertIn('KEEP="a b"\n', env.read_text())
            self.assertEqual(env.stat().st_mode & 0o777, 0o600)
            saved = next(Path(directory).glob('.env.before-*'))
            self.assertEqual(saved.read_text(), original)
            self.assertEqual(mounts.migrate_env(spec(), env), 'unchanged')

    def test_example_environment_and_compose_match_the_declaration(self):
        declared = spec()
        values = mounts.env_values(ROOT / '.env.example')
        for key, sub in declared['host_paths'].items():
            self.assertEqual(values[key], os.path.join(POINT, sub) if sub else POINT)
        compose = (ROOT / declared['compose_file']).read_text()
        for target, key in declared['targets'].items():
            self.assertIn('source: ${' + key, compose)
            self.assertIn('target: ' + target, compose)

    def test_units_render_with_resolved_identities_and_reject_injection(self):
        values = {'OPERATOR': 'op', 'OPERATOR_GROUP': 'op', 'OPERATOR_UID': 1234, 'CONSUMER_GID': 4321,
                  'REMOTE': REMOTE, 'MOUNTPOINT': POINT, 'RCLONE_CONFIG': '/home/op/rclone.conf',
                  'CACHE_DIR': '/home/op/cache', 'CONSUMER_UNIT': 'c.service', 'MOUNT_UNIT': 'm.service',
                  'LIB_DIR': '/usr/local/lib/x', 'NAME': 'rootedpsyche-board', 'LOCK_DIR': '/var/tmp/x'}
        unit = mounts.render(ROOT / 'config/external-mounts/rclone-rootedpsyche-board.service', values)
        for expected in ('--read-only', '--allow-other', '--default-permissions', '--uid=1234', '--gid=4321',
                         '--dir-perms=0550', '--file-perms=0440', 'User=op'):
            self.assertIn(expected, unit)
        self.assertNotIn('--allow-non-empty', unit)
        mounts.render(ROOT / 'config/external-mounts/rootedops-board-consumer.service', values)
        with self.assertRaises(mounts.MountError):
            mounts.render(ROOT / 'config/external-mounts/rclone-rootedpsyche-board.service',
                          dict(values, REMOTE='x"\nExecStart=/bin/sh'))


class AdministrationTests(unittest.TestCase):
    """install, deploy and rollback against temporary directories; no host command runs."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ('units', 'lib/external-mounts', 'saved', 'home/.config/rclone'):
            (self.root / name).mkdir(parents=True)
        config = self.root / 'home/.config/rclone/rclone.conf'
        config.write_text('[gdrive2]\n')
        config.chmod(0o600)
        self.commands = []
        account = mock.Mock(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(self.root / 'home'))
        real_read = Path.read_text

        def read_text(path, *args, **kwargs):
            return 'user_allow_other\n' if str(path) == '/etc/fuse.conf' else real_read(path, *args, **kwargs)

        for patch in (
                mock.patch.object(mounts, 'UNIT_DIR', self.root / 'units'),
                mock.patch.object(mounts, 'LIB_DIR', self.root / 'lib/external-mounts'),
                mock.patch.object(mounts, 'BACKUP_DIR', self.root / 'saved'),
                mock.patch.object(mounts, 'require_root'),
                mock.patch.object(mounts, 'resolve_identities', return_value=(account, 33, 33)),
                mock.patch.object(mounts, 'check_group'),
                mock.patch.object(mounts, 'check_mountpoint'),
                mock.patch.object(mounts, 'validate'),
                mock.patch.object(mounts, 'bounded', return_value=(0, 'gdrive2:\n', '')),
                mock.patch.object(mounts, 'run', side_effect=lambda c, **k: self.commands.append(c)),
                mock.patch.object(mounts.subprocess, 'run', return_value=mock.Mock(returncode=0)),
                mock.patch.object(mounts.grp, 'getgrgid', return_value=mock.Mock(gr_name='operator')),
                mock.patch.object(Path, 'read_text', read_text)):
            patch.start()
            self.addCleanup(patch.stop)
        self.unit = self.root / 'units/rclone-rootedpsyche-board.service'

    def install(self, *extra):
        self.commands.clear()
        with mock.patch('builtins.print') as output:
            code = mounts.main(['install', '--operator', 'operator', '--env-file', str(self.root / 'none'), *extra])
        self.assertEqual(code, 0, output.call_args_list)
        return ' '.join(str(c.args[0]) for c in output.call_args_list)

    def restarted(self):
        return ['systemctl', 'restart', 'rclone-rootedpsyche-board.service'] in self.commands

    def test_adoption_defers_the_restart_until_it_is_requested(self):
        self.unit.write_text('manual unit\n')
        self.assertIn('RESTART_PENDING', self.install())
        self.assertFalse(self.restarted())
        self.install('--restart')
        self.assertTrue(self.restarted())
        self.assertNotIn('RESTART_PENDING', self.install('--restart'))
        self.assertFalse(self.restarted())
        self.assertEqual(len(list((self.root / 'saved').iterdir())), 1)

    def test_rollback_restores_the_adopted_unit_and_removes_new_ones(self):
        self.unit.write_text('manual unit\n')
        self.install()
        with mock.patch('builtins.print'):
            self.assertEqual(mounts.main(['rollback']), 0)
        self.assertEqual(self.unit.read_text(), 'manual unit\n')
        self.assertFalse((self.root / 'units/rootedops-board-consumer.service').exists())
        self.assertFalse(list((self.root / 'lib/external-mounts').glob('*.restart-pending')))

    def test_deploy_recreates_only_wordpress_and_never_removes_orphans(self):
        env = self.root / '.env'
        env.write_text('ROOTEDPSYCHE_BOARD_MEETINGS_HOST_PATH="%s/Meeting Minutes"\n'
                       'ROOTEDPSYCHE_BOARD_SUPPLEMENTS_HOST_PATH="%s"\n' % (POINT, POINT))
        record = {'Image': 'sha256:same', 'Config': {'Labels': {'com.docker.compose.project': 'docker'}}}
        answers = [(0, '{"services":{"rootedpsyche-wordpress":{"image":"wp"}}}', ''), (0, 'sha256:same\n', '')]
        with mock.patch.object(mounts, 'consumer_container', return_value='wp'), \
                mock.patch.object(mounts, 'inspect', return_value=[record]), \
                mock.patch.object(mounts, 'check_container'), \
                mock.patch.object(mounts, 'bounded', side_effect=answers):
            mounts.deploy(spec(), env)
        command = self.commands[-1]
        self.assertEqual(command[command.index('up'):],
                         ['up', '-d', '--no-deps', '--pull', 'never', 'rootedpsyche-wordpress'])
        self.assertNotIn('--remove-orphans', command)
        with mock.patch.object(mounts, 'consumer_container', return_value='wp'), \
                mock.patch.object(mounts, 'inspect', return_value=[record]), \
                mock.patch.object(mounts, 'bounded', side_effect=[answers[0], (0, 'sha256:other\n', '')]):
            with self.assertRaises(mounts.MountError) as caught:
                mounts.deploy(spec(), env)
        self.assertEqual(caught.exception.code, 'image-change')


class FinalStatusTests(unittest.TestCase):
    def outcome(self, state, verified=True, running=True, status=0):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'meta').mkdir()
            (root / backup_health.recovery_bundle.MANIFEST).write_text(json.dumps(
                {'services': [{'container': 'app', 'service': 'app', 'running': running}]}))
            raw = {'app': {'State': state, 'HostConfig': {'RestartPolicy': {'Name': 'unless-stopped'}}}}
            with mock.patch.dict(os.environ, {'BACKUP_DIAGNOSTICS_RUN': str(root / 'diagnostics')}), \
                    mock.patch.object(backup_health, 'inspect',
                                      return_value=raw if state is not None else {}), \
                    mock.patch.object(backup_health, 'alert'):
                if verified:
                    backup_health.verified_marker().touch()
                codes = backup_health.gate(root), backup_health.report(root, status)
                written = json.loads((root / 'diagnostics/status.json').read_text())
        return codes, written

    def test_success_needs_verified_recovery_and_no_residual_outage(self):
        codes, written = self.outcome({'Running': True})
        self.assertEqual((codes, written['success']), ((0, 0), True))
        for state, verified in (({'Running': False, 'ExitCode': 0}, True),
                                ({'Running': True, 'Health': {'Status': 'unhealthy'}}, True),
                                ({'Running': True, 'Health': {'Status': 'starting'}}, True),
                                ({'Running': True}, False),
                                (None, True)):
            with self.subTest(state=state, verified=verified):
                codes, written = self.outcome(state, verified)
                self.assertEqual(codes, (1, 1))
                self.assertFalse(written['success'])
                self.assertTrue(written['residual_outages'] or written['incomplete'])

    def test_a_missing_inventory_is_never_success(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(os.environ, {'BACKUP_DIAGNOSTICS_RUN': directory}):
                self.assertEqual(backup_health.report(Path(directory), 0), 1)
                self.assertFalse(json.loads((Path(directory) / 'status.json').read_text())['success'])


class OutageTests(unittest.TestCase):
    def reason(self, policy='unless-stopped', **state):
        return backup_health.outage(backup_health.summary(
            {'State': state, 'HostConfig': {'RestartPolicy': {'Name': policy}}}))

    def test_deliberate_stops_differ_from_outages(self):
        self.assertIsNone(self.reason(Running=False, ExitCode=0))
        self.assertIsNone(self.reason(Running=False, ExitCode=137))
        self.assertIsNone(self.reason(policy='no', Running=False, ExitCode=1))
        self.assertEqual(self.reason(Running=False, ExitCode=128, Error='input/output error'),
                         'start-failed-io-error')
        self.assertEqual(self.reason(Running=False, ExitCode=1), 'exit-1')
        self.assertEqual(self.reason(Running=True, Restarting=True), 'restart-loop')
        self.assertEqual(self.reason(Running=True, Health={'Status': 'unhealthy'}), 'unhealthy')

    def test_probe_urls_are_validated_and_redacted(self):
        self.assertEqual(backup_health.parse_probes('https://a.test/x|200,401')[0][1], {200, 401})
        with self.assertRaises(ValueError):
            backup_health.parse_probes('file:///etc/passwd')
        self.assertEqual(backup_health.redacted('https://u:p@a.test/x?token=s'), 'https://a.test/x')


if __name__ == '__main__':
    unittest.main()
