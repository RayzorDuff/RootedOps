"""Credential provisioning, n8n credential history and the reviewed operating defaults."""
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'integrations/commerce')]
import commerce_credentials as credentials
import commerce_operating_defaults as operating
import n8n_credential_history as history

REVIEW = dict(enabled=True, version=1, policy_id='zero-balance-2026', treatments=['owner_distribution'],
              reviewer='Synthetic reviewer', review_reference='synthetic', valid_from='2026-12-01T00:00:00Z',
              valid_through='2027-06-01T00:00:00Z')


class Private(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def private(self, name, value):
        path = self.tmp / name
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        path.chmod(0o600)
        return path


class Credentials(Private):
    def cli(self, *args):
        out = io.StringIO()
        with patch.object(sys, 'argv', ['commerce_credentials.py', *map(str, args)]), patch('sys.stdout', out), \
                patch('sys.stderr', io.StringIO()):
            credentials.main()
        return out.getvalue()

    def test_missing_values_are_created_without_being_shown(self):
        env = self.private('.env', "# keep\nCOMMERCE_CATALOG_REQUESTS_TOKEN=existing-value\nDANK_MP_ZERO_BALANCE_KEY=\nOTHER='a b'\n")
        out = self.cli('generate', '--dotenv', env, '--name', 'DANK_MP_ZERO_BALANCE_KEY',
                       '--name', 'COMMERCE_CATALOG_REQUESTS_TOKEN', '--name', 'COMMERCE_ORDER_OPERATOR_TOKEN')
        values = credentials.settings(env.read_text())
        self.assertRegex(values['DANK_MP_ZERO_BALANCE_KEY'], '^[0-9a-f]{64}$')
        self.assertEqual((values['COMMERCE_CATALOG_REQUESTS_TOKEN'], values['OTHER']), ('existing-value', "'a b'"))
        self.assertEqual(json.loads(out)['kept'], ['COMMERCE_CATALOG_REQUESTS_TOKEN'])
        for name in ('DANK_MP_ZERO_BALANCE_KEY', 'COMMERCE_ORDER_OPERATOR_TOKEN'):
            self.assertNotIn(values[name], out)
        self.assertEqual(env.stat().st_mode & 0o777, 0o600)
        self.assertTrue(env.read_text().startswith('# keep\n'))
        self.assertEqual([p.name for p in self.tmp.iterdir()], ['.env'])

    def test_rotation_needs_the_name_twice_and_reports_the_other_side(self):
        env = self.private('.env', 'COMMERCE_ORDER_OPERATOR_TOKEN=old-value\n')
        with self.assertRaises(SystemExit):
            self.cli('rotate', '--dotenv', env, '--name', 'COMMERCE_ORDER_OPERATOR_TOKEN', '--confirm', 'other')
        self.assertIn('old-value', env.read_text())
        out = json.loads(self.cli('rotate', '--dotenv', env, '--name', 'COMMERCE_ORDER_OPERATOR_TOKEN',
                                  '--confirm', 'COMMERCE_ORDER_OPERATOR_TOKEN'))
        self.assertNotIn('old-value', env.read_text())
        self.assertIn('Appsmith', out['next_steps']['COMMERCE_ORDER_OPERATOR_TOKEN'])

    def test_unsafe_files_are_refused(self):
        env = self.private('.env', 'A=1\n')
        env.chmod(0o640)
        with self.assertRaises(ValueError):
            credentials.read(env)
        link = self.tmp / 'link'
        link.symlink_to(env)
        with self.assertRaises(OSError):
            credentials.read(link)
        with self.assertRaises(ValueError):
            credentials.settings('COMMERCE_ORDER_OPERATOR_TOKEN=a\nCOMMERCE_ORDER_OPERATOR_TOKEN=b\n')

    def test_issued_credentials_are_reported_not_invented(self):
        report = credentials.check('COMMERCE_OPERATOR_INBOX_DSN=CHANGE_ME\n', ['woo-scheduler', 'operator'])
        self.assertEqual(report['woo-scheduler'], dict(ready=False, missing=['COMMERCE_OPERATOR_INBOX_DSN'],
                                                       can_generate=[], optional_not_set=[]))
        self.assertIn('COMMERCE_ORDER_OPERATOR_TOKEN', report['operator']['can_generate'])


class WebhookHistory(Private):
    def database(self, settings, rows):
        path = self.tmp / 'database.sqlite'
        db = sqlite3.connect(path)
        db.executescript('''CREATE TABLE workflow_entity(id, name, active, nodes, settings);
            CREATE TABLE execution_entity(id, workflowId, deletedAt); CREATE TABLE execution_data(executionId, data);''')
        hook = [dict(type='n8n-nodes-base.webhook', parameters=dict(authentication='headerAuth'))]
        db.execute('INSERT INTO workflow_entity VALUES (?,?,1,?,?)', ('W1', 'Woo Pack', json.dumps(hook), json.dumps(settings)))
        db.execute('INSERT INTO workflow_entity VALUES (?,?,1,?,?)', ('W2', 'Schedule', '[]', '{}'))
        for number, deleted in enumerate(rows):
            db.execute('INSERT INTO execution_entity VALUES (?,?,?)', (number, 'W1', deleted))
            db.execute('INSERT INTO execution_data VALUES (?,?)', (number, '[{"headers":"1"},{"x-key":"synthetic-secret"}]'))
        db.commit()
        db.close()
        return path

    def test_stored_headers_and_unsafe_settings_are_reported_without_values(self):
        report = history.check(self.database({}, [None, '2026-12-23']))
        self.assertFalse(report['ok'])
        self.assertEqual(len(report['workflows']), 1)
        self.assertEqual((report['workflows'][0]['stored_with_headers'], report['workflows'][0]['waiting_for_n8n_cleanup']), (2, 1))
        self.assertNotIn('synthetic-secret', json.dumps(report))

    def test_reviewed_settings_without_history_pass(self):
        self.assertTrue(history.check(self.database(history.NOT_SAVED, []))['ok'])

    def test_rotation_requires_the_old_key_to_fail(self):
        def opener(accepted):
            def call(request, timeout):
                if request.get_method() != 'POST':
                    raise HTTPError(request.full_url, 404, 'n8n registers this webhook for POST only', {}, io.BytesIO())
                if request.get_header('X-key') in accepted:
                    return type('R', (), dict(status=200, __enter__=lambda s: s, __exit__=lambda *a: None))()
                raise HTTPError(request.full_url, 403, 'no', {}, io.BytesIO())
            return call
        url = 'https://n8n.example.test/webhook/fulfillment/woo/list'
        self.assertTrue(history.verify_rotation(url, 'X-key', 'old', 'new', opener=opener({'new'}))['ok'])
        self.assertFalse(history.verify_rotation(url, 'X-key', 'old', 'new', opener=opener({'new', 'old'}))['ok'])
        for bad in (url.replace('/list', '/dispatch'), url + '?x=1'):
            with self.assertRaises(ValueError):
                history.verify_rotation(bad, 'X-key', 'old', 'new', opener=opener({'new'}))


class Defaults(Private):
    def setUp(self):
        super().setUp()
        self.private('commerce-order.json', dict(mode='production', enabled=True, automation_enabled=True, automatic_capture=False,
                                                 publication_enabled=True, woo_origin='https://dankmushrooms.net',
                                                 inbox_database='commerce_inbox', draft_policy=dict(company='PRIVATE COMPANY')))
        self.private('commerce-notifications.json', dict(enabled=False, complete_orders=False, site_key='danks.store',
                                                         zero_balance_completion_policy='old'))

    def test_plan_shows_the_exact_change_and_writes_private_candidates(self):
        before = {p.name: p.read_bytes() for p in self.tmp.iterdir()}
        report = operating.plan(self.tmp, self.tmp / 'out', REVIEW)
        changes = {(c['file'], c['setting']): c['proposed'] for c in report['changes']}
        self.assertEqual(changes['commerce-order.json', 'publication_enabled'], False)
        self.assertEqual(changes['commerce-order.json', 'shipment_delivery_enabled'], True)
        self.assertEqual(changes['commerce-notifications.json', 'zero_balance_completion'], REVIEW)
        self.assertNotIn('PRIVATE COMPANY', json.dumps(report))
        self.assertFalse(report['activated'])
        order = json.loads((self.tmp / 'out/commerce-order.json').read_text())
        self.assertEqual((order['draft_policy']['company'], order['automatic_capture']), ('PRIVATE COMPANY', False))
        notices = json.loads((self.tmp / 'out/commerce-notifications.json').read_text())
        self.assertNotIn('zero_balance_completion_policy', notices)
        self.assertFalse(notices['complete_orders'])
        for path in (self.tmp / 'out').iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual({p.name: p.read_bytes() for p in self.tmp.iterdir() if p.is_file()}, before)
        with self.assertRaises(FileExistsError):
            operating.plan(self.tmp, self.tmp / 'out', REVIEW)

    def test_zero_balance_completion_needs_a_review(self):
        report = operating.plan(self.tmp, self.tmp / 'out')
        self.assertNotIn('zero_balance_completion', [c['setting'] for c in report['changes']])
        self.assertTrue(any('no reviewed policy' in note for note in report['notes']))
        with self.assertRaises(ValueError):
            operating.plan(self.tmp, self.tmp / 'bad', dict(REVIEW, reviewer='REPLACE'))
        self.assertFalse((self.tmp / 'bad').exists())

    def test_the_scheduler_candidate_is_valid(self):
        import commerce_woo_scheduler
        operating.plan(self.tmp, self.tmp / 'out')
        commerce_woo_scheduler.validate(json.loads((self.tmp / 'out/commerce-woo-scheduler.json').read_text()))

    def test_status_reports_overrides_and_two_stock_writers(self):
        run_dir, systemd = self.tmp / 'run', self.tmp / 'systemd'
        (systemd / 'rootedops-order-admission.service.d').mkdir(parents=True)
        (systemd / 'rootedops-order-admission.service.d/local.conf').write_text('[Service]\n')
        run_dir.mkdir()
        (run_dir / 'commerce-stock-authorized').write_text('x')
        report = operating.status(self.tmp, run_dir, systemd,
                                  run=lambda c, **k: subprocess.CompletedProcess(c, 0, 'inactive\n', ''))
        self.assertEqual(len(report['components']['admission']['local_overrides']), 1)
        self.assertEqual(report['stock_writers'], ['stock component', 'order worker'])
        self.assertFalse(report['one_stock_writer'])

    def test_an_authorized_worker_that_does_not_run_is_reported(self):
        run_dir = self.tmp / 'run'
        run_dir.mkdir()
        (run_dir / 'commerce-notifications-authorized').write_text('x')

        def attention(timer, result='success'):
            def run(command, **_):
                answer = result if 'Result' in command else '2026-01-01' if 'show' in command else timer
                return subprocess.CompletedProcess(command, 0, answer + '\n', '')
            found = operating.status(self.tmp, run_dir, self.tmp / 'systemd', run=run)['components']
            self.assertIsNone(found['stock']['attention'], 'not authorized, so not expected to run')
            return found['notifications']['attention']
        self.assertIn('sudo systemctl start rootedops-commerce-notifications.timer', attention('inactive'))
        self.assertIn('The last run failed', attention('active', 'exit-code'))
        self.assertIsNone(attention('active'))


class Examples(unittest.TestCase):
    def test_examples_activate_nothing(self):
        import completion_policy
        for name in ('commerce-order', 'commerce-notifications', 'commerce-woo-scheduler'):
            config = json.loads((ROOT / f'config/{name}.example.json').read_text())
            self.assertIs(config['enabled'], False)
        notices = json.loads((ROOT / 'config/commerce-notifications.example.json').read_text())
        self.assertIsNone(completion_policy.load(notices))


if __name__ == '__main__':
    unittest.main()
