"""One plan/apply/verify entry point: order, resume, clean installs without credentials, and no writer activation."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'integrations/commerce')]
import commerce_release as release  # noqa: E402

LIVE = 'COMMERCE_LIVE_MP_DSN="host=10.0.0.5 dbname=mushroomprocess_bridge user=worker password=TOPSECRET"\n'


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo, self.mp = self.base / 'ro', self.base / 'mp'
        for path in (self.repo / release.APP, self.repo / 'config/systemd', self.mp / 'appsmith', self.mp / 'schema/pgsql/ops', self.base / 'systemd'):
            path.mkdir(parents=True)
        (self.repo / release.APP / 'hooks.py').write_text('new')
        (self.mp / 'appsmith/MushroomProcess.json').write_text('{}')
        (self.mp / 'schema/pgsql/ops/commerce_completion_grants.sql').write_text('GRANTS')
        for name in release.deploy.SYSTEMD_UNITS + release.deploy.standing.BOOT_UNITS:
            (self.repo / 'config/systemd' / name).write_text('[Unit]\n')
        self.env = self.base / '.env'; self.write_env(LIVE)
        self.args = SimpleNamespace(repo=self.repo, mp_repo=self.mp, dotenv=self.env, python=None, profile=None, state_dir=self.base / 'state',
                                    systemd_dir=self.base / 'systemd', run_dir=self.base / 'run', runtime_user='worker')
        self.args.state_dir.mkdir(mode=0o700)
        self.host = dict(running=True, migrations=2, identity=False, grants=False, app='old', image='new', plugins=False, n8n='update', published=True,
                         revision='a' * 40, dirty='', branch='main', receiver=True)
        self.changes, self.failing = [], None
        p = patch.object(release.deploy, 'check_venv_psycopg', lambda path: dict(ok=True, version='3')); p.start(); self.addCleanup(p.stop)

    def write_env(self, text):
        self.env.write_text(text); self.env.chmod(0o600)

    def change(self, name, **state):
        self.changes.append(name)
        if self.failing == name:
            return SimpleNamespace(returncode=1, stdout='', stderr='boom password=TOPSECRET')
        self.host.update(state)
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def run_host(self, argv, *, input=None, stdout=None, **_):
        h, text = self.host, ' '.join(argv)
        ok = lambda out='', code=0: SimpleNamespace(returncode=code, stdout=out, stderr='')  # noqa: E731
        if argv[0] == 'git':
            self.assertEqual(argv[1], '--no-optional-locks')
            return ok({'rev-parse': h['revision'], 'branch': h['branch'], 'status': h['dirty'], 'ls-files': release.APP + '/hooks.py'}[argv[4]] + '\n')
        if 'RestartPolicy' in text:
            return ok(h.get('restart', 'unless-stopped') + '\n')
        if argv[-1] == 'standing':
            return ok(json.dumps(dict(dict(enrolled=False, fenced=None, components={}, authorized=[], attention=[]), **h.get('standing', {}))))
        if 'projections' in argv:
            return ok(json.dumps(dict(dict(refresh={}, refused={}, finishing=[], endpoints_to_start=[]), **h.get('drift', {}))))
        if 'worker_access' in text:
            self.assertEqual((input, argv[-1]), ('token key:SECRET', 'erp.danks.store'))
            self.assertNotIn('SECRET', text)
            return ok(json.dumps(h.get('access', dict(ready=True, missing=[], dedicated_role=True))))
        if 'inspect' in argv:
            return ok('true\n' if h['running'] and 'State' in text else 'sha256:img\n' if h['running'] else '', 0 if h['running'] else 1)
        if 'pg_dump' in text:
            self.changes.append('backup'); stdout.write(b'dump'); return ok()
        if 'pg_restore' in text:
            return ok()
        if 'deploy_latest_migrations.sh' in text:
            if '--dry-run' in argv:
                return ok(f"DEPLOY_LATEST_MIGRATIONS_PLAN_OK: pending_first={h['migrations']} (x)\n")
            if '--skip-verify' in argv:
                return self.change('migrations', migrations=0)
            # Simulate the real C.5.2 -> C.6 circular grant dependency: final 104 role verification
            # fails if an existing stock-publisher role still has old grants (identity not yet reconciled).
            if h.get('stock_role_exists') and not h['identity']:
                return SimpleNamespace(returncode=1, stdout='', stderr='ERROR: mp_stock_publisher cannot use its interface')
            return self.change('role_verify')
        if 'provision_stock_publisher.py' in text:
            if 'check' in argv:
                return ok(json.dumps(dict(ready=h['identity'], credential=dict(login='x'), problems=[])), 0 if h['identity'] else 1)
            return self.change('identity', identity=True)
        if 'psql' in text:
            return ok('true' if h['grants'] else 'false') if input != 'GRANTS' else self.change('grants', grants=True)
        if 'sha256sum' in text:
            return ok(hashlib.sha256((h['app'] if 'exec' in argv else h['image']).encode()).hexdigest() + '  hooks.py\n')
        if 'erpnext/deploy.sh' in text:
            self.assertEqual(argv[-2:], ['--revision', h['revision']])  # pinned: never pulls
            return self.change('erpnext', app='new')
        if 'deploy_wordpress.sh' in text:
            if '--dry-run' in argv:
                return ok() if h['plugins'] else SimpleNamespace(returncode=1, stdout='', stderr='DRY_RUN: bind-mount refresh would recreate only x')
            return self.change('wordpress', plugins=True)
        if 'deploy_commerce.sh' in text:
            for name in release.deploy.SYSTEMD_UNITS + release.deploy.standing.BOOT_UNITS:
                (self.args.systemd_dir / name).write_text('[Unit]\n')
            return self.change('services', drift={})
        if 'install_n8n_workflows.py' in text:
            self.assertEqual(argv[:2], ['python3', '-B'])  # never elevate the release or backup writer
            self.assertIn('--sudo-docker', argv)
            if 'plan' in argv:
                return ok(json.dumps(dict(ok=True, workflows=[dict(id='RoCatRequests001', action=h['n8n'], published=h['published'])])))
            if 'install' in argv:
                if h['n8n'] == 'unchanged':
                    return ok()
                return self.change('n8n', n8n='unchanged', published=False)
            return self.change('publish', published=True)
        if argv[:3] == ['sudo', 'test', '-f']:
            return ok(code=0 if h['receiver'] else 1)
        if 'commerce_operating_defaults.py' in text:
            return ok(json.dumps(dict(stock_writers=['stock component'], one_stock_writer=True, shipment_delivery_enabled=True, components={})))
        raise AssertionError(text)

    def plan(self):
        report = release.Release(self.args, run=self.run_host).plan()
        if report['ok']:
            release.deploy.atomic_write_private(self.args.state_dir / report['plan_sha256'][:16] / 'plan.json', json.dumps(report))
        return report

    def apply(self, digest):
        with open(os.devnull, 'w') as quiet, patch.object(sys, 'stderr', quiet):
            return release.Release(self.args, run=self.run_host).apply(digest)

    def test_order_identity_is_checked_with_its_own_key_and_never_blocks_the_repair(self):
        self.assertEqual(self.plan()['steps']['erp_order_identity']['state'], 'unconfigured')
        self.write_env(LIVE + 'COMMERCE_ORDER_ERP_AUTHORIZATION="token key:SECRET"\n')
        self.assertEqual(self.plan()['steps']['erp_order_identity'], dict(state='current', dedicated_role=True))
        self.host['access'] = dict(ready=False, missing=['Sales Invoice:submit', '<script>'], dedicated_role=True)
        plan = self.plan()
        self.assertEqual((plan['steps']['erp_order_identity']['state'], plan['steps']['erp_order_identity']['missing']),
                         ('attention', ['Sales Invoice:submit']))
        self.assertNotIn('erp_order_identity', plan['blocked'] + plan['pending'])
        self.assertNotIn('SECRET', json.dumps(plan))
        self.host['access'] = dict(ready=False, http_status=403)
        self.assertEqual(self.plan()['steps']['erp_order_identity']['http_status'], 403)
        self.assertIn('erp_order_identity', release.Release(self.args, run=self.run_host).verify()['not_current'])

    def test_a_stale_persistent_image_blocks_the_deployment_instead_of_patching_containers(self):
        self.host.update(image='old')
        plan = self.plan()
        self.assertEqual(plan['blocked'], ['erpnext_app'])
        self.assertEqual(plan['steps']['erpnext_app']['image_files_differ'], 1)
        self.assertEqual(self.changes, [])

    def test_upgrade_repeat_and_verify(self):
        self.host['stock_role_exists'] = True  # Existing C.5.2 stock role with old grants before identity reconciliation!
        plan = self.plan()
        self.assertEqual(self.changes, [])
        self.assertEqual(plan['pending'], ['mushroomprocess_migrations', 'stock_publisher_identity',
                                           'mushroomprocess_role_verification', 'completion_grants', 'erpnext_app',
                                           'wordpress_plugins', 'host_services', 'n8n_workflows'])
        self.assertEqual(plan['steps']['mushroomprocess_migrations']['pending_first'], 2)
        self.assertTrue(plan['steps']['mushroomprocess_migrations']['has_pending_migrations'])
        self.assertEqual(plan['steps']['n8n_workflows']['publish_again'], ['RoCatRequests001'])
        report = self.apply(plan['plan_sha256'])
        expected = ['backup', 'migrations', 'identity', 'role_verify', 'grants', 'erpnext', 'wordpress', 'services', 'n8n', 'publish']
        self.assertEqual(self.changes, expected)
        self.assertFalse(report['writers_authorized'])
        self.assertNotIn('TOPSECRET', json.dumps([plan, report]))
        evidence = Path(report['evidence'])
        self.assertEqual({p.stat().st_mode & 0o077 for p in evidence.iterdir() if p.is_file()}, {0})
        self.apply(plan['plan_sha256']); self.assertEqual(self.changes, expected)
        again = self.plan(); self.assertEqual(again['pending'], [])
        self.apply(again['plan_sha256']); self.assertEqual(self.changes, expected)
        self.assertTrue(release.Release(self.args, run=self.run_host).verify()['ok'])

    def test_a_failed_step_stops_and_the_same_plan_continues(self):
        for step in ('migrations', 'identity', 'role_verify', 'grants', 'erpnext', 'wordpress', 'services', 'n8n', 'publish'):
            self.doCleanups(); self.setUp()
            self.host['stock_role_exists'] = True
            digest = self.plan()['plan_sha256']
            self.failing = step
            with self.subTest(step):
                with self.assertRaises(release.Stopped) as raised:
                    self.apply(digest)
                self.assertNotIn('TOPSECRET', str(raised.exception)); self.assertEqual(self.changes[-1], step)
                before = list(self.changes); self.failing = None
                self.apply(digest)
                self.assertEqual(self.changes[len(before)], step)  # nothing finished is repeated
                self.assertTrue(self.host['published'])

    def test_an_order_policy_without_a_private_env_installs_nothing(self):
        self.env.unlink(); self.host.update(running=False)
        plan = self.plan()
        self.assertEqual((plan['ok'], plan['pending'], plan['steps']['host_services']['state']), (True, [], 'unconfigured'))

    def test_a_clean_host_without_credentials_is_not_blocked(self):
        self.write_env('OTHER=1\n'); self.host.update(running=False, receiver=False)
        plan = self.plan()
        self.assertTrue(plan['ok']); self.assertEqual(plan['pending'], [])
        self.assertEqual({r['state'] for n, r in plan['steps'].items() if n not in ('sources', 'runtime', 'internal_credentials', 'appsmith')}, {'unconfigured'})
        self.assertIn('stock', plan['steps']['internal_credentials']['roles_without_settings'])
        self.apply(plan['plan_sha256']); self.assertEqual(self.changes, [])
        # The database exists already, but nothing external: schema runs, then mandatory role check runs.
        self.host.update(running=True, app='new', plugins=True, n8n='unchanged')
        plan = self.plan(); self.assertEqual(plan['pending'], ['mushroomprocess_migrations', 'mushroomprocess_role_verification'])
        self.apply(plan['plan_sha256']); self.assertEqual(self.changes, ['backup', 'migrations', 'role_verify'])

    def test_checkout_is_connected_to_erpnext_products_by_the_upgrade(self):
        run_dir = self.args.run_dir; run_dir.mkdir()
        checkout = 'COMMERCE_CHECKOUT_TAX_TOKEN=' + 'x' * 48 + '\nCOMMERCE_CHECKOUT_TAX_EVIDENCE_KEY=' + 'e' * 40 + '\n'
        self.write_env(LIVE + checkout)
        release.deploy.project_env(self.env, run_dir / 'commerce-checkout-tax.env', 'checkout-tax')
        (run_dir / 'commerce-checkout-tax-authorized').write_text('checkout-tax:x\n')
        step = self.plan()['steps']['host_services']
        self.assertEqual(step['state'], 'blocked'); self.assertIn('COMMERCE_CATALOG_ERP_READ_AUTHORIZATION', step['reason'])
        self.write_env(LIVE + checkout + 'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION=token a:TOPSECRET\nCOMMERCE_CATALOG_ERP_ORIGIN=https://erp.danks.store\n')
        plan = self.plan(); step = plan['steps']['host_services']
        self.assertEqual(step['state'], 'pending'); self.assertIn('ERPNext', step['checkout_products'])
        self.assertNotIn('credentials_to_renew', step); self.assertNotIn('TOPSECRET', json.dumps(plan))
        release.deploy.scoped.refresh_checkout_catalog(self.env, run_dir, release.deploy.project_env)
        self.assertNotIn('checkout_products', self.plan()['steps']['host_services'])

    def test_components_with_an_earlier_credential_are_named(self):
        run_dir = self.args.run_dir; run_dir.mkdir()
        dsn = 'COMMERCE_STOCK_MP_DSN=user=mp_stock_publisher password=TOPSECRET'
        self.write_env(LIVE + dsn + '\n')
        release.deploy.project_env(self.env, run_dir / 'commerce-stock.env', 'stock')
        self.assertNotIn('credentials_to_renew', self.plan()['steps']['host_services'])
        self.write_env(LIVE + dsn + '2\n')
        plan = self.plan()
        self.assertEqual(plan['steps']['host_services']['credentials_to_renew'], ['stock'])
        self.assertNotIn('TOPSECRET', json.dumps(plan))

    def test_drift_of_running_components_is_renewed_and_a_wider_change_stops_the_upgrade(self):
        self.apply(self.plan()['plan_sha256']); self.assertEqual(self.plan()['pending'], [])
        self.host['drift'] = dict(refresh=dict(admission=['ERP_AUTHORIZATION']))
        plan = self.plan(); step = plan['steps']['host_services']
        self.assertEqual((step['state'], step['settings_to_renew']), ('pending', dict(admission=['ERP_AUTHORIZATION'])))
        self.assertFalse(release.Release(self.args, run=self.run_host).verify()['ok'])  # an earlier credential is not a finished upgrade
        self.host['drift']['refresh']['stock'] = ['COMMERCE_STOCK_MP_DSN']
        self.assertNotEqual(self.plan()['plan_sha256'], plan['plan_sha256'])  # what is renewed is part of the review
        self.apply(self.plan()['plan_sha256']); self.assertEqual(self.plan()['steps']['host_services']['state'], 'current')
        self.host['drift'] = dict(refused={'usps-label': ['MP_SHIPPING_USPS_PICKUP_ENABLED']}); before = list(self.changes)
        step = self.plan()['steps']['host_services']
        self.assertEqual(step['state'], 'blocked'); self.assertIn('usps-label', step['reason']); self.assertEqual(self.changes, before)

    def test_plan_and_verify_name_what_a_reboot_would_not_bring_back(self):
        self.apply(self.plan()['plan_sha256'])
        step = lambda: self.plan()['steps']['reboot_recovery']  # noqa: E731
        self.assertEqual(step()['state'], 'unconfigured')  # nothing is authorized, so nothing is lost
        self.host['standing'] = dict(authorized=['stock'], attention=['A reboot would stop commerce: this host is not enrolled. Run enroll'])
        self.assertEqual(step()['state'], 'manual'); self.assertIn('Run enroll', step()['action'])
        report = release.Release(self.args, run=self.run_host).verify()
        self.assertFalse(report['ok']); self.assertIn('reboot_recovery', report['writers']['attention'])
        self.host['standing'] = dict(enrolled=True, authorized=['stock'], components=dict(stock=dict(units={'x.timer': 'running'})))
        self.assertEqual(step()['state'], 'current'); self.assertTrue(release.Release(self.args, run=self.run_host).verify()['ok'])
        self.host['restart'] = 'no'
        self.assertIn('no restart policy', step()['action'])
        self.assertEqual(self.plan()['pending'], [])  # an operator decision, never an upgrade step

    def test_a_failed_role_check_is_repeated_although_the_schema_is_current(self):
        self.host['stock_role_exists'] = True
        plan = self.plan(); self.failing = 'role_verify'
        with self.assertRaisesRegex(release.Stopped, 'role check failed'):
            self.apply(plan['plan_sha256'])
        # Schema migrations and stock identity already committed; backup dump and unchecked state stay retained!
        self.assertEqual(self.host['migrations'], 0)
        self.assertTrue(self.host['identity'])
        self.assertTrue((self.args.state_dir / plan['plan_sha256'][:16] / 'mushroomprocess.dump').is_file())
        self.assertEqual(self.plan()['steps']['mushroomprocess_migrations']['state'], 'current')
        self.assertEqual(self.plan()['steps']['mushroomprocess_role_verification']['state'], 'pending')
        with self.assertRaisesRegex(release.Stopped, 'role check failed'):
            self.apply(plan['plan_sha256'])
        self.failing = None
        self.apply(plan['plan_sha256'])
        # Backup, migrations, and identity were NOT repeated; only mandatory role verification resumed!
        self.assertEqual(self.changes[:6], ['backup', 'migrations', 'identity', 'role_verify', 'role_verify', 'role_verify'])
        self.assertEqual(self.plan()['steps']['mushroomprocess_role_verification']['state'], 'current')

    def test_what_was_not_reviewed_is_not_applied(self):
        digest = self.plan()['plan_sha256']
        with self.assertRaisesRegex(release.Stopped, 'No stored plan'):
            self.apply('0' * 64)
        self.host['revision'] = 'b' * 40
        with self.assertRaisesRegex(release.Stopped, 'changed since the plan'):
            self.apply(digest)
        self.host['revision'] = 'a' * 40; self.host['dirty'] = ' M x'
        with self.assertRaisesRegex(release.Stopped, 'sources'):
            self.apply(digest)
        self.assertEqual(self.changes, [])
        self.host['dirty'] = ''; self.host['branch'] = 'feature'
        self.assertEqual(self.plan()['blocked'], ['erpnext_app'])

    def test_no_release_step_activates_a_writer(self):
        import inspect
        text = inspect.getsource(release.Release)
        for word in ("'activate'", 'enable-catalog', "'systemctl'", '-authorized'):
            self.assertNotIn(word, text)

    def component(self, operation, **extra):
        request = dict(interface_version=1, operation=operation, revisions=dict(RootedOps='a' * 40, MushroomProcess='a' * 40), extra=extra)
        with open(os.devnull, 'w') as quiet, patch.object(sys, 'stderr', quiet):
            return getattr(release.Component(release.Release(self.args, run=self.run_host), request), operation)()

    def test_component_operations(self):
        plan = self.component('preflight')
        self.assertTrue(plan['ok']); self.assertIn('wordpress_plugins', plan['changes']); self.assertEqual(self.changes, [])
        self.assertFalse(self.component('verify')['ok'])
        applied, verified = self.component('apply'), self.component('verify')
        self.assertTrue(verified['ok']); self.assertEqual(applied['state_digest'], verified['state_digest'])
        self.assertEqual(verified['manual_actions'][0]['component'], 'appsmith')
        count = len(self.changes); self.assertEqual(self.component('apply')['changes'], []); self.assertEqual(len(self.changes), count)
        for authorization in ({}, dict(authorized=True), dict(authorized=True, policy_sha256='x'), dict(policy_sha256='a' * 64)):
            with self.assertRaisesRegex(release.Stopped, 'explicit authorization'):
                self.component('activate', authorization=authorization)
        self.host['revision'] = 'b' * 40
        with self.assertRaisesRegex(release.Stopped, 'planned revision'):
            self.component('verify')

    @unittest.skipUnless((ROOT / 'scripts/deployment_component.py').is_file(), 'needs the deployment component interface')
    def test_the_deployment_orchestrator_accepts_the_answers(self):
        import deployment_component as contract
        def runner(argv, *, input, **_):
            request = json.loads(input)
            try:
                answer = getattr(release.Component(release.Release(self.args, run=self.run_host), request), argv[-1])()
                return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b'')
            except release.Stopped as exc:
                return SimpleNamespace(returncode=1, stdout=b'', stderr=str(exc).encode())
        adapter = contract.CliComponentAdapter(contract.ComponentDescriptor(
            component_id='commerce-c6-suite', component_version='1', owner='c6-commerce', supported_modes=contract.SUPPORTED_MODES,
            authorization_required=True), command_prefix=['commerce_release.py', '--component-interface'], runner=runner)
        ctx = contract.ExecutionContext(mode='in-place-upgrade', plan_sha256='c' * 64, target={}, deployment_dir=self.base, state_dir=self.base,
                                        revisions=dict(RootedOps='a' * 40, MushroomProcess='a' * 40))
        self.assertEqual(adapter.reconcile(ctx, None).status, 'pending')
        with open(os.devnull, 'w') as quiet, patch.object(sys, 'stderr', quiet):
            self.assertTrue(adapter.apply(ctx).to_dict()['ok'])
        receipt = dict(status='completed', state_digest=adapter.verify(ctx).to_dict()['state_digest'])
        self.assertEqual(adapter.reconcile(ctx, receipt).status, 'complete-verified')
        self.assertFalse(adapter.activate(ctx, {}).ok)


class WordPressImageTests(unittest.TestCase):
    """deploy_wordpress.sh recreates the container only with the image that is running."""
    def test_refresh_keeps_the_image(self):
        for resolved, expected in (('sha256:old', 0), ('sha256:new', 1)):
            with self.subTest(resolved), TemporaryDirectory() as tmp:
                base = Path(tmp); calls = base / 'calls'; done = base / 'done'
                (base / 'docker').write_text(f'''#!/usr/bin/env bash
printf '%s\\n' "$*" >> {calls}
case "$*" in
 *State.Running*) echo true ;;
 "inspect --format {{{{.Image}}}} wp") echo sha256:old ;;
 *compose.service*) echo dank-wordpress ;;
 *"compose.project\\"}}}}"*) echo store ;;
 *config_files*) echo {base}/compose.yml ;;
 *working_dir*) echo {base} ;;
 *"json .Mounts"*) python3 -c 'import json; print(json.dumps([dict(Type="bind", RW=False, Source="{ROOT}/wordpress/dank-mu-plugins/" + n, Destination="/var/www/html/wp-content/mu-plugins/" + n) for n in ("rootedops-customer-webhook.php", "rootedops-fulfillment.php", "rootedops-ecwid-history.php", "rootedops-shipping-default.php", "rootedops-jurisdiction.php")]))' ;;
 *"config --format json"*) echo '{{"services":{{"dank-wordpress":{{"image":"wp:reviewed"}}}}}}' ;;
 "image inspect"*) echo {resolved} ;;
 *" up "*) touch {done} ;;
 *sha256sum*) if [[ -e {done} ]]; then sha256sum "{ROOT}/wordpress/dank-mu-plugins/${{@: -1}}" 2>/dev/null || sha256sum "{ROOT}/wordpress/dank-mu-plugins/$(basename "${{@: -1}}")"; else echo "stale  x"; fi ;;
esac
''')
                (base / 'docker').chmod(0o755); (base / 'compose.yml').write_text('services: {}\n')
                (base / 'sleep').write_text('#!/bin/sh\n'); (base / 'sleep').chmod(0o755)
                result = subprocess.run(['bash', str(ROOT / 'scripts/deploy_wordpress.sh'), '--container', 'wp', '--skip-http', '--env-file', str(base / 'none')],
                                        env=dict(os.environ, PATH=f'{base}:' + os.environ['PATH'], DANK_WP_DOCKER_DIRECT='1'), text=True, capture_output=True)
                self.assertEqual(result.returncode, expected, result.stdout[-800:] + result.stderr[-800:])
                recreated = [c for c in calls.read_text().splitlines() if ' up ' in c]
                self.assertEqual(len(recreated), 1 - expected)
                if recreated:
                    self.assertIn('--no-deps --pull never dank-wordpress', recreated[0]); self.assertIn('IMAGE_UNCHANGED', result.stdout)
                else:
                    self.assertIn('names another WordPress image', result.stderr)


class WordPressComposeFileTests(unittest.TestCase):
    """Every selected Compose file is checked with the Docker privilege before any change."""
    def test_root_only_override_is_present_and_missing_or_empty_is_refused(self):
        for case, expected in (('root-only', 'would recreate only dank-wordpress'), ('missing', 'missing or empty'),
                               ('empty', 'missing or empty')):
            with self.subTest(case), TemporaryDirectory() as tmp:
                base = Path(tmp); private = base / 'private'; private.mkdir()
                override = private / 'override.yml'
                if case != 'missing':
                    override.write_text('' if case == 'empty' else 'services: {}\n')
                (base / 'compose.yml').write_text('services: {}\n')
                private.chmod(0)  # only the privileged stub below can look inside
                self.addCleanup(lambda path=private: path.exists() and path.chmod(0o700))
                (base / 'docker').write_text(f"""#!/usr/bin/env bash
