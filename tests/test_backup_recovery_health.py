"""Nightly script behaviour when dependencies or applications fail. All commands are fakes."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_recovery_bundle as base  # noqa: E402

GID = 54321  # A consumer identity with no host members.

# Fault injection layered over the base fake Docker.
FAULTS = r'''#!/usr/bin/env python3
import json,os,pathlib,signal,subprocess,sys
root=pathlib.Path(os.environ['FIXTURE_ROOT']);args=sys.argv[1:]
if args[0]=='exec' and 'head -c 1' in ' '.join(args):
 sys.exit(1 if os.environ.get('FAIL_CONTAINER_READ') and (root/'restarted').exists() else 0)
if args[0]=='stop' and args[1]==os.environ.get('DROP_MOUNT_ON_STOP'):
 (root/'mountinfo').write_text('30 1 8:1 / / rw - ext4 /dev/sda rw\n')
if args[0]=='run' and os.environ.get('INTERRUPT') and ':/volume:ro' in ' '.join(args):
 os.kill(os.getppid(),signal.SIGTERM);sys.exit(0)
code=subprocess.run([str(root/'bin/docker-base'),*args]).returncode
if args[0]=='start' and not code:
 state=json.loads((root/'state.json').read_text())
 for c in state:
  if c['Name']=='/'+args[1]:
   (root/'restarted').touch()
   if args[1]==os.environ.get('UNHEALTHY_AFTER_START'):c['State']['Health']={'Status':'unhealthy'}
   if args[1]==os.environ.get('EXIT_AFTER_START'):c['State'].update(Running=False,ExitCode=1)
 (root/'state.json').write_text(json.dumps(state))
sys.exit(code)
'''
FAKE_SYSTEMCTL = r'''#!/usr/bin/env python3
import os,pathlib,sys
root=pathlib.Path(os.environ['FIXTURE_ROOT']);args=sys.argv[1:];op,unit=args[0],args[1]
present=unit in ('dank-customer-sync.timer','dank-woo-stock.timer','dank-customer-sync.service','dank-woo-stock.service')
stopped=root/('stopped-'+unit)
if op=='show':
 prop=args[2].split('=')[1]
 if prop=='LoadState':print('loaded' if present else 'not-found')
 elif prop=='ActiveState':print('inactive' if unit.endswith('.service') or stopped.exists() else 'active')
 else:print('success')
else:
 with (root/'remote-events').open('a') as f:f.write('timer-%s %s\n'%(op,unit))
 if op=='stop':stopped.touch()
 elif os.environ.get('TIMER_FAULT')=='start-fails':sys.exit(1)
 elif os.environ.get('TIMER_FAULT')!='stays-inactive':stopped.unlink(missing_ok=True)
'''
FAKE_SUDO = r'''#!/usr/bin/env python3
import os,sys
args=sys.argv[1:]
while args[0].startswith('-'):args=args[1:]
if args[0]=='setpriv':
 if args[1] not in ('--reuid=54321',):
  print('ls: cannot open directory: Permission denied',file=sys.stderr);sys.exit(2)
 args=args[args.index('--')+1:]
os.execvp(args[0],args)
'''


class HealthScriptTests(unittest.TestCase):
    def fixture(self, root):
        checkout, env = base.NightlyScriptTests.fixture(self, root)
        bin_dir = root / 'bin'
        (bin_dir / 'docker').rename(bin_dir / 'docker-base')
        fence = checkout / 'backup/commerce-timer-fence.sh'
        fence.write_text(fence.read_text().replace('/run/rootedops/commerce-backup-paused-units',
                                                   str(root / 'run/paused-units')))
        for name, text in [('docker', FAULTS), ('sudo', FAKE_SUDO), ('systemctl', FAKE_SYSTEMCTL),
                           ('stat', '#!/bin/sh\necho "%d 550"\n' % GID)]:
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o755)
        env.update(ROOTEDOPS_MOUNT_ATTEMPTS='1', ROOTEDOPS_MOUNT_RETRY_SECONDS='0',
                   ROOTEDOPS_MOUNT_STATE_DIR=str(root / 'mount-state'),
                   BACKUP_DIAGNOSTICS_DIR=str(root / 'diagnostics'))
        return checkout, env

    def board(self, root, checkout, env):
        """Bind the fixture WordPress to a synthetic dedicated mount."""
        point = root / 'board'
        (point / 'Meeting Minutes').mkdir(parents=True)
        (point / 'Meeting Minutes/synthetic.txt').write_text('synthetic')
        path = checkout / 'config/external-mounts/rootedpsyche-board.json'
        spec = json.loads(path.read_text())
        spec.update(mountpoint=str(point), consumer_uid=GID, consumer_gid=GID)
        path.write_text(json.dumps(spec))
        state = json.loads((root / 'state.json').read_text())
        wordpress = next(c for c in state if c['Config']['Labels']['com.docker.compose.service'] == 'rootedpsyche-wordpress')
        wordpress['Mounts'] += [
            {'Type': 'bind', 'Source': str(point / 'Meeting Minutes'), 'RW': False,
             'Destination': '/srv/rootedpsyche-board-meetings'},
            {'Type': 'bind', 'Source': str(point), 'RW': False,
             'Destination': '/srv/rootedpsyche-board-supplements'}]
        (root / 'state.json').write_text(json.dumps(state))
        (root / 'mountinfo').write_text(
            '30 1 8:1 / / rw - ext4 /dev/sda rw\n'
            '40 30 0:50 / %s ro - fuse.rclone %s ro,user_id=%d,default_permissions,allow_other\n'
            % (point, spec['remote'], os.getuid()))
        env['ROOTEDOPS_MOUNTINFO_PATH'] = str(root / 'mountinfo')
        return wordpress['Name'].lstrip('/')

    def change(self, root, name, **state):
        records = json.loads((root / 'state.json').read_text())
        record = next(c for c in records if c['Name'] == '/' + name)
        record['State'].update(state)
        record['HostConfig'] = {'RestartPolicy': {'Name': 'unless-stopped'}}
        (root / 'state.json').write_text(json.dumps(records))

    def backup(self, checkout, env):
        return subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env,
                              capture_output=True, text=True, timeout=600)

    def events(self, root):
        return [json.loads(x) for x in (root / 'events').read_text().splitlines()]

    def status(self, root):
        return json.loads(next((root / 'diagnostics').glob('*/status.json')).read_text())

    def assert_restored(self, root):
        for record in json.loads((root / 'state.json').read_text()):
            self.assertEqual(record['State']['Running'], record['Name'] != '/librechat-kids', record['Name'])

    def assert_unpublished(self, root):
        self.assertFalse((root / 'remote/latest').is_symlink())
        self.assertFalse(list((root / 'diagnostics').glob('last-success')))
        remote = (root / 'remote-events').read_text()
        self.assertNotIn('purge', remote)
        self.assertNotIn('--dirs-only', remote)

    def scenario(self, board=False, **extra):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        checkout, env = self.fixture(root)
        if board:
            self.board(root, checkout, env)
        env.update(extra)
        return root, checkout, env

    def test_healthy_board_backup_publishes_latest_and_success_marker(self):
        for mode in ('global', 'grouped'):
            with self.subTest(mode=mode):
                root, checkout, env = self.scenario(board=True, BACKUP_QUIESCE_MODE=mode)
                result = self.backup(checkout, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue((root / 'remote/latest').is_symlink())
                self.assertTrue((root / 'diagnostics/last-success').is_file())
                self.assertTrue(self.status(root)['success'])
                self.assert_restored(root)

    def test_missing_mount_blocks_before_any_stop_and_alerts(self):
        root, checkout, env = self.scenario(board=True)
        (root / 'mountinfo').write_text('30 1 8:1 / / rw - ext4 /dev/sda rw\n')
        hook = root / 'alert'
        hook.write_text('#!/bin/sh\necho "$1" > "%s/alerted"\n' % root)
        hook.chmod(0o755)
        env['BACKUP_ALERT_COMMAND'] = str(hook)
        result = self.backup(checkout, env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ALERT: external mount check failed', result.stderr)
        self.assertFalse(any(c[0] == 'stop' or c[:2] == ['image', 'save'] for c in self.events(root)))
        self.assertFalse((root / 'remote').exists())
        self.assertTrue((root / 'alerted').is_file())
        self.assertFalse(self.status(root)['success'])

    def test_mount_lost_during_backup_restarts_services_and_publishes_nothing(self):
        for mode in ('global', 'grouped'):
            with self.subTest(mode=mode):
                root, checkout, env = self.scenario(board=True, BACKUP_QUIESCE_MODE=mode,
                                                    DROP_MOUNT_ON_STOP='n8n')
                result = self.backup(checkout, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('external mount check failed', result.stderr)
                self.assertFalse((root / 'remote').exists())
                self.assert_restored(root)

    def test_unexpected_outage_refuses_unless_declared_and_stays_stopped(self):
        root, checkout, env = self.scenario()
        self.change(root, 'n8n', Running=False, ExitCode=128, Error='input/output error')
        result = self.backup(checkout, env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('n8n is already failing', result.stderr)
        self.assertFalse(any(c[0] in ('stop', 'start') for c in self.events(root)))
        env['BACKUP_EXPECTED_DOWN_SERVICES'] = 'n8n'
        result = self.backup(checkout, env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(['start', 'n8n'], self.events(root))

    def test_preflight_only_interrupts_nothing(self):
        root, checkout, env = self.scenario(board=True, BACKUP_PREFLIGHT_ONLY='true')
        result = self.backup(checkout, env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any(c[0] in ('stop', 'start') or c[:2] == ['image', 'save'] for c in self.events(root)))
        self.assertNotIn('copy', (root / 'remote-events').read_text())
        self.assertEqual(self.status(root)['outcome'], 'not-a-backup')
        self.assertFalse(self.status(root)['success'])

    def fenced(self, **extra):
        root, checkout, env = self.scenario(**extra)
        with (checkout / '.env').open('a') as stream:
            stream.write('SKIP_BACKUP_PRUNE=false\nBACKUP_FENCE_COMMERCE_TIMERS=true\n')
        env.pop('SKIP_BACKUP_PRUNE', None)
        return root, checkout, env

    def test_timers_are_restored_after_remote_verification_and_before_publish_and_prune(self):
        root, checkout, env = self.fenced()
        result = self.backup(checkout, env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = (root / 'remote-events').read_text().splitlines()
        first = lambda prefix: next(i for i, line in enumerate(log) if line.startswith(prefix))
        copies = [i for i, line in enumerate(log) if line.startswith('copy ')]
        self.assertLess(first('timer-stop'), copies[0])
        self.assertLess(first('check '), first('timer-start'))
        self.assertLess(first('timer-start'), copies[1])
        self.assertLess(first('timer-start'), next(i for i, x in enumerate(log) if '--dirs-only' in x))

    def test_timer_restoration_failure_never_publishes_or_prunes(self):
        for fault in ('start-fails', 'stays-inactive'):
            with self.subTest(fault=fault):
                root, checkout, env = self.fenced(TIMER_FAULT=fault)
                result = self.backup(checkout, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Commerce unit was not restored', result.stderr)
                self.assert_unpublished(root)
                self.assertFalse(self.status(root)['success'])

    def test_preflight_only_cannot_be_set_or_cancelled_by_env_file(self):
        for requested, in_file in (('true', 'false'), (None, 'true'), ('false', 'true')):
            with self.subTest(requested=requested, in_file=in_file):
                root, checkout, env = self.scenario(**({'BACKUP_PREFLIGHT_ONLY': requested} if requested else {}))
                with (checkout / '.env').open('a') as stream:
                    stream.write('BACKUP_PREFLIGHT_ONLY=%s\n' % in_file)
                result = self.backup(checkout, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                stopped = any(c[0] == 'stop' for c in self.events(root))
                self.assertEqual(stopped, requested != 'true')
                self.assertEqual(self.status(root)['success'], requested != 'true')

    def test_started_but_unready_service_blocks_success_and_retention(self):
        for fault in ('UNHEALTHY_AFTER_START', 'EXIT_AFTER_START'):
            with self.subTest(fault=fault):
                root, checkout, env = self.scenario(**{fault: 'n8n'})
                with (checkout / '.env').open('a') as stream:
                    stream.write('SKIP_BACKUP_PRUNE=false\n')
                env.pop('SKIP_BACKUP_PRUNE', None)
                result = self.backup(checkout, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('n8n did not recover', result.stderr)
                self.assertIn('uploaded and verified, but service recovery failed', result.stderr)
                self.assert_unpublished(root)
                self.assertIn('n8n', self.status(root)['residual_outages'])

    def test_unready_group_stops_no_further_group(self):
        root, checkout, env = self.scenario(BACKUP_QUIESCE_MODE='grouped', UNHEALTHY_AFTER_START='n8n')
        result = self.backup(checkout, env)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(['stop', 'documenso'], self.events(root))
        self.assertFalse((root / 'remote').exists())

    def test_consumer_that_cannot_read_after_restart_fails_the_backup(self):
        root, checkout, env = self.scenario(board=True, FAIL_CONTAINER_READ='1')
        result = self.backup(checkout, env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('did not recover (container-access-failed)', result.stderr)
        self.assert_unpublished(root)

    def test_endpoint_502_after_restart_blocks_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(502 if (root / 'restarted').exists() else 200)
                    self.end_headers()

                def log_message(self, *args):
                    pass

            server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            checkout, env = self.fixture(root)
            env['BACKUP_HTTP_PROBES'] = 'http://127.0.0.1:%d/' % server.server_port
            result = self.backup(checkout, env)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('did not recover (http-502)', result.stderr)
            self.assert_unpublished(root)

    def test_interruption_restarts_stopped_services(self):
        root, checkout, env = self.scenario(INTERRUPT='1')
        result = self.backup(checkout, env)
        self.assertEqual(result.returncode, 143, result.stdout + result.stderr)
        self.assertFalse((root / 'remote').exists())
        self.assert_restored(root)

    def test_minecraft_restart_failure_is_retried_and_reported(self):
        root, checkout, env = self.scenario(FAIL_START='minecraft-bedwars')
        world = root / 'world'
        world.mkdir()
        (world / 'level.dat').write_text('synthetic')
        env['MINECRAFT_BEDROCK_DATA_PATH'] = str(world)
        state = json.loads((root / 'state.json').read_text())
        state.append({'Name': '/minecraft-bedwars', 'Image': 'sha256:' + '0' * 64, 'State': {'Running': True},
                      'Config': {'Labels': {}}, 'Mounts': []})
        (root / 'state.json').write_text(json.dumps(state))
        result = self.backup(checkout, env)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.events(root).count(['start', 'minecraft-bedwars']), 2)
        self.assertFalse((root / 'remote').exists())


if __name__ == '__main__':
    unittest.main()
