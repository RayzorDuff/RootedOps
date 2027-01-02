"""The n8n endpoint runs the same notification worker as the timer, once, and never beside it (#405, #406)."""
import configparser
import contextlib
import fcntl
import hashlib
import io
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'integrations/commerce')]
import commerce_order_worker_env  # noqa: E402
import commerce_worker_endpoint as ep  # noqa: E402
import render_worker_n8n_workflows as renderer  # noqa: E402
import shipment_notifications as notifications  # noqa: E402

TOKEN = 't' * 48
UNITS = ROOT / 'config/systemd'
CUTOFF = '2026-10-01T00:00:00+00:00'


def unit(name):
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string((UNITS / name).read_text())
    return parser


def rows(*dispatched, **extra):
    return dict({'ok': True, 'enabled': True, 'dispatched': list(dispatched)}, **extra)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.credentials, self.state = Path(directory.name) / 'credentials', Path(directory.name) / 'state'
        self.credentials.mkdir()
        self.state.mkdir()
        self.calls = []
        self.install()

    def install(self, policy='{"enabled": true}', token=TOKEN):
        (self.credentials / 'settings.env').write_text(
            f'COMMERCE_LIVE_MP_DSN="host=db user=notices"\nWOO_AUTHORIZATION=Basic abc=\nCOMMERCE_NOTIFICATIONS_TOKEN={token}\n')
        path = self.credentials / 'commerce-notifications.json'
        path.write_text(policy)
        path.chmod(0o600)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        (self.credentials / 'authorized').write_text(f'notifications:{digest}\n')

    def endpoint(self, output=None, code=0, error=None):
        def run(command, **options):
            self.calls.append((command, options))
            if error:
                raise error
            text = output if isinstance(output, str) else json.dumps(output or rows())
            return subprocess.CompletedProcess(command, code, stdout=text)
        return ep.Endpoint('notifications', self.credentials, self.state, run=run)

    def call(self, endpoint, method='POST', path='/v1/run', token=TOKEN, body=b'{}'):
        with contextlib.redirect_stderr(io.StringIO()):
            return endpoint.handle(method, path, {'Authorization': 'Bearer ' + token, 'X-Correlation-Id': 'n8n-7'}, body)

    def test_it_runs_the_command_of_the_timer_with_the_same_state(self):
        code, body = self.call(self.endpoint())
        self.assertEqual((200, 'idle', 'n8n-7'), (code, body['status'], body['correlation_id']))
        [(command, options)] = self.calls
        start = unit('rootedops-commerce-notifications.service')['Service']['ExecStart'].split()
        for option, name in (('--config', 'commerce-notifications.json'), ('--ledger', 'ledger.sqlite3'),
                             ('--authorization', 'authorized')):
            self.assertEqual(Path(start[start.index(option) + 1]).name, name)
            self.assertEqual(Path(command[command.index(option) + 1]).name, name)
        self.assertEqual(start[start.index('sync') - 1].rsplit('/', 1)[1], Path(command[2]).name)
        self.assertEqual('host=db user=notices', options['env']['COMMERCE_LIVE_MP_DSN'])
        self.assertNotIn('COMMERCE_NOTIFICATIONS_TOKEN', options['env'])

    def test_nothing_runs_without_token_authorization_or_plain_request(self):
        self.assertEqual(401, self.call(self.endpoint(), token='x' * 48)[0])
        self.assertEqual(400, self.call(self.endpoint(), body=b'{"order_id": 1}')[0])
        self.assertEqual(405, self.call(self.endpoint(), method='GET')[0])
        self.assertEqual(404, self.call(self.endpoint(), path='/v1/replay')[0])
        (self.credentials / 'commerce-notifications.json').write_text('{"enabled": true, "changed": 1}')
        code, body = self.call(self.endpoint())
        self.assertEqual((503, 'disabled'), (code, body['status']))
        self.assertIn('policy changed', body['detail'])
        (self.credentials / 'authorized').unlink()
        self.assertEqual(503, self.call(self.endpoint())[0])
        code, body = self.call(self.endpoint(), method='GET', path='/v1/health', body=b'')
        self.assertEqual((200, False), (code, body['authorized']))
        self.install(token='short')
        self.assertEqual(401, self.call(self.endpoint(), token='short')[0])
        self.assertEqual([], self.calls)

    def test_results_show_what_needs_a_person_and_nothing_private(self):
        code, body = self.call(self.endpoint(rows(
            {'order_id': '1', 'milestone': 'preparing', 'status': 'sent', 'email_sent': True},
            {'order_id': '2', 'status': 'duplicate'}, {'order_id': '3', 'completion': 'waiting', 'reason': 'x'},
            {'order_id': '4', 'status': 'ambiguous_review_required', 'customer_email': 'person@example.test'},
            {'order_id': '5', 'review': 'NotificationBlocked'}, {'order_id': '6', 'status': 'state_added_later'})))
        self.assertEqual((200, 'attention', 1, 3), (code, body['status'], body['emails_sent'], body['attention_total']))
        self.assertEqual(['4', '5', '6'], [row['order_id'] for row in body['attention']])
        self.assertNotIn('example.test', json.dumps(body))
        self.assertEqual('idle', self.call(self.endpoint(rows({'order_id': '2', 'status': 'duplicate'})))[1]['status'])
        self.assertEqual('ok', self.call(self.endpoint(rows({'order_id': '2', 'status': 'recorded'})))[1]['status'])

    def test_failures_busy_and_off_are_distinct(self):
        self.assertEqual(409, self.call(self.endpoint(rows(busy=True)))[0])
        self.assertEqual('off', self.call(self.endpoint({'ok': True, 'enabled': False, 'dispatched': []}))[1]['status'])
        for broken in (dict(code=1), dict(output='not json'), dict(output='[]'), dict(output=''), dict(output={'ok': False}),
                       dict(error=subprocess.TimeoutExpired('x', 120))):
            code, body = self.call(self.endpoint(**broken))
            self.assertEqual((502, 'error'), (code, body['status']), broken)

    def test_one_request_over_a_socket_runs_the_real_worker(self):
        self.install(policy=json.dumps({'enabled': False, 'cutoff_iso': CUTOFF, 'site_key': 'danks.store'}))
        endpoint = ep.Endpoint('notifications', self.credentials, self.state)
        ours, theirs = socket.socketpair()
        with ours, theirs, contextlib.redirect_stderr(io.StringIO()):
            thread = threading.Thread(target=ep.serve_connection, args=(theirs, endpoint))
            thread.start()
            ours.sendall(f'POST /v1/run HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\nContent-Length: 2\r\n\r\n{{}}'.encode())
            answer = b''.join(iter(lambda: ours.recv(65536), b''))
            thread.join(30)
        self.assertIn(b' 200 ', answer.splitlines()[0])
        self.assertEqual('off', json.loads(answer.split(b'\r\n\r\n', 1)[1])['status'])