case "$*" in
 *State.Running*) echo true ;;
 *compose.project.config_files*|*config_files*) echo {base}/compose.yml,{override} ;;
 *working_dir*) echo {base} ;;
 *"compose.project\\"}}}}"*) echo store ;;
 *"config --format json"*) echo '{{"services":{{"dank-wordpress":{{"image":"wp:reviewed"}}}}}}' ;;
 *"json .Mounts"*) echo '[]' ;;
esac
""")
                (base / 'sudo').write_text(f"""#!/usr/bin/env bash
if [[ "$1" == test ]]; then chmod 700 {private}; "$@"; result=$?; chmod 000 {private}; exit $result; fi
exec "$@"
""")
                for name in ('docker', 'sudo'):
                    (base / name).chmod(0o755)
                env = {k: v for k, v in os.environ.items() if k != 'DANK_WP_DOCKER_DIRECT'}
                env['PATH'] = f'{base}:' + env['PATH']
                result = subprocess.run(['bash', str(ROOT / 'scripts/deploy_wordpress.sh'), '--container', 'wp', '--dry-run',
                                         '--skip-http', '--env-file', str(base / 'none')], env=env, text=True, capture_output=True)
                private.chmod(0o700)
                self.assertEqual(result.returncode, 1)
                self.assertIn(expected, result.stderr, result.stdout[-600:])
                if case != 'root-only':
                    self.assertNotIn('[2/5]', result.stdout)


if __name__ == '__main__':
    unittest.main()
