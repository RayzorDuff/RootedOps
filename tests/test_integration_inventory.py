"""The integration inventory matches the repository, and the check refuses new drift."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('check_integration_inventory', ROOT / 'scripts/check_integration_inventory.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
DATA = json.loads((ROOT / check.INVENTORY).read_text())


def workflow(**parameters):
    return json.dumps({'nodes': [{'name': 'In', 'type': 'n8n-nodes-base.webhook', 'parameters': parameters}]})


class RepositoryTests(unittest.TestCase):
    def test_inventory_and_guide_match_the_repository(self):
        self.assertEqual([], check.check_entries(DATA))
        self.assertEqual([], check.check_repository(DATA, ROOT))
        guide = (ROOT / check.GUIDE).read_text()
        self.assertEqual(guide, check.render(guide, DATA))

    def test_discovery_sees_each_kind_of_source(self):
        self.assertIn('config/systemd/rootedops-order-admission.timer', check.unit_files(ROOT))
        self.assertIn('n8n/RootedOps - Catalog Requests.json', check.workflow_files(ROOT))
        self.assertIn('rootedops_commerce.customer_sync.queue_projections', check.scheduler_events(ROOT))
        self.assertIn('rootedops_payroll.services.plaid_sync.automatic_synchronization', check.scheduler_events(ROOT))
        self.assertIn('wordpress/dank-mu-plugins/rootedops-jurisdiction.php', check.outbound_php(ROOT))

    def test_bank_import_export_requires_authentication_and_stays_inactive(self):
        export = check.load_workflow(ROOT / 'n8n/Bank CSV Upload to ERPNext API (Webhook).json')
        [hook] = [n for n in export['nodes'] if n['type'].endswith('.webhook')]
        self.assertEqual('headerAuth', hook['parameters']['authentication'])
        self.assertEqual('bank-import-erpnext-api', hook['parameters']['path'])
        self.assertEqual('BczEfbmzoNNfek8k', export['id'])
        self.assertIs(False, export['active'])
        self.assertNotIn('credentials', hook)


class NewDriftTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.data = {'infrastructure_paths': [{'path': 'config/mounts/', 'reason': 'test'}], 'integrations': []}

    def add(self, path, text=''):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def problems(self):
        return check.check_repository(self.data, self.root)

    def test_unlisted_sources_are_refused(self):
        self.add('config/systemd/new-sync.timer')
        self.add('config/other/new-poller.service')
        self.add('config/mounts/drive.service')
        self.add('n8n/New.json', workflow(authentication='headerAuth'))
        self.add('wordpress/plugin.php', "<?php wp_remote_post($url, $body);")
        self.add('erpnext/apps/a/a/hooks.py', "scheduler_events = {'cron': {'* * * * *': ['a.sync.run']}, 'daily': ['a.b']}")
        found = '\n'.join(self.problems())
        for name in ('new-sync.timer', 'new-poller.service', 'n8n/New.json', 'plugin.php', 'a.sync.run', 'a.b'):
            self.assertIn(name, found)
        self.assertNotIn('drive.service', found)

    def test_listed_sources_pass_and_removed_ones_are_reported(self):
        self.add('config/systemd/known.timer')
        self.data['integrations'] = [{'sources': [{'repository': 'RootedOps', 'path': 'config/systemd/known.timer'}]}]
        self.assertEqual([], self.problems())
        (self.root / 'config/systemd/known.timer').unlink()
        self.assertEqual(['inventory names a missing file: config/systemd/known.timer'], self.problems())

    def test_webhooks_need_authentication(self):
        for index, parameters in enumerate(({}, {'authentication': 'none'}, {'authentication': 'headerAuth'})):
            self.add(f'n8n/{index}.json', workflow(**parameters))
        self.assertEqual(2, len(check.open_webhooks(self.root, check.workflow_files(self.root))))


class DecisionTests(unittest.TestCase):
    def change(self, name, **values):
        data = copy.deepcopy(DATA)
        entry = next(e for e in data['integrations'] if e['id'] == name)
        for key, value in values.items():
            entry.pop(key, None) if value is None else entry.update({key: value})
        return check.check_entries(data)

    def test_business_work_outside_n8n_needs_a_plan_or_a_decision(self):
        self.assertIn('planned change or a recorded decision',
                      ' '.join(self.change('commerce-notifications', disposition='retain')))
        self.assertIn('planned change or a recorded decision', ' '.join(self.change('checkout-tax', exception=None)))

    def test_a_planned_change_needs_an_issue_and_a_phase(self):
        for key in ('issue', 'phase'):
            self.assertIn('needs an issue and a phase', ' '.join(self.change('commerce-notifications', **{key: None})))

    def test_an_approval_needs_its_record_and_review(self):
        self.assertIn('decision record', ' '.join(self.change('checkout-tax', exception={'status': 'approved', 'basis': 'x'})))
        approved = {'status': 'approved', 'basis': 'x', 'record': 'docs/engineering/decisions/missing.md', 'review': 'x'}
        self.assertEqual([], self.change('checkout-tax', exception=approved))
        data = copy.deepcopy(DATA)
        next(e for e in data['integrations'] if e['id'] == 'checkout-tax')['exception'] = approved
        self.assertIn('missing decision record', ' '.join(check.check_repository(data, ROOT)))

    def test_unknown_values_and_dependencies_are_refused(self):
        self.assertTrue(self.change('checkout-tax', placement='cron'))
        self.assertTrue(self.change('checkout-tax', depends_on=['nothing']))
        self.assertTrue(self.change('checkout-tax', issue='later'))


if __name__ == '__main__':
    unittest.main()