class CustomerSyncTests(unittest.TestCase):
    """The same worker as dank-customer-sync.service, called until the inbox is empty."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.credentials, self.state = Path(directory.name) / 'credentials', Path(directory.name) / 'state'
        self.credentials.mkdir()
        self.state.mkdir()
        (self.credentials / 'inbox.env').write_text('COMMERCE_INBOX_DSN="host=127.0.0.1 dbname=commerce_test"\n'
                                                    'COMMERCE_STAGING_ONLY=1\nWOO_CUSTOMER_WEBHOOK_SECRET=receiver-only\n')
        (self.credentials / 'erp-worker.env').write_text(f'ERP_AUTHORIZATION=token a:b\nCOMMERCE_CUSTOMER_SYNC_TOKEN={TOKEN}\n')
        self.sites({'shop.example.test': {}})
        self.calls = []

    def sites(self, sites):
        policy = self.credentials / 'inbox.json'
        policy.write_text(json.dumps({'customer_sites': sites}))
        digest = hashlib.sha256(policy.read_bytes()).hexdigest()
        (self.credentials / 'authorized').write_text(f'customer-sync:{digest}\n')

    def post(self, waiting=0, states=(), fail=False):
        remaining = [waiting]

        def run(command, **options):
            self.calls.append((command, options))
            if fail:
                return subprocess.CompletedProcess(command, 1, stdout='')
            if 'status' in command:
                return subprocess.CompletedProcess(command, 0, stdout=json.dumps(list(states)))
            remaining[0] -= 1
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({'worked': remaining[0] >= 0}))
        endpoint = ep.Endpoint('customer-sync', self.credentials, self.state, run=run)
        with contextlib.redirect_stderr(io.StringIO()):
            return endpoint.handle('POST', '/v1/run', {'Authorization': 'Bearer ' + TOKEN}, b'{}')

    def test_it_empties_the_inbox_with_the_command_of_the_timer(self):
        code, body = self.post(waiting=3, states=[['done', None, 9]])
        self.assertEqual((200, 'ok', 3, 5), (code, body['status'], body['handled'], len(self.calls)))
        command, options = self.calls[0]
        start = unit('dank-customer-sync.service')['Service']['ExecStart'].split()
        self.assertEqual([a for a in start[2:] if a.startswith('--') or a == 'work-customers-once'],
                         [a for a in command[3:] if a.startswith('--') or a == 'work-customers-once'])
        self.assertEqual('shop.example.test', command[command.index('--customer-site') + 1])
        # As the installed unit: the worker never holds the receiver's webhook secret.
        self.assertEqual({'COMMERCE_INBOX_DSN', 'COMMERCE_STAGING_ONLY', 'ERP_AUTHORIZATION', 'PATH', 'PYTHONPATH',
                          'CREDENTIALS_DIRECTORY'}, set(options['env']))

    def test_one_call_is_bounded_and_reports_what_waits(self):
        code, body = self.post(waiting=10 ** 6, states=[['dead', 'mapping_review', 2], ['pending', 'target_error', 4]])
        self.assertEqual((200, 'attention', ep.CUSTOMER_LIMIT, 2, 4),
                         (code, body['status'], body['handled'], body['attention_total'], body['pending']))
        self.assertEqual([{'reason': 'mapping_review', 'count': 2}], body['attention'])
        self.assertEqual('idle', self.post()[1]['status'])

    def test_failure_overlap_and_an_unclear_site_deliver_nothing_more(self):
        self.assertEqual((502, 'error'), (lambda r: (r[0], r[1]['status']))(self.post(fail=True)))
        self.assertEqual(1, len(self.calls))
        with open(self.state / 'run.lock', 'a') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            self.assertEqual(409, self.post(waiting=1)[0])
        for sites in ({}, {'a.example.test': {}, 'b.example.test': {}}):
            self.sites(sites)
            self.assertEqual(502, self.post(waiting=1)[0])
        (self.credentials / 'inbox.json').write_text('{}')
        self.assertEqual(503, self.post(waiting=1)[0])
        self.assertEqual(1, len(self.calls))

    def test_time_limits_fit_inside_each_other(self):
        longest = ep.CUSTOMER_START + ep.CUSTOMER_DELIVERY + ep.CUSTOMER_COUNT
        workflow = renderer.workflows()['RootedOps - Customer Sync.json']
        n8n = next(n for n in workflow['nodes'] if n['type'].endswith('.httpRequest'))['parameters']['options']['timeout'] / 1000
        self.assertTrue(longest <= ep.SERVICES['customer-sync']['seconds'] < n8n
                        < int(unit('rootedops-customer-sync-run@.service')['Service']['RuntimeMaxSec']))

    def test_versioned_units_keep_the_names_the_backup_fence_expects(self):
        fence = (ROOT / 'backup/commerce-timer-fence.sh').read_text()
        self.assertIn('dank-customer-sync.timer', fence)
        self.assertEqual('15s', unit('dank-customer-sync.timer')['Timer']['OnUnitInactiveSec'])
        self.assertEqual('dank-customer-inbox.service', unit('dank-customer-sync.service')['Unit']['Requires'])
        self.assertEqual('dank-customer-sync.timer', unit('rootedops-customer-sync-run.socket')['Unit']['Conflicts'])
        self.assertNotIn('Install', unit('rootedops-customer-sync-run.socket'))
        for name in ('dank-customer-inbox.service', 'dank-customer-sync.service'):
            self.assertNotIn('\nEnvironment=', (UNITS / name).read_text())  # settings stay in private files


class WorkerLockTests(unittest.TestCase):
    def sync(self, folder):
        path = folder / 'commerce-notifications.json'
        path.write_text(json.dumps(dict(enabled=True, cutoff_iso=CUTOFF, site_key='danks.store',
                                        woo_origin='https://dankmushrooms.net')))
        path.chmod(0o600)
        out = io.StringIO()
        with patch.object(sys, 'argv', ['worker', 'sync', '--config', str(path), '--ledger', str(folder / 'ledger.sqlite3')]), \
                patch.dict(sys.modules, psycopg=MagicMock()), \
                patch.dict('os.environ', WOO_AUTHORIZATION='x', COMMERCE_LIVE_MP_DSN='x'), \
                patch.object(notifications, '_audit_connection'), \
                patch.object(notifications, 'woo_event_transport', return_value=(None, None)), \
                patch.object(notifications, '_load_order_snapshots', return_value=[]) as load, \
                contextlib.redirect_stdout(out):
            notifications._main()
        return json.loads(out.getvalue()), load.call_count

    def test_a_second_run_does_no_work_until_the_first_ends(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with open(folder / 'ledger.sqlite3.lock', 'a') as other:
                fcntl.flock(other, fcntl.LOCK_EX)
                output, loaded = self.sync(folder)
                self.assertEqual((True, 0), (output['busy'], loaded))
                self.assertFalse((folder / 'ledger.sqlite3').exists())
            output, loaded = self.sync(folder)
            self.assertEqual((None, 1), (output.get('busy'), loaded))
            self.assertEqual(1, self.sync(folder)[1])  # released again

    def test_a_run_stopped_while_sending_does_not_send_again(self):
        """The time limit can stop a run after WooCommerce sent the email and before the ledger knows."""
        import test_commerce_shipment_notifications as fixtures
        case = fixtures.ShipmentNotificationTests()
        case.setUp()
        self.addCleanup(case.doCleanups)

        def stopped(order, event):
            case.woo.deliver(order, event)
            raise KeyboardInterrupt

        def send(deliver):
            return notifications.dispatch_notification(case.db, case.shipment, 'ready_for_pickup', cutoff_iso=case.cutoff,
                                                       deliver=deliver, reconcile=case.woo.reconcile, enabled=True)
        with self.assertRaises(KeyboardInterrupt):
            send(stopped)
        self.assertEqual([('sending',)], case.db.execute('SELECT state FROM shipment_notifications').fetchall())
        self.assertEqual('reconciled_delivered', send(case.woo.deliver)['status'])
        self.assertEqual((1, 1), (len(case.woo.emails), case.woo.deliver_calls))


class UnitTests(unittest.TestCase):
    def test_timer_and_endpoint_exclude_each_other_and_start_nowhere_by_themselves(self):
        socket_unit = unit('rootedops-notifications-run.socket')
        self.assertEqual('rootedops-commerce-notifications.timer', socket_unit['Unit']['Conflicts'])
        self.assertEqual('127.0.0.1:8107', socket_unit['Socket']['ListenStream'])
        self.assertNotIn('Install', socket_unit)
        self.assertNotIn('Install', unit('rootedops-notifications-run@.service'))

    def test_the_run_has_the_sandbox_ledger_and_authorization_of_the_timer(self):
        timer = unit('rootedops-commerce-notifications.service')['Service']
        run = unit('rootedops-notifications-run@.service')['Service']
        for key in ('User', 'Group', 'StateDirectory', 'StateDirectoryMode', 'NoNewPrivileges', 'ProtectSystem', 'ProtectHome',
                    'PrivateTmp', 'PrivateDevices', 'RestrictAddressFamilies', 'CapabilityBoundingSet', 'UMask'):
            self.assertEqual(timer[key], run[key], key)
        text = (UNITS / 'rootedops-notifications-run@.service').read_text()
        for source in ('/run/rootedops/commerce-notifications.env', '/etc/rootedops/commerce-notifications.json',
                       '/run/rootedops/commerce-notifications-authorized'):
            self.assertIn(source, text)
        self.assertGreater(int(run['RuntimeMaxSec']), ep.SERVICES['notifications']['seconds'])

    def test_the_token_is_projected_only_when_strong(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / '.env', Path(directory) / 'out'
            for token, accepted in (('', True), (TOKEN, True), ('short', False)):
                source.write_text('COMMERCE_LIVE_MP_DSN=host=db\nCOMMERCE_WOO_FULFILLMENT_AUTHORIZATION=Basic x\n'
                                  f'COMMERCE_NOTIFICATIONS_TOKEN={token}\n')
                source.chmod(0o600)
                with contextlib.nullcontext() if accepted else self.assertRaises(ValueError):
                    commerce_order_worker_env.project(source, target, 'notifications')
                    self.assertEqual(bool(token), 'COMMERCE_NOTIFICATIONS_TOKEN' in target.read_text())


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = json.loads((ROOT / 'n8n/RootedOps - Customer Notifications.json').read_text())

    def test_the_export_is_current_inactive_and_holds_no_secret(self):
        from install_n8n_workflows import validate
        self.assertEqual(0, renderer.main(['--check']))
        for name in renderer.workflows():
            self.assertIs(False, json.loads((ROOT / 'n8n' / name).read_text())['active'])
            self.assertEqual([], validate(ROOT / 'n8n' / name)[1])
        self.assertNotIn('credentials', json.dumps(self.workflow))
        http = next(n for n in self.workflow['nodes'] if n['type'].endswith('.httpRequest'))
        self.assertFalse(http['retryOnFail'])
        seconds = http['parameters']['options']['timeout'] / 1000
        self.assertTrue(ep.SERVICES['notifications']['seconds'] < seconds
                        < int(unit('rootedops-notifications-run@.service')['Service']['RuntimeMaxSec']))

    def classify(self, item):
        code = next(n['parameters']['jsCode'] for n in self.workflow['nodes'] if n['type'].endswith('.code'))
        harness = ('const data = {}; const $execution = {id: 7, customData: {set: (k, v) => { data[k] = v; }}};'
                   f'const $input = {{first: () => ({{json: {json.dumps(item)}}})}};'
                   f'try {{ const r = (() => {{ {code} }})(); console.log(JSON.stringify([data.outcome, r[0].json.outcome])); }}'
                   'catch (e) { console.log(JSON.stringify([data.outcome, "error"])); }')
        return json.loads(subprocess.run(['node', '-e', harness], capture_output=True, text=True, check=True).stdout)

    @unittest.skipUnless(shutil.which('node'), 'node required')
    def test_every_answer_reaches_one_visible_outcome(self):
        for code, status, expected in ((200, 'idle', ['done', 'done']), (200, 'ok', ['done', 'done']),
                                       (200, 'attention', ['attention'] * 2), (200, 'off', ['off', 'off']),
                                       (409, 'busy', ['busy', 'busy']), (503, 'disabled', ['disabled', 'error']),
                                       (502, 'error', ['failed', 'error']), (401, 'unauthorized', ['failed', 'error']),
                                       (200, 'unknown', ['failed', 'error'])):
            self.assertEqual(expected, self.classify({'statusCode': code, 'body': {'status': status}}), (code, status))
        self.assertEqual(['failed', 'error'], self.classify({'error': {'message': 'refused'}}))
        switch = next(n for n in self.workflow['nodes'] if n['type'].endswith('.switch'))
        self.assertEqual(['done', 'attention', 'busy', 'off'], [r['value2'] for r in switch['parameters']['rules']['rules']])


if __name__ == '__main__':
    unittest.main()
