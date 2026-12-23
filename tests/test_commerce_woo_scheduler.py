"""WooCommerce background work and missed webhooks on a shop without visitors."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from datetime import datetime, timezone
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
import commerce_woo_scheduler as ws

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
CONFIG = dict(version=1, enabled=True, site_key='danks.store', inbox_database='commerce_inbox',
              redelivery=dict(enabled=True, grace_minutes=10, window_days=14))
ACTIVE = [dict(id=1, topic='order.created', status='active', failures=0), dict(id=2, topic='order.updated', status='active', failures=0)]


class Site:
    """Answers the fixed docker commands; the PHP itself runs in the installed-site acceptance."""

    def __init__(self, orders=(), received=(), accept=True, cron_disabled=False, overdue=0, webhook=2):
        self.orders, self.received = list(orders), dict(received)
        self.accept, self.cron_disabled, self.overdue, self.webhook = accept, cron_disabled, overdue, webhook
        self.sent, self.cron_runs = [], 0

    def __call__(self, command, input=None, **_):
        self.command = command
        import base64
        import re
        request = json.loads(base64.b64decode(re.search(r"base64_decode\('([^']+)'\)", input).group(1)))
        out = dict(cron_disabled=self.cron_disabled, webhooks=ACTIVE)
        if request['step'] == 'run' and not self.cron_disabled:
            self.cron_runs += 1
            out.update(actions=2, cron_run=True, cron_overdue_seconds=30)
        if request['step'] == 'orders':
            out.update(overdue_actions=self.overdue, orders=self.orders)
        if request['step'] == 'redeliver':
            rows = []
            for order in request['ids'] if self.webhook else []:
                self.sent.append(order)
                rows.append(dict(id=order, ok=self.accept))
                if not self.accept:
                    break
            out.update(redelivered=rows, webhook=self.webhook)
        return subprocess.CompletedProcess(command, 0, 'notice\nROOTEDOPS-RESULT:' + json.dumps(out) + '\n', '')


class Scheduler(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def run_once(self, site, config=CONFIG):
        db = Mock()
        db.execute.return_value.fetchall.side_effect = lambda: list(site.received.items())
        return ws.cycle(config, ws.validate(config), self.state, connect=lambda *_: nullcontext(db), run=site, now=NOW)

    def test_due_actions_run_as_the_web_user(self):
        site = Site()
        report = self.run_once(site)
        self.assertEqual((site.cron_runs, report['attention'], report['redelivered']), (1, [], []))
        self.assertEqual(site.command[:5], ['docker', 'exec', '-i', '--user', 'www-data'])

    def test_a_check_never_takes_the_cron_lock(self):
        self.assertLess(ws.PHP.index("$_GET['doing_wp_cron']"), ws.PHP.index("require 'wp-load.php'"))

    def test_a_restored_site_is_never_started(self):
        site = Site(cron_disabled=True)
        with self.assertRaises(ws.Refused):
            self.run_once(site)
        self.assertEqual(site.cron_runs, 0)

    def test_only_changes_without_a_receipt_are_sent_again(self):
        site = Site([dict(id='7', modified=200), dict(id='8', modified=300), dict(id='9', modified=100)], {'8': 300, '9': 50})
        report = self.run_once(site)
        self.assertEqual((site.sent, report['missing_receipts']), (['9', '7'], 2))
        site.received.update({'7': 200, '9': 100})
        self.assertEqual(self.run_once(site)['missing_receipts'], 0)
        self.assertEqual(json.loads((self.state / 'redelivery.json').read_text()), {})
        self.assertEqual(len(site.sent), 2)

    def test_attempts_are_bounded_and_reported(self):
        site = Site([dict(id='7', modified=200), dict(id='8', modified=300)], accept=False)
        for _ in range(ws.MAX_ATTEMPTS + ws.MAX_ATTEMPTS + 3):
            report = self.run_once(site)
        self.assertEqual((site.sent.count('7'), site.sent.count('8')), (ws.MAX_ATTEMPTS, ws.MAX_ATTEMPTS))
        self.assertIn('order_changes_not_received', report['attention'])

    def test_problems_are_reported(self):
        site = Site([dict(id='7', modified=200)], overdue=3, webhook=None)
        self.assertEqual(self.run_once(site)['attention'], ['no_usable_order_updated_webhook', 'overdue_woocommerce_actions'])
        off = dict(CONFIG, redelivery=dict(CONFIG['redelivery'], enabled=False))
        self.assertEqual(self.run_once(Site([dict(id='7', modified=200)]), off)['redelivered'], [])

    def test_configuration_is_exact(self):
        self.assertEqual(ws.validate(CONFIG).name, 'production')
        for change in (dict(enabled=False), dict(version=2), dict(redelivery={}), dict(container='other'),
                       dict(redelivery=dict(CONFIG['redelivery'], window_days=365)), dict(isolated_target='missing-target')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ws.validate(dict(CONFIG, **change))


if __name__ == '__main__':
    unittest.main()
