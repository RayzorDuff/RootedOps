"""Component-scoped catalog deployment: additive install, binds, firewall and enablement guards."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import commerce_component_deploy as scoped  # noqa: E402

UFW_ACTIVE = """Status: active

To                         Action      From
--                         ------      ----
22/tcp                     ALLOW       Anywhere
10.205.0.1 8104/tcp        ALLOW       10.205.0.0/24              # RootedOps catalog-requests
10.205.0.1 8105/tcp        ALLOW       10.205.0.0/24
22/tcp (v6)                ALLOW       Anywhere (v6)
"""


def match(protocol, field, right, op='=='):
    return {'match': {'op': op, 'left': {'payload': {'protocol': protocol, 'field': field}}, 'right': right}}


class FakeHost:
    """Answers the fixed command vectors the module runs."""

    def __init__(self, *, addresses=('127.0.0.1', '10.205.0.1'), listeners=None, ufw=UFW_ACTIVE,
                 active=(), ufw_rc=0, nft=None):
        self.addresses = addresses
        self.listeners = listeners or {}
        self.ufw = ufw
        self.ufw_rc = ufw_rc
        self.nft = nft
        self.active = set(active)
        self.calls = []

    def __call__(self, command, check=False, **kwargs):
        self.calls.append(command)
        out, rc = '', 0
        if command[0] == 'nft':
            if self.nft is None:
                raise FileNotFoundError('nft')
            import json
            out = json.dumps({'nftables': self.nft})
        elif command[:4] == ['ip', '-j', 'route', 'get']:
            out = '[{"dev": "br-n8n"}]'
        elif command[:2] == ['ip', '-j']:
            import json
            out = json.dumps([{'addr_info': [{'local': a} for a in self.addresses]}])
        elif command[0] == 'ss':
            port = int(command[-1].split(':')[-1])
            out = ''.join(f'LISTEN 0 5 {addr}:{port} 0.0.0.0:* {owner}\n'
                          for addr, owner in self.listeners.get(port, []))
        elif command[0] == 'ufw':
            out, rc = self.ufw, self.ufw_rc
        elif command[:2] == ['systemctl', 'show']:
            name = command[-1]
            state = 'active' if name in self.active else 'inactive'
            out = f'LoadState=loaded\nActiveState={state}\nSubState={"running" if state == "active" else "dead"}\n'
        elif command[:2] == ['systemctl', 'list-units']:
            import fnmatch
            patterns = [c for c in command[2:] if not c.startswith('-')]
            out = ''.join(f'{name} loaded active running x\n' for name in sorted(self.active)
                          if any(fnmatch.fnmatch(name, pattern) for pattern in patterns))
        return subprocess.CompletedProcess(command, rc, out, '')


class FirewallTests(unittest.TestCase):
    def binds(self, address='10.205.0.1'):
        return [dict(component='catalog-requests', listen=f'{address}:8104'),
                dict(component='catalog-metadata', listen=f'{address}:8105')]

    def test_parse_rules_reads_address_port_and_origin(self):
        rules = scoped.parse_ufw_rules(UFW_ACTIVE)
        self.assertIn(('10.205.0.1', '8104/tcp', '10.205.0.0/24'), rules)
        self.assertIn(('Anywhere', '22/tcp', 'Anywhere'), rules)

    def test_admitted_n8n_network_passes(self):
        report = scoped.firewall_check(self.binds(), '10.205.0.0/24', run=FakeHost())
        self.assertTrue(report['ok'], report)

    def test_missing_rule_reports_the_exact_command(self):
        host = FakeHost(ufw='Status: active\n\nTo  Action  From\n22/tcp                     ALLOW       Anywhere\n')
        report = scoped.firewall_check(self.binds(), '10.205.0.0/24', run=host)
        self.assertFalse(report['ok'])
        self.assertEqual(['10.205.0.1:8104', '10.205.0.1:8105'], report['missing'])
        self.assertIn('sudo ufw allow proto tcp from 10.205.0.0/24 to 10.205.0.1 port 8104', report['commands'][0])

    def test_rule_open_to_anywhere_is_exposure(self):
        host = FakeHost(ufw=UFW_ACTIVE + '8104/tcp                   ALLOW       Anywhere\n')
        report = scoped.firewall_check(self.binds(), '10.205.0.0/24', run=host)
        self.assertFalse(report['ok'])
        self.assertTrue(report['exposure'])

    def test_loopback_bind_needs_no_rule_and_unavailable_ufw_is_unknown(self):
        report = scoped.firewall_check(self.binds('127.0.0.1'), '10.205.0.0/24',
                                       run=FakeHost(ufw='Status: active\n'))
        self.assertTrue(report['ok'])
        report = scoped.firewall_check(self.binds(), '10.205.0.0/24', run=FakeHost(ufw='', ufw_rc=1))
        self.assertEqual('nft_unavailable', report['state'])
        self.assertFalse(report['ok'])

    def nft_report(self, *rules, policy='accept', chains=(), sets=(), ufw='', **options):
        ruleset = [{'chain': dict(family='inet', table='t', name='input', hook='input', type='filter', policy=policy)}]
        ruleset += [{'chain': dict(family='inet', table='t', name=name)} for name, _ in chains]
        ruleset += [{'set': dict(family='inet', table='t', name=name, elem=elem)} for name, elem in sets]
        ruleset += [{'rule': dict(family='inet', table='t', chain='input', expr=list(rule))} for rule in rules]
        ruleset += [{'rule': dict(family='inet', table='t', chain=name, expr=list(rule))} for name, rows in chains for rule in rows]
        return scoped.firewall_check(self.binds(), '10.205.0.0/24',
                                     run=FakeHost(ufw=ufw, ufw_rc=0 if ufw else 1, nft=ruleset, **options))

    def test_nftables_only_host_is_evaluated_not_skipped(self):
        port, source = match('tcp', 'dport', {'set': [8104, 8105]}), match('ip', 'saddr', {'prefix': {'addr': '10.205.0.0', 'len': 24}})
        admit, block, drop = [port, source, {'accept': None}], [port, {'drop': None}], {'drop': None}
        established = [{'match': {'op': 'in', 'left': {'ct': {'key': 'state'}}, 'right': ['established', 'related']}}, {'accept': None}]
        bridge = [{'match': {'op': '==', 'left': {'meta': {'key': 'iifname'}}, 'right': 'br-n8n'}}, {'accept': None}]
        for name, report in {
            'guard with default accept': self.nft_report(admit, block),
            'default drop': self.nft_report(established, admit, policy='drop'),
            'interface rule': self.nft_report(bridge, policy='drop'),
            'inactive ufw': self.nft_report(admit, block, ufw='Status: inactive\n'),
            'jump and named set': self.nft_report([{'jump': {'target': 'sub'}}], [drop],
                                                  chains=[('sub', [[port, match('ip', 'saddr', '@n8n'), {'accept': None}], [{'return': None}]])],
                                                  sets=[('n8n', [{'range': ['10.205.0.1', '10.205.0.200']}])]),
        }.items():
            with self.subTest(name):
                self.assertTrue(report['ok'], report)
        # An open host, also with an inactive ufw, is an exposure with an additive table as remedy.
        for report in (self.nft_report(), self.nft_report(ufw='Status: inactive\n')):
            self.assertFalse(report['ok'])
            self.assertEqual(2, len(report['exposure']))
            self.assertIn('table inet rootedops_catalog_endpoints', report['commands'][0])
            self.assertNotIn('flush', report['commands'][0])
        denied = self.nft_report(established, policy='drop')
        self.assertEqual(['10.205.0.1:8104', '10.205.0.1:8105'], denied['missing'])
        # Rules that cannot be interpreted are never read as safe.
        for expr in ({'xt': {'type': 'match', 'name': 'geoip'}}, {'limit': {'rate': 1}}):
            unknown = self.nft_report([port, expr, {'drop': None}])
            self.assertFalse(unknown['ok'])
            self.assertTrue(unknown['undetermined'])
        self.assertTrue(self.nft_report(admit, [port, {'xt': {'type': 'target', 'name': 'REJECT'}}])['undetermined'])


class BindTests(unittest.TestCase):
    def check(self, address, **host):
        with tempfile.TemporaryDirectory() as tmp:
            return scoped.validate_bind('catalog-requests', address, Path(tmp), run=FakeHost(**host))

    def test_same_port_on_another_address_is_information_not_conflict(self):
        problems, info = self.check('10.205.0.1', listeners={8104: [('127.0.0.1', 'users:(("python3"))')]})
        self.assertEqual([], problems)
        self.assertEqual(['127.0.0.1'], info['other_listeners_same_port'])

    def test_same_address_or_wildcard_conflicts(self):
        problems, _ = self.check('127.0.0.1', listeners={8104: [('127.0.0.1', 'checkout-tax')]})
        self.assertEqual(['port_in_use:127.0.0.1:8104'], problems)
        problems, _ = self.check('10.205.0.1', listeners={8104: [('0.0.0.0', 'other')]})
        self.assertEqual(['port_in_use:0.0.0.0:8104'], problems)

    def test_public_unspecified_and_foreign_addresses_are_refused(self):
        self.assertEqual(['bind_address_not_private:catalog-requests'], self.check('8.8.8.8')[0])
        self.assertEqual(['bind_address_not_private:catalog-requests'], self.check('0.0.0.0')[0])
        self.assertEqual(['bind_address_not_local:10.9.9.9'], self.check('10.9.9.9')[0])
        self.assertEqual(['invalid_bind_address:catalog-requests'], self.check('not-an-ip')[0])

    def test_own_active_socket_on_the_same_bind_is_not_a_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / 'rootedops-catalog-requests.socket.d' / 'bind.conf'
            conf.parent.mkdir()
            conf.write_text(scoped.bind_text('10.205.0.1', 8104))
            host = FakeHost(listeners={8104: [('10.205.0.1', 'systemd')]}, active={'rootedops-catalog-requests.socket'})
            problems, _ = scoped.validate_bind('catalog-requests', '10.205.0.1', Path(tmp), run=host)
        self.assertEqual([], problems)


class ScopedPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / 'repo'
        (self.repo / 'config/systemd').mkdir(parents=True)
        for name in ('rootedops-catalog-requests.socket', 'rootedops-catalog-requests@.service',
                     'rootedops-catalog-metadata.socket', 'rootedops-catalog-metadata@.service',
                     'rootedops-checkout-tax.service'):
            body = '[Service]\nUser=dankmushrooms\n' if name.endswith('.service') else '[Socket]\nListenStream=127.0.0.1:1\n'
            (self.repo / 'config/systemd' / name).write_text(f'# {name}\n{body}')
        self.systemd = base / 'systemd'
        self.systemd.mkdir()
        self.run_dir = base / 'run'
        self.run_dir.mkdir()
        self.dotenv = base / '.env'
        self.dotenv.write_text('X="1"\n')
        self.env_value = 'projection-v1'
        # An unrelated, already-installed unit that must never be rewritten.
        self.unrelated = self.systemd / 'rootedops-checkout-tax.service'
        self.unrelated.write_text('# operator-reviewed unit, different from the repository\n')

    def tearDown(self):
        self.tmp.cleanup()

    def project(self, dotenv, target, role):
        target.write_text(f'{role}:{self.env_value}\n')

    def plan(self, host=None, components=('catalog-metadata', 'catalog-requests'), **kw):
        return scoped.scoped_plan(
            repo=self.repo, systemd_dir=self.systemd, run_dir=self.run_dir, dotenv=self.dotenv,
            components=list(components), render=lambda p: p.read_text(), project=self.project,
            validate_roles=lambda dotenv, roles: dict(ok=True, failed_roles=[]),
            runtime_root=self.repo, check_runtime=lambda venv: dict(ok=True),
            catalog_bind=kw.get('bind', '10.205.0.1'), n8n_source=kw.get('source', '10.205.0.0/24'),
            run=host or FakeHost())

    def install(self, plan, host=None):
        def atomic_write(path, text, mode=0o644):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return scoped.scoped_install(plan, repo=self.repo, systemd_dir=self.systemd, run_dir=self.run_dir,
                                     dotenv=self.dotenv, project=self.project, atomic_write=atomic_write,
                                     render=lambda p: p.read_text(), catalog_bind='10.205.0.1',
                                     run=host or FakeHost())

    def test_install_writes_only_selected_components_then_repeats_as_no_op(self):
        before = self.unrelated.read_bytes()
        plan = self.plan()
        self.assertTrue(plan['ok'], plan['blockers'])
        result = self.install(plan)
        self.assertEqual(sorted(['rootedops-catalog-requests.socket', 'rootedops-catalog-requests@.service',
                                 'rootedops-catalog-metadata.socket', 'rootedops-catalog-metadata@.service',
                                 'commerce-catalog-requests.env', 'commerce-catalog-metadata.env',
                                 'rootedops-catalog-requests.socket.d/bind.conf',
                                 'rootedops-catalog-metadata.socket.d/bind.conf']), sorted(result['written']))
        self.assertFalse(result['writers_activated'])
        self.assertEqual(before, self.unrelated.read_bytes())
        again = self.plan()
        self.assertTrue(again['ok'])
        self.assertTrue(self.install(again)['no_changes'])

    def test_unrelated_running_workers_do_not_block(self):
        host = FakeHost(active={'dank-usps-label@x.timer', 'rootedops-checkout-tax.service'})
        plan = self.plan(host)
        self.assertTrue(plan['ok'], plan['blockers'])

    def test_changing_an_active_authorized_component_is_refused_with_one_step(self):
        self.install(self.plan())
        (self.run_dir / 'catalog-metadata-authorized').write_text('x')
        self.env_value = 'projection-v2'  # a rotated credential changes the projection
        host = FakeHost(active={'rootedops-catalog-metadata.socket'})
        plan = self.plan(host)
        self.assertFalse(plan['ok'])
        self.assertIn('selected_component_active:catalog-metadata', plan['blockers'])
        self.assertIn('selected_component_authorized:catalog-metadata', plan['blockers'])
        self.assertEqual(1, sum('disable-catalog --component catalog-metadata' in s for s in plan['next_steps']))
        with self.assertRaises(RuntimeError):
            self.install(plan)

    def test_timer_component_step_stops_its_timer_instead_of_naming_a_catalog_command(self):
        steps = scoped._next_steps(['stock'], ['selected_component_active:stock'], {})
        self.assertEqual(1, len(steps))
        self.assertIn('systemctl stop rootedops-stock-publisher.timer', steps[0])
        self.assertIn('/run/rootedops/commerce-stock-authorized', steps[0])
        self.assertIn('activate --component stock', steps[0])
        self.assertNotIn('disable-catalog', steps[0])
        self.assertNotIn('rootedops-stock-publisher.service', steps[0])

    def test_unchanged_active_component_is_not_blocked(self):
        self.install(self.plan())
        (self.run_dir / 'catalog-metadata-authorized').write_text('x')
        host = FakeHost(active={'rootedops-catalog-metadata.socket'},
                        listeners={8105: [('10.205.0.1', 'systemd')]})
        self.assertTrue(self.plan(host)['ok'])

    def test_dry_run_blockers_match_the_real_install(self):
        host = FakeHost(ufw='Status: active\n')
        plan = self.plan(host)
        self.assertEqual(['firewall_rule_missing'], plan['blockers'])
        with self.assertRaises(RuntimeError):
            self.install(plan)
        unknown = self.plan(FakeHost(ufw='', ufw_rc=1))
        self.assertEqual(['firewall_state_unknown'], unknown['blockers'])
        opened = self.plan(FakeHost(ufw='', ufw_rc=1, nft=[]))
        self.assertEqual(['firewall_public_exposure'], opened['blockers'])
        self.assertIn('nftables table', opened['next_steps'][0])

    def test_stock_component_is_refused_while_the_legacy_publisher_runs(self):
        for name in ('rootedops-stock-publisher.service', 'rootedops-stock-publisher.timer'):
            (self.repo / 'config/systemd' / name).write_text(f'# {name}\n[Service]\nUser=root\n')
        plan = self.plan(components=('stock',))
        self.assertTrue(plan['ok'], plan['blockers'])
        self.assertEqual(['commerce-stock.env'], [p['target'] for p in plan['projections']])
        legacy = self.plan(FakeHost(active={'dank-woo-stock.timer'}), components=('stock',))
        self.assertIn('legacy_stock_publisher_active:dank-woo-stock.timer', legacy['blockers'])
        with self.assertRaises(RuntimeError):
            self.install(legacy)

    def test_projection_changed_after_planning_is_refused_and_restored(self):
        plan = self.plan()
        self.env_value = 'changed-after-review'
        with self.assertRaises(RuntimeError):
            self.install(plan)
        self.assertFalse((self.run_dir / 'commerce-catalog-metadata.env').exists())

    def test_enable_step_names_the_reviewed_projection_digest(self):
        plan = self.plan()
        digest = hashlib.sha256(b'catalog-metadata:projection-v1\n').hexdigest()
        self.assertTrue(any(digest in step for step in plan['next_steps']), plan['next_steps'])

    def test_enable_refuses_a_projection_that_no_longer_matches_the_private_env(self):
        self.install(self.plan())
        digest = scoped.projection_sha256(self.run_dir, 'catalog-metadata')
        self.env_value = 'rotated'
        self.assertEqual(scoped.stale_projections(self.dotenv, self.run_dir, self.project), ['catalog-metadata', 'catalog-requests'])
        report = scoped.enable_catalog('catalog-metadata', repo=self.repo, systemd_dir=self.systemd, run_dir=self.run_dir, confirm_sha256=digest,
                                       render=lambda p: p.read_text(), activate=self.fail, rollback=self.fail, dotenv=self.dotenv, project=self.project)
        self.assertFalse(report['enabled'])
        self.assertIn('no longer matches .env', report['error'])
        self.env_value = 'projection-v1'
        self.assertEqual(scoped.stale_projections(self.dotenv, self.run_dir, self.project), [])

    def test_unit_that_would_enable_itself_is_rejected(self):
        (self.repo / 'config/systemd/rootedops-catalog-metadata@.service').write_text(
            '[Service]\nUser=x\n[Install]\nWantedBy=multi-user.target\n')
        with self.assertRaises(ValueError):
            self.plan()


class SandboxSettingsTests(unittest.TestCase):
    def test_bind_paths_include_the_erp_application_mount(self):
        text = (ROOT / 'config/systemd/rootedops-catalog-requests@.service').read_text()
        paths = scoped.sandbox_paths(text)
        self.assertTrue(any(p.endswith('erpnext/apps/rootedops_commerce') for p in paths), paths)
        keys = {k for k, _ in scoped.unit_settings(text)}
        self.assertLessEqual({'ProtectSystem', 'ProtectHome', 'BindReadOnlyPaths'}, keys)


if __name__ == '__main__':
    unittest.main()
