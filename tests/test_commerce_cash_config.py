"""The ERPNext settings for orders paid in cash come from the private .env."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/commerce_cash_config.py'
KEY = 'synthetic-cash-evidence-key-0123456789'
ENV = f"""COMMERCE_CASH_ACCOUNT="Cash Box - SYN"
COMMERCE_CASH_MAX_ORDER_TOTAL=
COMMERCE_CASH_REVIEW_REFERENCE=SYNTHETIC-REVIEW
COMMERCE_CASH_EVIDENCE_KEY={KEY}
"""
SITE = dict(db_password='synthetic', commerce_routine_order=dict(
    enabled=True, policy_id='routine-1', company='Synthetic Company', max_order_total='150.00'))


class RoutineCashConfigTest(unittest.TestCase):
    def render(self, env=ENV, site=SITE, *options):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ('.env', 'site.json', 'out.json')]
            for path, text in zip(paths, (env, json.dumps(site))):
                path.write_text(text)
                path.chmod(0o600)
            run = subprocess.run([sys.executable, SCRIPT, '--dotenv', paths[0], '--site-config', paths[1],
                                  '--output', paths[2], *options], capture_output=True, text=True)
            self.assertNotIn(KEY, run.stdout + run.stderr)
            self.assertEqual(paths[2].exists(), run.returncode == 0)
            if run.returncode:
                return run.stderr
            self.assertEqual(os.stat(paths[2]).st_mode & 0o777, 0o600)
            return json.loads(paths[2].read_text())

    def test_values_reach_erpnext_and_everything_else_stays(self):
        site = self.render()
        cash = dict(enabled=True, cash_account='Cash Box - SYN', review_reference='SYNTHETIC-REVIEW', max_order_total='150.00')
        self.assertEqual(site, dict(SITE, commerce_routine_order=dict(SITE['commerce_routine_order'], cash=cash),
                                    commerce_cash_accounting=dict(enabled=False, evidence_hmac=KEY)))
        limited = self.render(ENV.replace('TOTAL=', 'TOTAL=80.00'), site)
        self.assertEqual(limited['commerce_routine_order']['cash'], dict(cash, max_order_total='80.00'))

    def test_incomplete_or_unsafe_settings_write_nothing(self):
        for env, message in ((ENV.replace('"Cash Box - SYN"', ''), 'COMMERCE_CASH_ACCOUNT'),
                             (ENV.replace('TOTAL=', 'TOTAL=0'), 'positive amount'),
                             (ENV.replace('TOTAL=', 'TOTAL=many'), 'positive amount'),
                             (ENV.replace(KEY, 'short'), '32 characters')):
            with self.subTest(message):
                self.assertIn(message, self.render(env))
        self.assertIn('commerce_routine_order', self.render(ENV, {}))

    def test_another_installed_key_is_replaced_only_on_request(self):
        site = dict(SITE, commerce_cash_accounting=dict(enabled=True, evidence_hmac='x' * 40, approved_orders={'a': 1}))
        self.assertIn('--replace-key', self.render(ENV, site))
        self.assertEqual(self.render(ENV, site, '--replace-key')['commerce_cash_accounting'],
                         dict(enabled=True, evidence_hmac=KEY, approved_orders={'a': 1}))


if __name__ == '__main__':
    unittest.main()
