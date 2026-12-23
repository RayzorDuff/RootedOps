#!/usr/bin/env python3
"""Install or upgrade the commerce release: plan, review, apply, verify.

``plan``    compares this checkout and MushroomProcess's with the host. Changes nothing.
``apply``   needs the plan's SHA-256. Runs the pending steps in order through their maintained scripts, keeps private
            backups first and stops at the first failure. Repeating it continues where it stopped.
``verify``  repeats every check and reports the writers.

A step without its container or settings is reported as ``unconfigured`` and skipped, so a clean installation needs no
external credential. No step authorizes, starts or enables a writer: scheduled work that was running before the
upgrade continues, everything else stays off until it is activated separately. Run as the deployment user, who has sudo.

With ``--component-interface`` the same steps answer the version 1 deployment component protocol of the host recovery
orchestrator: JSON on standard input and output, with the operation as the last argument.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'integrations/commerce')]
import commerce_credentials as credentials  # noqa: E402
import deploy_commerce_release_b as deploy  # noqa: E402
from commerce_order_worker_env import ROLES, dotenv_dsn  # noqa: E402

# Container and database names, not secrets. A profile file replaces single values; null leaves a part unmanaged.
PROFILE = dict(mp_container='mushroomprocess-bridge-postgres', mp_database='mushroomprocess_bridge', mp_owner='',
               mp_shipping_worker_login='reviewed_direct_login',
               erp_backend='erpnext-backend', erp_site='erp.danks.store', wordpress_container='dank-store-test-dank-wordpress-1',
               wordpress_url='https://dankmushrooms.net/', inbox_container='rootedops-customer-pilot-db', inbox_database='commerce_test',
               receiver_config='/etc/rootedops/commerce-order-operator.json', n8n_container='n8n', isolated_target='', mp_host='')
APP = 'erpnext/apps/rootedops_commerce'
BENCH = '/home/frappe/frappe-bench/apps/rootedops_commerce'
GRANTS = "has_function_privilege('{role}', 'public.mp_commerce_record_completion(jsonb)', 'EXECUTE')"
FENCED = ('rootedops-order-admission', 'rootedops-stock-publisher', 'rootedops-commerce-notifications', 'rootedops-woo-scheduler',
          'rootedops-catalog-tax', 'rootedops-postage-reconciliation')
FENCED_SOCKETS = ('rootedops-catalog-requests.socket', 'rootedops-catalog-metadata.socket')
FENCED_CATALOG_WORKFLOWS = ('RoCatRequests001', 'RoCatMetadata001', 'RoCatOutcomes001')
REQUIRED_INTERNAL_STEPS = {
    'mushroomprocess_migrations': 'mp_container',
    'erpnext_app': 'erp_backend',
    'wordpress_plugins': 'wordpress_container',
    'n8n_workflows': 'n8n_container',
}
INTENTIONALLY_DISABLED_EXTERNAL_STEPS = ('internal_credentials', 'stock_identity', 'completion_grants', 'host_services')
FRESH_BOOTSTRAP_PREREQ_STEPS = frozenset(REQUIRED_INTERNAL_STEPS)
DONE = ('current', 'unconfigured', 'manual')


def profile_sha256(profile):
    return hashlib.sha256(json.dumps(profile, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class Stopped(RuntimeError):
    """A named reason that is safe to print."""


def done(state, **detail):
    return dict(state=state, **detail)


class Release:
    def __init__(self, args, run=subprocess.run):
        self.args, self.run, self.log = args, run, None
        profile = json.loads(args.profile.read_text()) if args.profile else {}
        if set(profile) - set(PROFILE):
            raise Stopped('Unknown profile settings: ' + ', '.join(sorted(set(profile) - set(PROFILE))))
        self.profile = dict(PROFILE, **profile)
        self.python = str(args.python or args.repo / '.commerce-venv/bin/python')
        self.steps = [('sources', self.sources, None), ('runtime', self.runtime, None),
                      ('internal_credentials', self.internal, self.apply_internal),
                      ('mushroomprocess_migrations', self.migrations, self.apply_migrations),
                      ('stock_publisher_identity', self.stock_identity, self.apply_stock_identity),
                      ('completion_grants', self.completion_grants, self.apply_completion_grants),
                      ('erpnext_app', self.erpnext, self.apply_erpnext), ('wordpress_plugins', self.wordpress, self.apply_wordpress),
                      ('host_services', self.services, self.apply_services), ('n8n_workflows', self.n8n, self.apply_n8n),
                      ('appsmith', self.appsmith, None)]

    # --- helpers
    def call(self, argv, **options):
        """Child output may contain host details. It goes to the private log, never to the terminal."""
        result = self.run([str(a) for a in argv], text=True, capture_output=True, cwd=str(self.args.repo), **options)
        if self.log:
            with self.log.open('a') as handle:
                handle.write(f'$ {Path(str(argv[0])).name} (exit {result.returncode})\n{result.stdout}{result.stderr}\n')
        return result

    def running(self, container):
        return bool(container) and self.call(['sudo', 'docker', 'inspect', '--format', '{{.State.Running}}', container]).stdout.strip() == 'true'

    def env(self):
        return credentials.settings(credentials.read(self.args.dotenv)[0]) if self.args.dotenv.is_file() else {}

    def git(self, repo, *argv):
        result = self.call(['git', '--no-optional-locks', '-C', repo, *argv])  # never rewrites the owner's index
        if result.returncode:
            raise Stopped(f'{repo} is not a usable Git checkout')
        return result.stdout.strip()

    def absent(self, container, what):
        return done('unconfigured', reason=f'{what} is not running on this host' if container else f'The host profile leaves {what} unmanaged')

    def psql(self, sql, *options, stdin=None):
        result = self.call(['sudo', 'docker', 'exec', '-i', self.profile['mp_container'], 'sh', '-c',
                            'o="${2:-${POSTGRES_USER:-postgres}}"; d="$1"; shift 2; exec psql -X -At -v ON_ERROR_STOP=1 -U "$o" -d "$d" "$@"', '_',
                            self.profile['mp_database'], self.profile['mp_owner'], *options], input=sql if stdin is None else stdin)
        if result.returncode:
            raise Stopped('MushroomProcess PostgreSQL refused a statement')
        return result.stdout.strip()

    def must(self, argv, reason, **options):
        result = self.call(argv, **options)
        if result.returncode:
            named = re.search(r'"blockers": \[([^\]]*)\]', result.stdout + result.stderr)
            names = re.findall(r'"([A-Za-z0-9_.:@=,-]+)"', named[1]) if named else []
            if names:
                reason += ' (' + ', '.join(sorted(set(names))) + ')'
            raise Stopped(reason)
        return result

    # --- checks and their steps
    def sources(self):
        found = {}
        for name, repo in (('rootedops', self.args.repo), ('mushroomprocess', self.args.mp_repo)):
            found[name] = dict(revision=self.git(repo, 'rev-parse', 'HEAD'), branch=self.git(repo, 'branch', '--show-current') or 'detached')
            if self.git(repo, 'status', '--porcelain', '--untracked-files=no'):
                return done('blocked', reason=f'{name} has local changes to tracked files; keep or commit them first', **found)
        return done('current', **found)

    def runtime(self):
        found = deploy.check_venv_psycopg(Path(self.python).parent.parent)
        return done('current', psycopg=found['version']) if found['ok'] else done('blocked', reason='The commerce virtual environment is missing or has no psycopg')

    def internal(self):
        if not self.args.dotenv.is_file():
            return done('unconfigured', reason='No private .env')
        report = credentials.check(credentials.read(self.args.dotenv)[0], sorted(ROLES))
        # Only when nothing issued elsewhere is missing too: otherwise the integration stays off anyway.
        names = sorted({n for r in report.values() if r['missing'] and r['missing'] == r['can_generate'] for n in r['missing']})
        off = sorted(role for role, r in report.items() if set(r['missing']) - set(r['can_generate']))
        return done('pending' if names else 'current', generate=names, roles_without_settings=off)

    def apply_internal(self):
        self.keep_env()
        credentials.store(self.args.dotenv, self.internal()['generate'])

    def migration_command(self, *extra):
        owner = ['--user', self.profile['mp_owner']] if self.profile['mp_owner'] else []
        return ['bash', self.args.mp_repo / 'scripts/deploy_latest_migrations.sh', '--container', self.profile['mp_container'],
                '--database', self.profile['mp_database'], *owner, '--reviewed-direct-login', self.profile['mp_shipping_worker_login'], *extra]

    def migrations(self):
        if not self.running(self.profile['mp_container']):
            return self.absent(self.profile['mp_container'], 'MushroomProcess PostgreSQL')
        result = self.call(self.migration_command('--dry-run'))
        count = re.search(r'DEPLOY_LATEST_MIGRATIONS_PLAN_OK: pending_first=(\d+)', result.stdout)
        if result.returncode or not count:
            # On a fresh empty DB awaiting baseline mp-init, report unconfigured rather than blocked.
            try:
                if self.psql("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'") == '0':
                    return done('unconfigured', reason='MushroomProcess schema is empty; awaiting baseline initialization')
            except Stopped:
                pass
            return done('blocked', reason='The MushroomProcess migration plan failed; run it with --dry-run to see why')
        # The role checks run after the migrations. If they failed, an unchanged schema is not a finished step.
        unchecked = bool(self.state().get('migration_roles_unchecked'))
        return done('pending' if int(count[1]) or unchecked else 'current', pending=int(count[1]),
                    **(dict(role_check='failed or interrupted; it runs again') if unchecked else {}))

    def apply_migrations(self):
        dump = self.evidence / 'mushroomprocess.dump'
        if not dump.exists():
            partial = dump.with_suffix('.partial')
            owner = 'o="${2:-${POSTGRES_USER:-postgres}}"; '
            partial.touch(mode=0o600)
            with partial.open('wb') as handle:
                result = self.run(['sudo', 'docker', 'exec', self.profile['mp_container'], 'sh', '-c', owner + 'exec pg_dump -Fc -U "$o" -d "$1"', '_',
                                   self.profile['mp_database'], self.profile['mp_owner']], stdout=handle, stderr=subprocess.DEVNULL)
            with partial.open('rb') as handle:
                listed = self.run(['sudo', 'docker', 'exec', '-i', self.profile['mp_container'], 'pg_restore', '--list'], stdin=handle,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if result.returncode or listed.returncode or not partial.stat().st_size:
                raise Stopped('The MushroomProcess backup could not be verified; no migration was applied')
            partial.rename(dump)
        self.save_state(migration_roles_unchecked=True)
        self.must(self.migration_command(), 'A MushroomProcess migration or role check failed')
        self.save_state(migration_roles_unchecked=False)

    def identity_command(self, action):
        extra = [x for name, option in (('isolated_target', '--isolated-target'), ('mp_owner', '--owner'), ('mp_host', '--host'))
                 if self.profile[name] for x in (option, self.profile[name])]
        return ['sudo', self.python, '-B', self.args.repo / 'scripts/provision_stock_publisher.py', action, '--dotenv', self.args.dotenv,
                '--mp-repo', self.args.mp_repo, '--container', self.profile['mp_container'], *extra]

    def stock_identity(self):
        found = self.env()
        if not self.running(self.profile['mp_container']) or not (
                self.profile['mp_host'] or credentials.usable(found.get('COMMERCE_LIVE_MP_DSN')) or credentials.usable(found.get('COMMERCE_STOCK_MP_DSN'))):
            return done('unconfigured', reason='No address of MushroomProcess for host services is set')
        try:
            report = json.loads(self.call(self.identity_command('check')).stdout)
        except ValueError:
            return done('blocked', reason='The stock publisher identity could not be checked')
        return done('current' if report['ready'] else 'pending', login=report['credential']['login'], problems=report['problems'])

    def apply_stock_identity(self):
        self.keep_env()
        result = self.call(self.identity_command('provision'))
        if result.returncode:
            last = (result.stderr.strip().splitlines() or [''])[-1]
            raise Stopped(last if last.startswith('Refused: ') else 'The stock publisher identity was not provisioned')

    def notifications_role(self):
        found = self.env()
        value = next((found[n] for n in ('COMMERCE_NOTIFICATIONS_MP_DSN', 'COMMERCE_LIVE_MP_DSN') if credentials.usable(found.get(n))), None)
        match = re.search(r"\buser='?([a-z_][a-z0-9_]{0,62})'?(?:\s|$)", dotenv_dsn(value)) if value else None
        return match[1] if match else None

    def completion_grants(self):
        role = self.notifications_role()
        if not role or not self.running(self.profile['mp_container']):
            return done('unconfigured', reason='No notifications login is set')
        granted = self.psql(f"SELECT CASE WHEN to_regprocedure('public.mp_commerce_record_completion(jsonb)') IS NULL OR NOT EXISTS "
                            f"(SELECT FROM pg_roles WHERE rolname = '{role}') THEN 'missing' ELSE {GRANTS.format(role=role)}::text END")
        return done('current' if granted == 'true' else 'pending', login=role)

    def apply_completion_grants(self):
        self.psql((self.args.mp_repo / 'schema/pgsql/ops/commerce_completion_grants.sql').read_text(), '-v', 'notifications_role=' + self.notifications_role())

    def differing(self, command):
        """Tracked app files whose content differs in a container or image."""
        files = [f for f in self.git(self.args.repo, 'ls-files', APP).splitlines() if f]
        expected = {f[len(APP) + 1:]: hashlib.sha256((self.args.repo / f).read_bytes()).hexdigest() for f in files}
        result = self.call([*command, '-c', f'cd {BENCH} 2>/dev/null && xargs -d "\\n" sha256sum 2>/dev/null; true'], input='\n'.join(expected))
        actual = {line[66:]: line[:64] for line in result.stdout.splitlines() if len(line) > 66}
        return sorted(f for f, digest in expected.items() if actual.get(f) != digest)

    def erpnext(self):
        backend = self.profile['erp_backend']
        if not self.running(backend):
            return self.absent(backend, 'ERPNext')
        changed = self.differing(['sudo', 'docker', 'exec', '-i', backend, 'sh'])
        image = self.call(['sudo', 'docker', 'inspect', '--format', '{{.Image}}', backend]).stdout.strip()
        in_image = self.differing(['sudo', 'docker', 'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--entrypoint', 'sh', image])
        detail = dict(changed_files=len(changed), image_files_differ=len(in_image))
        if in_image:
            detail['image_note'] = ('The running app is not in the persistent image. Build and promote a reviewed candidate '
                                    '(scripts/erpnext_image_candidate.sh, scripts/erpnext_promote_persistent_image.sh) before ERPNext is recreated')
        if changed and self.git(self.args.repo, 'branch', '--show-current') != 'main':
            return done('blocked', reason='ERPNext is deployed from the main branch only', **detail)
        return done('pending' if changed else 'current', **detail)

    def apply_erpnext(self):
        self.must(['bash', self.args.repo / 'erpnext/deploy.sh', self.profile['erp_site'], 'commerce'], 'The ERPNext app deployment failed')

    def wordpress_command(self, *extra):
        return ['bash', self.args.repo / 'scripts/deploy_wordpress.sh', '--container', self.profile['wordpress_container'],
                '--env-file', self.args.dotenv, '--url', self.profile['wordpress_url'], *extra]

    def wordpress(self):
        if not self.running(self.profile['wordpress_container']):
            return self.absent(self.profile['wordpress_container'], 'WordPress')
        result = self.call(self.wordpress_command('--dry-run', '--skip-http'))
        if result.returncode and 'DRY_RUN: bind-mount refresh would recreate' not in result.stderr:
            return done('blocked', reason='The WordPress preflight failed; run deploy_wordpress.sh --dry-run to see why')
        return done('pending' if result.returncode else 'current')

    def apply_wordpress(self):
        self.must(self.wordpress_command(), 'The WordPress plugin refresh failed')

    def services(self):
        if not self.args.dotenv.is_file():
            return done('unconfigured', reason='No private .env')
        root = self.args.systemd_dir
        installed = [n for n in deploy.SYSTEMD_UNITS if (root / n).is_file()]
        if not installed and self.call(['sudo', 'test', '-f', self.profile['receiver_config'] or '/nonexistent']).returncode:
            return done('unconfigured', reason='No order policy is installed; service files are not needed yet')
        source = lambda n: deploy.render_unit(self.args.repo / 'config/systemd' / n, self.args.repo, self.args.runtime_user)  # noqa: E731
        differ = [n for n in deploy.SYSTEMD_UNITS if n not in installed or (root / n).read_text() != source(n)]
        if (root / 'rootedops-order-operator.service.d/standalone.conf').is_file():
            differ = [n for n in differ if n != 'rootedops-order-operator.service']  # preserved by the installer
        revision = self.git(self.args.repo, 'rev-parse', 'HEAD')
        previous = self.state().get('host_services_revision')
        return done('current' if not differ and previous == revision else 'pending', units=differ, last_revision=previous, **self.renewals())

    def renewals(self):
        """Components that still run with an earlier credential. Renewing one needs its own reviewed activation."""
        if not self.args.dotenv.is_file() or not os.access(self.args.run_dir, os.R_OK | os.X_OK):
            return {}
        stale = deploy.scoped.stale_projections(self.args.dotenv, self.args.run_dir, deploy.project_env)
        return dict(credentials_to_renew=stale, renew_note='.env changed after these components were installed. Install and activate each one again') if stale else {}

    def service_command(self, *extra):
        return ['bash', self.args.repo / 'scripts/deploy_commerce.sh', '--dotenv', self.args.dotenv, '--python', self.python,
                '--runtime-user', self.args.runtime_user, '--inbox-container', self.profile['inbox_container'], '--inbox-db', self.profile['inbox_database'],
                '--mp-container', self.profile['mp_container'], '--mp-db', self.profile['mp_database'],
                '--receiver-config', self.profile['receiver_config'], *extra]

    def apply_services(self):
        attempt = self.evidence / ('host-services-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
        self.must(self.service_command('--backup-dir', attempt), 'The host service upgrade failed. Its log names the timers that stay stopped')
        self.save_state(host_services_revision=self.git(self.args.repo, 'rev-parse', 'HEAD'))

    def n8n_command(self, *extra):
        return ['sudo', 'python3', '-B', self.args.repo / 'scripts/install_n8n_workflows.py', '--container', self.profile['n8n_container'], *extra]

    def n8n(self):
        if not self.running(self.profile['n8n_container']):
            return self.absent(self.profile['n8n_container'], 'n8n')
        try:
            report = json.loads(self.call(self.n8n_command('plan')).stdout)
        except ValueError:
            return done('blocked', reason='The n8n workflow plan failed')
        if not report['ok']:
            return done('blocked', reason='An n8n workflow export has problems')
        changed = [w['id'] for w in report['workflows'] if w['action'] != 'unchanged']
        # An import always unpublishes. Only workflows that were published before are published again.
        again = [w['id'] for w in report['workflows'] if w['action'] == 'update' and w['published']]
        owed = [i for i in self.state().get('n8n_republish', []) if not next((w['published'] for w in report['workflows'] if w['id'] == i), True)]
        return done('pending' if changed or owed else 'current', import_unpublished=changed, publish_again=sorted(set(again + owed)),
                    published=[w['id'] for w in report['workflows'] if w['published']],
                    not_published=[w['id'] for w in report['workflows'] if not w['published']])

    def apply_n8n(self):
        again = self.n8n()['publish_again']
        self.save_state(n8n_republish=again)  # survives an interruption between import and publication
        self.must(self.n8n_command('--backup-dir', self.evidence / 'n8n', 'install'), 'The n8n workflow import failed')
        if again:
            self.must(self.n8n_command('publish', *[x for i in again for x in ('--workflow-id', i)]), 'An n8n workflow was imported but not published again')
        self.save_state(n8n_republish=[])

    def appsmith(self):
        export = self.args.mp_repo / 'appsmith/MushroomProcess.json'
        return done('manual', export=str(export), export_sha256=hashlib.sha256(export.read_bytes()).hexdigest(),
                    action='Appsmith has no supported unattended import: import this export, check the datasource bindings and deploy')

    # --- state
    def state(self):
        path = self.args.state_dir / 'state.json'
        return json.loads(path.read_text()) if path.is_file() else {}

    def save_state(self, **changes):
        deploy.atomic_write_private(self.args.state_dir / 'state.json', json.dumps(dict(self.state(), **changes), indent=2) + '\n')

    def keep_env(self):
        target = self.evidence / 'rootedops.env'
        if not target.exists():
            deploy.atomic_write_private(target, credentials.read(self.args.dotenv)[0])

    def checks(self):
        report = {}
        for name, check, _ in self.steps:
            try:
                report[name] = check()
            except Stopped as exc:
                report[name] = done('blocked', reason=str(exc))
            except (OSError, ValueError, KeyError) as exc:  # the message may quote a setting
                report[name] = done('blocked', reason='The check failed: ' + type(exc).__name__)
        return report

    def plan(self):
        report = self.checks()
        pending = [n for n, r in report.items() if r['state'] == 'pending']
        blocked = [n for n, r in report.items() if r['state'] == 'blocked']
        facts = dict(version=1, sources={k: v['revision'] for k, v in report['sources'].items() if isinstance(v, dict)}, profile=self.profile, pending=pending,
                     n8n=[report['n8n_workflows'].get(k) for k in ('import_unpublished', 'publish_again')])
        return dict(ok=not blocked, blocked=blocked, pending=pending, steps=report, writers_authorized=False, facts=facts,
                    plan_sha256=hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest())

    def store(self, report):
        folder = self.args.state_dir / report['plan_sha256'][:16]
        deploy.atomic_write_private(folder / 'plan.json', json.dumps(report, indent=2) + '\n')
        folder.chmod(0o700)

    def apply(self, digest):
        self.evidence = self.args.state_dir / digest[:16]
        stored = self.evidence / 'plan.json'
        if not stored.is_file() or json.loads(stored.read_text())['plan_sha256'] != digest:
            raise Stopped('No stored plan has this SHA-256. Run plan and review it')
        facts = json.loads(stored.read_text())['facts']
        self.log = self.evidence / 'apply.log'
        self.log.touch(mode=0o600)
        now = self.plan()
        if now['blocked'] or set(now['pending']) - set(facts['pending']):
            raise Stopped('The host changed since the plan: ' + ', '.join(now['blocked'] + sorted(set(now['pending']) - set(facts['pending']))))
        if now['facts']['sources'] != facts['sources'] or now['facts']['profile'] != facts['profile']:
            raise Stopped('A checkout or the profile changed since the plan. Plan again')
        results = {}
        for name, check, change in self.steps:
            before = check()
            if before['state'] in DONE or change is None:
                results[name] = before['state']
                continue
            print(json.dumps(dict(step=name, state='applying')), file=sys.stderr)
            try:
                change()
            except Stopped as exc:
                raise Stopped(f'{name}: {exc}. Private log: {self.log}. Correct the cause and run the same apply again') from None
            after = check()
            if after['state'] != 'current':
                raise Stopped(f'{name}: the step ended without the expected result. Private log: {self.log}')
            if self.git(self.args.repo, 'rev-parse', 'HEAD') != facts['sources']['rootedops']:
                raise Stopped(f'{name}: the checkout moved to another revision during the upgrade. Plan again')
            results[name] = 'applied'
        return dict(ok=True, steps=results, evidence=str(self.evidence), writers_authorized=False)

    def verify(self):
        report = self.checks()
        waiting = [n for n, r in report.items() if r['state'] not in DONE]
        try:
            found = json.loads(self.call(['sudo', self.python, '-B', self.args.repo / 'scripts/commerce_operating_defaults.py', 'status']).stdout)
            writers = dict(stock_writers=found['stock_writers'], one_stock_writer=found['one_stock_writer'],
                           shipment_delivery_enabled=found['shipment_delivery_enabled'],
                           components={k: {n: v[n] for n in ('authorized', 'timer', 'last_result')} for k, v in found['components'].items()})
        except (ValueError, KeyError):
            writers = None
        return dict(ok=not waiting and bool(writers) and writers['one_stock_writer'], not_current=waiting, steps=report, writers=writers)


class Component:
    """The release as one component of the coordinated deployment. The orchestrator owns the plan and its approval."""
    def __init__(self, release, request):
        self.release, self.request, self.args = release, request, release.args
        if request.get('interface_version') != 1:
            raise Stopped('Unsupported deployment component interface version')
        found = release.sources()
        for name, key in (('RootedOps', 'rootedops'), ('MushroomProcess', 'mushroomprocess')):
            wanted = (request.get('revisions') or {}).get(name)
            if found['state'] != 'current' or wanted != found[key]['revision']:
                raise Stopped(f'The {name} checkout is not at the planned revision')
        extra = request.get('extra') or {}
        expected_profile_sha = extra.get('profile_sha256')
        actual_profile_sha = profile_sha256(release.profile)
        if expected_profile_sha and expected_profile_sha != actual_profile_sha:
            raise Stopped('Host profile digest does not match the reviewed deployment plan')

    def _unit_active_state(self, unit):
        result = self.release.call(['systemctl', 'show', '--value', '-p', 'LoadState', '-p', 'ActiveState', unit])
        if result.returncode != 0:
            return None, None
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if len(lines) < 2:
            return None, None
        return lines[0], lines[1]

    def _live_writer_readback(self, plan):
        """Inspect actual live writers via commerce_operating_defaults.py, volatile markers, and n8n state."""
        active_timers, active_markers, published_workflows, stock_writers_active = [], [], [], []
        operating_defaults = None
        status_cmd = [
            'sudo', self.release.python, '-B', self.args.repo / 'scripts/commerce_operating_defaults.py', 'status',
            '--run-dir', str(self.args.run_dir), '--systemd-dir', str(self.args.systemd_dir),
        ]
        if self.args.run_dir != Path('/run/rootedops'):
            status_cmd.extend(['--config-dir', str(self.args.state_dir / 'config')])
        res = self.release.call(status_cmd)
        if res.returncode == 0:
            try:
                found = json.loads(res.stdout)
                isolated_systemd = self.args.systemd_dir != Path('/etc/systemd/system')
                stock_writers_active = [] if isolated_systemd else list(found.get('stock_writers') or [])
                comps = found.get('components') or {}
                for cname, info in sorted(comps.items()):
                    if isinstance(info, dict):
                        if not isolated_systemd and info.get('timer') in ('active', 'activating'):
                            active_timers.append(cname)
                        if info.get('authorized'):
                            active_markers.append(f'authorized:{cname}')
                            if isolated_systemd and cname == 'stock':
                                stock_writers_active.append('stock component')
                operating_defaults = dict(
                    stock_writers=stock_writers_active,
                    one_stock_writer=len(stock_writers_active) <= 1,
                    shipment_delivery_enabled=bool(found.get('shipment_delivery_enabled', False)),
                    components={k: {n: v.get(n) for n in ('authorized', 'timer', 'last_result')}
                                for k, v in comps.items() if isinstance(v, dict)},
                )
            except (ValueError, KeyError, TypeError):
                operating_defaults = None

        if self.args.run_dir.is_dir():
            try:
                for p in sorted(self.args.run_dir.iterdir()):
                    if p.is_file() and p.name.endswith('-authorized') and p.name not in active_markers:
                        active_markers.append(p.name)
            except OSError:
                pass

        n8n_step = plan['steps'].get('n8n_workflows') or {}
        if n8n_step.get('state') in ('current', 'pending'):
            published_workflows = sorted(n8n_step.get('published') or [])

        writers_enabled = bool(active_timers or active_markers or published_workflows or stock_writers_active)
        return dict(
            writers_enabled=writers_enabled,
            active_timers=sorted(active_timers),
            active_markers=sorted(active_markers),
            published_workflows=published_workflows,
            stock_writers_active=stock_writers_active,
            operating_defaults=operating_defaults,
        )

    def _classify_steps(self, plan):
        missing_internal, disabled_external, manual_pending = [], [], []
        for step_name, profile_key in REQUIRED_INTERNAL_STEPS.items():
            step = plan['steps'].get(step_name) or {}
            if step.get('state') == 'unconfigured' and self.release.profile.get(profile_key):
                missing_internal.append(step_name)
        for step_name in INTENTIONALLY_DISABLED_EXTERNAL_STEPS:
            step = plan['steps'].get(step_name) or {}
            if step.get('state') == 'unconfigured':
                disabled_external.append(step_name)
        for step_name, step in plan['steps'].items():
            if step.get('state') == 'manual':
                manual_pending.append(step_name)
        return missing_internal, disabled_external, manual_pending

    def report(self, plan, ok, status, changes=(), *, enforce_internal=False):
        states = {name: r['state'] for name, r in plan['steps'].items()}
        manual = [dict(component=n, action=r['action']) for n, r in plan['steps'].items() if r['state'] == 'manual']
        live = self._live_writer_readback(plan)
        missing_internal, disabled_external, manual_pending = self._classify_steps(plan)
        mode = self.request.get('mode') or ''

        errors = []
        if plan['blocked']:
            errors.append('; '.join(f"{n}: {plan['steps'][n].get('reason', 'blocked')}" for n in plan['blocked']))
        if enforce_internal and missing_internal:
            ok = False
            status = 'missing_required_internal'
            errors.append('Required internal components are missing/not running: ' + ', '.join(missing_internal))
        if len(live['stock_writers_active']) > 1:
            ok = False
            status = 'dual_stock_writer_detected'
            errors.append('Multiple stock publishers active: ' + ', '.join(live['stock_writers_active']))
        if mode in ('fresh-install', 'full-data-recovery') and live['stock_writers_active']:
            ok = False
            status = 'unexpected_active_stock_writer'
            errors.append('Isolated target must have zero active stock publishers: ' + ', '.join(live['stock_writers_active']))

        p_sha = profile_sha256(self.release.profile)
        digest = hashlib.sha256(json.dumps([
            plan['facts']['sources'],
            p_sha,
            states,
            live['active_timers'],
            live['active_markers'],
            live['published_workflows'],
        ], sort_keys=True).encode()).hexdigest()

        readback = dict(
            steps=states,
            profile_sha256=p_sha,
            writers_enabled=live['writers_enabled'],
            writers_live=live,
            missing_required_internal=missing_internal,
            intentionally_disabled_external=disabled_external,
            manual_acceptance_pending=manual_pending,
            appsmith_browser_acceptance_required='appsmith' in manual_pending,
            full_acceptance_complete=False,
        )
        evidence = dict(
            inner_plan_sha256=plan['plan_sha256'],
            profile_sha256=p_sha,
            sources=plan['facts']['sources'],
            pending=list(plan['pending']),
            unconfigured=sorted(n for n, r in plan['steps'].items() if r['state'] == 'unconfigured'),
        )
        err_msg = None
        if not ok:
            err_msg = '; '.join(errors) if errors else ('Steps are pending: ' + ', '.join(plan['pending']))
        return dict(ok=ok, status=status, state_digest=digest, changes=list(changes), readback=readback,
                    manual_actions=manual, evidence=evidence, next_action='', error=err_msg)

    def preflight(self):
        plan = self.release.plan()
        return self.report(plan, plan['ok'], 'planned' if plan['pending'] else 'unchanged', plan['pending'], enforce_internal=False)

    def apply(self):
        extra = self.request.get('extra') or {}
        reviewed = extra.get('reviewed_preflight')
        if extra.get('require_reviewed_plan') and not isinstance(reviewed, dict):
            raise Stopped('Component apply requires reviewed_preflight bound to the outer deployment plan')

        now_plan = self.release.plan()
        if not now_plan['ok']:
            return self.report(now_plan, False, 'blocked')

        if isinstance(reviewed, dict):
            actual_p_sha = profile_sha256(self.release.profile)
            if reviewed.get('profile_sha256') != actual_p_sha:
                raise Stopped('Host profile drifted from the reviewed outer deployment plan; re-plan before applying')
            if reviewed.get('sources') and reviewed.get('sources') != now_plan['facts']['sources']:
                raise Stopped('Source revisions drifted from the reviewed outer deployment plan; re-plan before applying')
            reviewed_pending = set(reviewed.get('pending') or [])
            reviewed_unconfigured = set(reviewed.get('unconfigured') or [])
            new_pending = sorted(set(now_plan['pending']) - reviewed_pending)
            if new_pending:
                mode = self.request.get('mode') or ''
                if mode == 'fresh-install':
                    disallowed = [s for s in new_pending if s not in FRESH_BOOTSTRAP_PREREQ_STEPS or s not in reviewed_unconfigured]
                    if disallowed:
                        raise Stopped('Unreviewed pending operations appeared since plan: ' + ', '.join(disallowed))
                else:
                    raise Stopped('Unreviewed pending operations appeared since plan: ' + ', '.join(new_pending))

        # Bind stored inner plan to the outer orchestrator plan_sha256 before applying.
        bound_plan = dict(now_plan, outer_plan_sha256=self.request.get('plan_sha256'))
        self.release.store(bound_plan)
        self.release.apply(now_plan['plan_sha256'])
        after_plan = self.release.plan()
        enforce_internal = bool(extra.get('require_internal_components'))
        return self.report(after_plan, after_plan['ok'] and not after_plan['pending'],
                           'applied' if now_plan['pending'] else 'unchanged', now_plan['pending'],
                           enforce_internal=enforce_internal)

    def verify(self):
        extra = self.request.get('extra') or {}
        plan = self.release.plan()
        ok = plan['ok'] and not plan['pending']
        enforce_internal = bool(extra.get('require_internal_components'))
        return self.report(plan, ok, 'verified' if ok else 'pending', enforce_internal=enforce_internal)

    def deploy(self, *extra):
        self.release.must(['sudo', 'python3', '-B', self.args.repo / 'scripts/deploy_commerce_release_b.py', *extra],
                          f'deploy_commerce_release_b.py {extra[0]} was refused; run it directly to see why')

    def activate(self):
        """Only the scoped stock publisher on a host without a previous one; a populated host uses the cutover."""
        extra = self.request.get('extra') or {}
        authorization = extra.get('authorization') or {}
        digest = authorization.get('policy_sha256', '')
        if authorization.get('authorized') is not True or not re.fullmatch('[0-9a-f]{64}', digest):
            raise Stopped('Activation needs an explicit authorization and the reviewed policy SHA-256')
        mode = self.request.get('mode') or ''
        if mode in ('fresh-install', 'full-data-recovery'):
            if not authorization.get('allow_isolated_policy_activation') or not self.release.profile.get('isolated_target'):
                raise Stopped('Refusing production stock publisher activation on an isolated fresh/recovery target')
        self.deploy('install', '--components', 'stock', '--roles', 'stock', '--dotenv', str(self.args.dotenv))
        self.deploy('activate', '--component', 'stock', '--config', '/etc/rootedops/commerce-stock.json', '--confirm-policy-sha256', digest)
        self.release.must(['sudo', 'systemctl', 'start', 'rootedops-stock-publisher.timer'], 'The stock publisher timer did not start')
        return dict(ok=True, status='activated', readback=dict(component='stock', policy_sha256=digest, profile_sha256=profile_sha256(self.release.profile)))

    def rollback_or_fence(self):
        extra = self.request.get('extra') or {}
        drain_timeout = float(extra.get('drain_timeout_seconds', 30))
        isolated_systemd = self.args.systemd_dir != Path('/etc/systemd/system')
        if not isolated_systemd:
            self.deploy('rollback', '--component', 'all')
        elif self.args.run_dir.is_dir():
            for p in list(self.args.run_dir.iterdir()):
                if p.is_file() and p.name.endswith('-authorized'):
                    p.unlink(missing_ok=True)

        stopped_units = []
        uncertain = []
        if not isolated_systemd:
            for base in (*FENCED, 'dank-woo-stock'):
                unit = base + '.timer'
                load_s, active_s = self._unit_active_state(unit)
                if load_s is None:
                    uncertain.append(unit)
                elif load_s == 'loaded':
                    self.release.must(['sudo', 'systemctl', 'stop', unit], f'{unit} did not stop')
                    stopped_units.append(unit)
            for sock in FENCED_SOCKETS:
                load_s, active_s = self._unit_active_state(sock)
                if load_s is None:
                    uncertain.append(sock)
                elif load_s == 'loaded':
                    self.release.must(['sudo', 'systemctl', 'stop', sock], f'{sock} did not stop')
                    stopped_units.append(sock)

        # Fence n8n catalog workflow publication when n8n is configured and running.
        n8n_fenced = False
        if self.release.running(self.release.profile['n8n_container']):
            self.release.must(
                self.release.n8n_command('unpublish', *[x for wid in FENCED_CATALOG_WORKFLOWS for x in ('--workflow-id', wid)]),
                'Failed to unpublish catalog n8n workflows during fence',
            )
            n8n_fenced = True

        # Wait for running service executions and socket-activated instances to drain quiescently.
        deadline = time.monotonic() + max(0.0, drain_timeout)
        still_active = []
        systemd_available = (not isolated_systemd) and len(uncertain) < len(FENCED) + 1 + len(FENCED_SOCKETS)
        if systemd_available:
            while True:
                still_active = []
                for base in (*FENCED, 'dank-woo-stock'):
                    svc = base + '.service'
                    load_s, active_s = self._unit_active_state(svc)
                    if load_s == 'loaded' and active_s not in ('inactive', 'failed', 'dead'):
                        still_active.append(f'{svc}:{active_s}')
                inst_res = self.release.call([
                    'systemctl', 'list-units', '--plain', '--no-legend', '--all',
                    '--state=active,activating,deactivating', 'rootedops-catalog-*@.service',
                ])
                if inst_res.returncode == 0:
                    for line in inst_res.stdout.splitlines():
                        if line.strip():
                            still_active.append(line.split()[0])
                if not still_active or time.monotonic() >= deadline:
                    break
                time.sleep(0.5)

        if still_active:
            return dict(
                ok=False,
                status='drain_timeout',
                readback=dict(stopped_units=stopped_units, still_active=still_active, n8n_fenced=n8n_fenced),
                error='Writers did not drain quiescently before timeout: ' + ', '.join(still_active),
                next_action='Inspect running writer processes and confirm quiescence before backup, schema change, or recovery.',
            )
        if extra.get('require_systemd_quiescence') and not systemd_available:
            return dict(
                ok=False,
                status='quiescence_uncertain',
                readback=dict(stopped_units=stopped_units, uncertain=uncertain, n8n_fenced=n8n_fenced),
                error='Cannot prove systemd writer quiescence: systemctl inspection unavailable',
                next_action='Verify systemd writer units are stopped manually before proceeding.',
            )
        return dict(
            ok=True,
            status='fenced',
            readback=dict(stopped_units=stopped_units, still_active=[], n8n_fenced=n8n_fenced, drained=True),
            next_action='All fenced timers, sockets, workflows, and writer services verified quiescent.',
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('plan', 'apply', 'verify', 'preflight', 'activate', 'rollback_or_fence'),
                        help='plan, apply or verify. The others belong to --component-interface')
    parser.add_argument('--component-interface', action='store_true', help='Answer the deployment component protocol on standard input')
    parser.add_argument('--confirm-plan-sha256', help='apply: the SHA-256 of the reviewed plan')
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--mp-repo', type=Path, default=ROOT.parent / 'mushroomprocess')
    parser.add_argument('--dotenv', type=Path)
    parser.add_argument('--python', type=Path, help='Commerce virtual environment (default: <repo>/.commerce-venv)')
    parser.add_argument('--profile', type=Path, help='JSON file with container and database names of another host')
    parser.add_argument('--state-dir', type=Path, default=Path.home() / 'private-backups/commerce-release')
    parser.add_argument('--systemd-dir', type=Path, default=Path('/etc/systemd/system'))
    parser.add_argument('--run-dir', type=Path, default=Path('/run/rootedops'))
    parser.add_argument('--runtime-user', default=os.environ.get('USER') or deploy.PRODUCTION_USER)
    args = parser.parse_args()
    args.dotenv = args.dotenv or args.repo / '.env'
    os.umask(0o077)
    release = Release(args)
    if not args.component_interface and args.command not in ('plan', 'apply', 'verify'):
        parser.error('This operation belongs to --component-interface')
    if args.command == 'verify' and not args.component_interface:
        report = release.verify()
    else:
        args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if args.state_dir.stat().st_mode & 0o077:
            raise Stopped('The state directory must be private')
        with (args.state_dir / 'lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Stopped('Another release run is active') from None
            if args.component_interface:
                if args.command == 'plan':
                    parser.error('plan is not a component operation')
                report = getattr(Component(release, json.load(sys.stdin)), args.command)()
                print(json.dumps(report))
                return  # ok is part of the answer; a failure to answer is a nonzero exit
            if args.command == 'plan':
                report = release.plan()
                if report['ok']:
                    release.store(report)
            else:
                if not args.confirm_plan_sha256:
                    parser.error('--confirm-plan-sha256 is required')
                report = release.apply(args.confirm_plan_sha256)
    print(json.dumps(report, indent=2))
    sys.exit(0 if report['ok'] else 1)


if __name__ == '__main__':
    try:
        main()
    except (Stopped, ValueError) as exc:
        sys.exit(f'Stopped: {exc}')
