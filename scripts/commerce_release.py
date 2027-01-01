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
FENCED_SOCKETS = ('rootedops-catalog-requests.socket', 'rootedops-catalog-metadata.socket', 'rootedops-tax-metadata.socket')
FENCED_CATALOG_WORKFLOWS = ('RoCatRequests001', 'RoCatMetadata001', 'RoTaxMeta0000001', 'RoCatOutcomes001')
REQUIRED_INTERNAL_STEPS = {
    'mushroomprocess_migrations': 'mp_container',
    'mushroomprocess_role_verification': 'mp_container',
    'erpnext_app': 'erp_backend',
    'wordpress_plugins': 'wordpress_container',
    'n8n_workflows': 'n8n_container',
}
INTENTIONALLY_DISABLED_EXTERNAL_STEPS = ('internal_credentials', 'stock_publisher_identity', 'completion_grants', 'host_services', 'reboot_recovery')
FRESH_BOOTSTRAP_PREREQ_STEPS = frozenset(REQUIRED_INTERNAL_STEPS)
BROWSER_ACCEPTANCE_CHECKS = (
    'appsmith_double_import_verified',
    'product_mapping_verified',
    'erp_tax_classification_verified',
    'publish_and_activate_verified',
)
ERP_ACCESS = """import json, sys, urllib.error, urllib.request
request = urllib.request.Request('http://127.0.0.1:8000/api/method/rootedops_commerce.worker_access.check', data=b'{}', method='POST', headers={
    'Host': sys.argv[1], 'Authorization': sys.stdin.read().strip(), 'Content-Type': 'application/json', 'Accept': 'application/json'})
try:
    print(json.dumps(json.load(urllib.request.urlopen(request, timeout=30))['message']))
except urllib.error.HTTPError as error:
    print(json.dumps(dict(ready=False, http_status=error.code)))
"""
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
                      ('mushroomprocess_role_verification', self.migration_roles, self.apply_migration_roles),
                      ('completion_grants', self.completion_grants, self.apply_completion_grants),
                      ('erpnext_app', self.erpnext, self.apply_erpnext),
                      ('erp_order_identity', self.erp_identity, None), ('wordpress_plugins', self.wordpress, self.apply_wordpress),
                      ('host_services', self.services, self.apply_services), ('reboot_recovery', self.reboot, None),
                      ('n8n_workflows', self.n8n, self.apply_n8n), ('appsmith', self.appsmith, None)]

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
        pending_first = int(count[1])
        return done(
            'pending' if pending_first else 'current',
            pending_first=pending_first,
            has_pending_migrations=bool(pending_first),
            pending_note='First pending prerequisite count; additional dependent migrations may follow',
        )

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
        # Mark mandatory final role verification as pending BEFORE applying schema changes so
        # stock_publisher_identity reconciles grants after migration 104, and mandatory 066/074/104
        # verification runs right after without ever being skipped on resume.
        self.save_state(migration_roles_unchecked=True)
        self.must(self.migration_command('--skip-verify', '--backup-evidence', dump,
                                         '--maintenance-reference', f'commerce_release:{self.evidence.name}'),
                  'A MushroomProcess schema migration failed')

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
        self.save_state(migration_roles_unchecked=True)
        result = self.call(self.identity_command('provision'))
        if result.returncode:
            last = (result.stderr.strip().splitlines() or [''])[-1]
            raise Stopped(last if last.startswith('Refused: ') else 'The stock publisher identity was not provisioned')

    def migration_roles(self):
        if not self.running(self.profile['mp_container']):
            return self.absent(self.profile['mp_container'], 'MushroomProcess PostgreSQL')
        mig = self.migrations()
        if mig['state'] == 'unconfigured':
            return done('unconfigured', reason=mig.get('reason', 'MushroomProcess schema is not initialized'))
        if mig['state'] == 'blocked':
            return done('blocked', reason=mig.get('reason', 'MushroomProcess migration plan is blocked'))
        unchecked = bool(self.state().get('migration_roles_unchecked'))
        stock = self.stock_identity()
        if unchecked:
            return done('pending', role_check='failed or interrupted; mandatory final 066/074/104 role verification required')
        if mig['state'] == 'pending' or stock['state'] == 'pending':
            return done('pending', role_check='scheduled after schema migrations and stock-publisher identity reconciliation')
        return done('current', role_check='verified')

    def apply_migration_roles(self):
        mig = self.migrations()
        if mig['state'] != 'current':
            raise Stopped('Cannot run final role verification while schema migrations remain pending or blocked')
        self.must(self.migration_command(), 'Final MushroomProcess shipping, catalog, and stock-publisher role check failed')
        self.save_state(migration_roles_unchecked=False)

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
        tag = (self.env().get('ERPNEXT_IMAGE_TAG') or 'version-16').strip('\'"')
        persistent = self.call(['sudo', 'docker', 'image', 'inspect', '--format', '{{.Id}}', f'rootedops-erpnext:{tag}']).stdout.strip()
        running = self.call(['sudo', 'docker', 'inspect', '--format', '{{.Image}}', backend]).stdout.strip()
        in_image = self.differing(['sudo', 'docker', 'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--entrypoint', 'sh',
                                   persistent or running])
        detail = dict(changed_files=len(changed), image_files_differ=len(in_image), persistent_image=persistent)
        if in_image:
            # A deployment never copies sources around the image, so the image comes first.
            return done('blocked', reason='The persistent ERPNext image does not contain this revision. Build and promote a '
                        'reviewed candidate (scripts/erpnext_image_candidate.sh, scripts/erpnext_promote_persistent_image.sh), '
                        'then plan again', **detail)
        state = 'pending' if changed or running != persistent else 'current'
        if state == 'pending' and self.git(self.args.repo, 'branch', '--show-current') != 'main':
            return done('blocked', reason='ERPNext is deployed from the main branch only', **detail)
        return done(state, **detail)

    def apply_erpnext(self):
        head = self.git(self.args.repo, 'rev-parse', 'HEAD')
        self.must(['bash', self.args.repo / 'erpnext/deploy.sh', self.profile['erp_site'], 'commerce', '--revision', head],
                  'The ERPNext app deployment failed')

    def erp_identity(self):
        """Can the order worker's own key still post a paid order? Read only. An ERPNext upgrade can change what it needs."""
        backend, env = self.profile['erp_backend'], self.env()
        if not self.running(backend):
            return self.absent(backend, 'ERPNext')
        key = (env.get('COMMERCE_ORDER_ERP_AUTHORIZATION') or env.get('ERP_AUTHORIZATION') or '').strip('\'"')
        if not key:
            return done('unconfigured', reason='No ERPNext key for the order worker')
        # Asked inside the container, so that a recovery target never reaches another host. The key goes through stdin.
        result = self.call(['sudo', 'docker', 'exec', '-i', backend, '/home/frappe/frappe-bench/env/bin/python', '-c', ERP_ACCESS, self.profile['erp_site']], input=key)
        try:
            found = json.loads(result.stdout)
        except ValueError:
            found = {}
        if found.get('ready') is True:
            return done('current', dedicated_role=found.get('dedicated_role') is True)
        missing = [m for m in found.get('missing') or [] if re.fullmatch(r'[A-Za-z ]{1,60}:[a-z]{1,20}', str(m))]
        # Not 'blocked': the upgrade itself may bring the repair. verify reports it until it is repaired.
        return done('attention', missing=missing, http_status=found.get('http_status'),
                    action='Paid orders cannot be posted in ERPNext. Run provision_erpnext_integration_user.py verify, then reconcile, '
                           'with the order-worker profile (docs/operations/identity-and-access.md)')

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
        names = deploy.SYSTEMD_UNITS + deploy.standing.BOOT_UNITS
        installed = [n for n in names if (root / n).is_file()]
        if not installed and self.call(['sudo', 'test', '-f', self.profile['receiver_config'] or '/nonexistent']).returncode:
            return done('unconfigured', reason='No order policy is installed; service files are not needed yet')
        source = lambda n: deploy.render_unit(self.args.repo / 'config/systemd' / n, self.args.repo, self.args.runtime_user)  # noqa: E731
        differ = [n for n in names if n not in installed or (root / n).read_text() != source(n)]
        if (root / 'rootedops-order-operator.service.d/standalone.conf').is_file():
            differ = [n for n in differ if n != 'rootedops-order-operator.service']  # preserved by the installer
        revision = self.git(self.args.repo, 'rev-parse', 'HEAD')
        previous = self.state().get('host_services_revision')
        return dict(done('current' if not differ and previous == revision else 'pending', units=differ, last_revision=previous),
                    **self.renewals())

    def drift(self):
        """Runtime settings of authorized components that differ from .env. Read as root: their folder is private."""
        if not self.args.dotenv.is_file() or not any((self.args.systemd_dir / n).is_file() for n in deploy.SYSTEMD_UNITS):
            return {}
        result = self.call(self.standing_command('projections', '--dotenv', self.args.dotenv))
        try:
            return json.loads(result.stdout)
        except ValueError:
            return {} if not result.returncode else dict(unreadable=True)

    def renewals(self):
        """Components that still run with earlier settings. An upgrade renews credentials; a wider change needs its own activation."""
        drift, report = self.drift(), {}
        if drift.get('unreadable'):
            return dict(state='blocked', reason='The runtime settings of the commerce services could not be compared with .env')
        if drift.get('refused'):
            return dict(state='blocked', settings_to_review=drift['refused'],
                        reason='.env changes what these components reach or do. Install and activate each one again: ' + ', '.join(sorted(drift['refused'])))
        if drift.get('refresh') or drift.get('endpoints_to_start'):
            report = dict(state='pending', settings_to_renew=drift['refresh'], endpoints_to_start=drift.get('endpoints_to_start', []))
        if not self.args.dotenv.is_file() or not os.access(self.args.run_dir, os.R_OK | os.X_OK):
            return report
        checkout = deploy.scoped.refresh_checkout_catalog(self.args.dotenv, self.args.run_dir, deploy.project_env, dry_run=True)
        if checkout == 'catalog_settings_missing':
            return dict(state='blocked', reason='Checkout cannot read products from ERPNext. Set '
                        + ' and '.join(deploy.scoped.CHECKOUT_CATALOG_SETTINGS) + ' in .env')
        stale = set(deploy.scoped.stale_projections(self.args.dotenv, self.args.run_dir, deploy.project_env)) - set(drift.get('refresh', {}))
        if checkout == 'pending':
            stale.discard('checkout-tax')
            report.update(state='pending', checkout_products='apply lets checkout read products and classifications from ERPNext')
        if stale:  # not authorized, so nothing runs with them
            report.update(credentials_to_renew=sorted(stale), renew_note='.env changed after these components were installed. Install and activate each one again')
        return report

    def service_command(self, *extra):
        return ['bash', self.args.repo / 'scripts/deploy_commerce.sh', '--dotenv', self.args.dotenv, '--python', self.python,
                '--runtime-user', self.args.runtime_user, '--inbox-container', self.profile['inbox_container'], '--inbox-db', self.profile['inbox_database'],
                '--mp-container', self.profile['mp_container'], '--mp-db', self.profile['mp_database'],
                '--receiver-config', self.profile['receiver_config'], *extra]

    def apply_services(self):
        attempt = self.evidence / ('host-services-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
        self.must(self.service_command('--backup-dir', attempt), 'The host service upgrade failed. Its log names the timers that stay stopped')
        self.save_state(host_services_revision=self.git(self.args.repo, 'rev-parse', 'HEAD'))

    def standing_command(self, *extra):
        return ['sudo', 'python3', '-B', self.args.repo / 'scripts/deploy_commerce_release_b.py', '--runtime-root', self.args.repo,
                '--systemd-dir', self.args.systemd_dir, '--run-dir', self.args.run_dir, *extra]

    def reboot(self):
        """What an ordinary reboot would bring back. Enrolling is an operator decision, so apply never does it."""
        if not (self.args.systemd_dir / deploy.standing.RESUME).is_file():
            return done('unconfigured', reason='The boot services are not installed yet; host_services installs them')
        try:
            found = json.loads(self.call(self.standing_command('standing')).stdout)
        except ValueError:
            return done('blocked', reason='The standing authorizations could not be read')
        attention = list(found['attention'])
        if found['authorized'] or found['enrolled']:
            for name in ('mp_container', 'inbox_container', 'wordpress_container', 'erp_backend', 'n8n_container'):
                container = self.profile[name]
                if self.running(container) and self.call(['sudo', 'docker', 'inspect', '--format', '{{.HostConfig.RestartPolicy.Name}}',
                                                          container]).stdout.strip() not in ('always', 'unless-stopped'):
                    attention.append(f'The container {container} has no restart policy, so it stays off after a reboot')
        detail = dict(enrolled=found['enrolled'], fenced=found['fenced'], components={k: v['units'] for k, v in found['components'].items()}, attention=attention)
        if attention:
            return done('manual', action='A reboot would not bring everything back as it is now: ' + '; '.join(attention), **detail)
        return done('current' if found['enrolled'] else 'unconfigured', **detail)

    def n8n_command(self, *extra):
        return ['python3', '-B', self.args.repo / 'scripts/install_n8n_workflows.py', '--sudo-docker',
                '--container', self.profile['n8n_container'], *extra]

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
        self.must(
            self.n8n_command('--backup-dir', self.evidence / 'n8n', '--backup-owner', self.args.runtime_user, 'install'),
            'The n8n workflow import failed',
        )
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
                     n8n=[report['n8n_workflows'].get(k) for k in ('import_unpublished', 'publish_again')],
                     settings=report['host_services'].get('settings_to_renew', {}))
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
                           components={k: {n: v[n] for n in ('authorized', 'timer', 'last_result')} for k, v in found['components'].items()},
                           attention={k: v['attention'] for k, v in found['components'].items() if v.get('attention')})
            if report['reboot_recovery'].get('attention'):
                writers['attention']['reboot_recovery'] = report['reboot_recovery']['attention']
        except (ValueError, KeyError):
            writers = None
        return dict(ok=not waiting and bool(writers) and writers['one_stock_writer'] and not writers['attention'], not_current=waiting, steps=report, writers=writers)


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
        """Inspect actual live writers via commerce_operating_defaults.py, volatile markers, and n8n state.

        Fails closed (``writer_state_determined=False`` with ``readback_errors``) whenever
        operating-defaults status, run_dir markers, or n8n publication state cannot be read.
        Separates production/host writers from explicitly authorized local synthetic workflows.
        """
        active_timers, active_markers, published_workflows, stock_writers_active = [], [], [], []
        readback_errors = []
        operating_defaults = None
        status_cmd = [
            'sudo', self.release.python, '-B', self.args.repo / 'scripts/commerce_operating_defaults.py', 'status',
            '--run-dir', str(self.args.run_dir), '--systemd-dir', str(self.args.systemd_dir),
        ]
        if self.args.run_dir != Path('/run/rootedops'):
            status_cmd.extend(['--config-dir', str(self.args.state_dir / 'config')])
        res = self.release.call(status_cmd)
        if res.returncode != 0:
            readback_errors.append(f'commerce_operating_defaults status failed (exit {res.returncode}); writer state undetermined')
        else:
            try:
                found = json.loads(res.stdout)
                if not isinstance(found, dict):
                    raise ValueError('non-object JSON')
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
                readback_errors.append('commerce_operating_defaults status returned unreadable JSON; writer state undetermined')

        if self.args.run_dir.exists():
            if not self.args.run_dir.is_dir():
                readback_errors.append('run_dir is not a directory; authorization marker state undetermined')
            else:
                try:
                    for p in sorted(self.args.run_dir.iterdir()):
                        if p.is_file() and p.name.endswith('-authorized') and p.name not in active_markers:
                            active_markers.append(p.name)
                except OSError as exc:
                    readback_errors.append(f'run_dir marker directory unreadable ({type(exc).__name__}); authorization state undetermined')

        n8n_step = plan['steps'].get('n8n_workflows') or {}
        if n8n_step.get('state') in ('current', 'pending'):
            published_workflows = sorted(n8n_step.get('published') or [])
        elif n8n_step.get('state') == 'blocked' and self.release.profile.get('n8n_container'):
            readback_errors.append('n8n workflow publication state is unreadable (blocked)')

        allowed_local = set((self.request.get('extra') or {}).get('authorized_local_workflows') or [])
        authorized_local_workflows = sorted(w for w in published_workflows if w in allowed_local)
        unauthorized_published_workflows = sorted(w for w in published_workflows if w not in allowed_local)
        production_writers_enabled = bool(active_timers or active_markers or stock_writers_active)
        writers_enabled = bool(production_writers_enabled or published_workflows)
        return dict(
            writer_state_determined=not readback_errors,
            readback_errors=readback_errors,
            writers_enabled=writers_enabled,
            production_writers_enabled=production_writers_enabled,
            active_timers=sorted(active_timers),
            active_markers=sorted(active_markers),
            published_workflows=published_workflows,
            authorized_local_workflows=authorized_local_workflows,
            unauthorized_published_workflows=unauthorized_published_workflows,
            stock_writers_active=stock_writers_active,
            operating_defaults=operating_defaults,
        )

    def _browser_acceptance_status(self, plan, p_sha):
        """Read and verify recorded operator browser acceptance bound to current revisions, profile, and Appsmith export."""
        record_path = self.args.state_dir / 'browser-acceptance.json'
        if not record_path.exists():
            return dict(valid=False, reason='No browser acceptance evidence recorded yet')
        if record_path.is_symlink() or not record_path.is_file():
            return dict(valid=False, reason='Browser acceptance file must be a regular non-symlink file')
        if record_path.stat().st_mode & 0o077:
            return dict(valid=False, reason='Browser acceptance file must have private permissions (0600)')
        try:
            rec = json.loads(record_path.read_text())
        except (OSError, ValueError):
            return dict(valid=False, reason='Browser acceptance file is unreadable')
        appsmith_sha = (plan['steps'].get('appsmith') or {}).get('export_sha256')
        if rec.get('profile_sha256') != p_sha:
            return dict(valid=False, reason='Browser acceptance does not match current host profile')
        if rec.get('sources') != plan['facts']['sources']:
            return dict(valid=False, reason='Browser acceptance does not match current repository revisions')
        if appsmith_sha and rec.get('appsmith_export_sha256') != appsmith_sha:
            return dict(valid=False, reason='Browser acceptance does not match current Appsmith export digest')
        if not rec.get('operator') or not rec.get('recorded_utc'):
            return dict(valid=False, reason='Browser acceptance missing operator or timestamp')
        checks = rec.get('checks') or {}
        missing = [k for k in BROWSER_ACCEPTANCE_CHECKS if checks.get(k) is not True]
        if missing:
            return dict(valid=False, reason='Incomplete browser acceptance checks: ' + ', '.join(missing))
        return dict(valid=True, operator=rec['operator'], recorded_utc=rec['recorded_utc'], checks=checks)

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
        p_sha = profile_sha256(self.release.profile)
        browser_acc = self._browser_acceptance_status(plan, p_sha)

        errors = []
        if plan['blocked']:
            errors.append('; '.join(f"{n}: {plan['steps'][n].get('reason', 'blocked')}" for n in plan['blocked']))
        if not live['writer_state_determined']:
            ok = False
            status = 'writer_state_undetermined'
            errors.extend(live['readback_errors'])
        if enforce_internal and missing_internal:
            ok = False
            status = 'missing_required_internal'
            errors.append('Required internal components are missing/not running: ' + ', '.join(missing_internal))
        if len(live['stock_writers_active']) > 1:
            ok = False
            status = 'dual_stock_writer_detected'
            errors.append('Multiple stock publishers active: ' + ', '.join(live['stock_writers_active']))
        if mode in ('fresh-install', 'full-data-recovery'):
            if live['stock_writers_active']:
                ok = False
                status = 'unexpected_active_stock_writer'
                errors.append('Isolated target must have zero active stock publishers: ' + ', '.join(live['stock_writers_active']))
            elif live['active_timers'] or live['active_markers']:
                ok = False
                status = 'unexpected_active_writers'
                errors.append('Isolated pre-authorization target has active timers/markers: '
                              + ', '.join(live['active_timers'] + live['active_markers']))
            elif live['unauthorized_published_workflows']:
                ok = False
                status = 'unexpected_published_workflows'
                errors.append('Isolated pre-authorization target has unauthorized published n8n workflows: '
                              + ', '.join(live['unauthorized_published_workflows']))

        digest = hashlib.sha256(json.dumps([
            plan['facts']['sources'],
            p_sha,
            {k: v for k, v in states.items() if k != 'reboot_recovery'},
            live['active_timers'],
            live['active_markers'],
            live['published_workflows'],
        ], sort_keys=True).encode()).hexdigest()

        readback = dict(
            steps=states,
            profile_sha256=p_sha,
            writers_enabled=live['writers_enabled'],
            production_writers_enabled=live['production_writers_enabled'],
            writer_state_determined=live['writer_state_determined'],
            writers_live=live,
            missing_required_internal=missing_internal,
            intentionally_disabled_external=disabled_external,
            manual_acceptance_pending=[] if browser_acc['valid'] else manual_pending,
            appsmith_browser_acceptance_required=('appsmith' in manual_pending) and not browser_acc['valid'],
            browser_acceptance=browser_acc,
            full_acceptance_complete=bool(browser_acc['valid'] and ok and not missing_internal),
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

    def _stored_inner_plan(self, outer_plan_sha):
        """Return (inner_sha, stored_plan_dict) previously bound to outer_plan_sha, or (None, None)."""
        if not outer_plan_sha:
            return None, None
        outer_plans = self.release.state().get('outer_plans') or {}
        inner_sha = outer_plans.get(outer_plan_sha)
        if not inner_sha:
            return None, None
        plan_file = self.args.state_dir / inner_sha[:16] / 'plan.json'
        if not plan_file.is_file():
            raise Stopped(f'Stored inner plan for outer deployment plan {outer_plan_sha[:16]} is missing: {plan_file}')
        loaded = json.loads(plan_file.read_text())
        if loaded.get('plan_sha256') != inner_sha or loaded.get('outer_plan_sha256') != outer_plan_sha:
            raise Stopped(f'Stored inner plan binding mismatch for outer deployment plan {outer_plan_sha[:16]}')
        return inner_sha, loaded

    def _evidence_artifact_refs(self, inner_sha, *, resumed=False):
        if not inner_sha:
            return {}
        ev_dir = self.args.state_dir / inner_sha[:16]
        dump_path = ev_dir / 'mushroomprocess.dump'
        refs = dict(
            stored_inner_plan_sha256=inner_sha,
            evidence_dir=str(ev_dir),
            resumed_from_prior_attempt=bool(resumed),
            pre_migration_dump=str(dump_path) if dump_path.is_file() else None,
            pre_migration_dump_sha256=hashlib.sha256(dump_path.read_bytes()).hexdigest() if dump_path.is_file() else None,
        )
        return refs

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

        outer_sha = self.request.get('plan_sha256')
        stored_inner_sha, stored_inner = self._stored_inner_plan(outer_sha)
        if stored_inner_sha is not None:
            # Resume the exact stored inner plan & evidence directory (retaining original pre-migration dump and apply.log).
            facts = stored_inner['facts']
            if now_plan['facts']['sources'] != facts['sources'] or now_plan['facts']['profile'] != facts['profile']:
                raise Stopped('Checkout or host profile drifted from prior stored inner plan; re-plan before resuming')
            unreviewed_resume = sorted(set(now_plan['pending']) - set(facts['pending']))
            if unreviewed_resume:
                raise Stopped('Unreviewed pending operations appeared since prior outer plan attempt: ' + ', '.join(unreviewed_resume))
            inner_sha = stored_inner_sha
            resumed = True
        else:
            # Bind and store the initial inner plan under the outer orchestrator plan_sha256 before mutating.
            bound_plan = dict(now_plan, outer_plan_sha256=outer_sha)
            self.release.store(bound_plan)
            inner_sha = now_plan['plan_sha256']
            if outer_sha:
                outer_plans = dict(self.release.state().get('outer_plans') or {})
                outer_plans[outer_sha] = inner_sha
                self.release.save_state(outer_plans=outer_plans)
            resumed = False

        self.release.apply(inner_sha)
        after_plan = self.release.plan()
        enforce_internal = bool(extra.get('require_internal_components'))
        rep = self.report(after_plan, after_plan['ok'] and not after_plan['pending'],
                          'applied' if now_plan['pending'] else 'unchanged', now_plan['pending'],
                          enforce_internal=enforce_internal)
        rep['evidence'].update(self._evidence_artifact_refs(inner_sha, resumed=resumed))
        return rep

    def verify(self):
        extra = self.request.get('extra') or {}
        plan = self.release.plan()
        ok = plan['ok'] and not plan['pending']
        enforce_internal = bool(extra.get('require_internal_components'))
        rep = self.report(plan, ok, 'verified' if ok else 'pending', enforce_internal=enforce_internal)
        stored_inner_sha, _ = self._stored_inner_plan(self.request.get('plan_sha256'))
        if stored_inner_sha:
            rep['evidence'].update(self._evidence_artifact_refs(stored_inner_sha, resumed=False))
        return rep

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

    def _n8n_running_executions(self):
        """Inspect in-flight catalog executions in n8n; returns (rows_or_None, error_or_None)."""
        res = self.release.call(
            self.release.n8n_command('executions', *[x for wid in FENCED_CATALOG_WORKFLOWS for x in ('--workflow-id', wid)])
        )
        if res.returncode != 0:
            return None, f'n8n execution inspection failed (exit {res.returncode})'
        try:
            payload = json.loads(res.stdout)
        except ValueError:
            return None, 'n8n execution inspection returned unreadable JSON'
        if not isinstance(payload, dict) or not payload.get('ok') or not isinstance(payload.get('running'), list):
            return None, str((payload or {}).get('error') or 'n8n execution inspection reported failure')
        return payload['running'], None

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
        n8n_running = self.release.running(self.release.profile['n8n_container'])
        if n8n_running:
            self.release.must(
                self.release.n8n_command('unpublish', *[x for wid in FENCED_CATALOG_WORKFLOWS for x in ('--workflow-id', wid)]),
                'Failed to unpublish catalog n8n workflows during fence',
            )
            n8n_fenced = True

        # Wait for running systemd writer services, socket-activated instances, AND in-flight n8n executions to drain.
        deadline = time.monotonic() + max(0.0, drain_timeout)
        still_active = []
        n8n_still_running = []
        n8n_drained = not n8n_running
        while True:
            still_active = []
            poll_uncertain = []
            if not isolated_systemd:
                for base in (*FENCED, 'dank-woo-stock'):
                    svc = base + '.service'
                    load_s, active_s = self._unit_active_state(svc)
                    if load_s is None:
                        poll_uncertain.append(svc)
                    elif load_s == 'loaded' and active_s not in ('inactive', 'failed', 'dead'):
                        still_active.append(f'{svc}:{active_s}')
                inst_res = self.release.call([
                    'systemctl', 'list-units', '--plain', '--no-legend', '--all',
                    '--state=active,activating,deactivating', 'rootedops-catalog-*@.service',
                ])
                if inst_res.returncode != 0:
                    poll_uncertain.append('rootedops-catalog-*@.service:systemctl_error')
                else:
                    for line in inst_res.stdout.splitlines():
                        if line.strip():
                            still_active.append(line.split()[0])

            n8n_still_running = []
            if n8n_running:
                rows, n8n_err = self._n8n_running_executions()
                if n8n_err is not None:
                    poll_uncertain.append(f'n8n:{n8n_err}')
                    n8n_drained = False
                else:
                    n8n_still_running = [f"{r.get('workflowId')}:{r.get('id')}:{r.get('status')}" for r in rows]
                    n8n_drained = len(n8n_still_running) == 0

            if poll_uncertain:
                uncertain.extend(u for u in poll_uncertain if u not in uncertain)
                break
            if (not still_active and not n8n_still_running) or time.monotonic() >= deadline:
                break
            time.sleep(0.5)

        all_active = still_active + [f'n8n:{item}' for item in n8n_still_running]
        if all_active:
            return dict(
                ok=False,
                status='drain_timeout',
                readback=dict(
                    stopped_units=stopped_units,
                    still_active=all_active,
                    n8n_fenced=n8n_fenced,
                    n8n_drained=n8n_drained,
                ),
                error='Writers did not drain quiescently before timeout: ' + ', '.join(all_active),
                next_action='Inspect running writer processes and in-flight n8n executions to confirm quiescence before backup, schema change, or recovery.',
            )
        if uncertain:
            return dict(
                ok=False,
                status='quiescence_uncertain',
                readback=dict(
                    stopped_units=stopped_units,
                    uncertain=uncertain,
                    n8n_fenced=n8n_fenced,
                    n8n_drained=n8n_drained,
                ),
                error='Cannot prove writer quiescence: ' + ', '.join(uncertain),
                next_action='Inspect systemd units and n8n executions manually; never proceed while writer quiescence is undetermined.',
            )
        return dict(
            ok=True,
            status='fenced',
            readback=dict(
                stopped_units=stopped_units,
                still_active=[],
                n8n_fenced=n8n_fenced,
                n8n_drained=n8n_drained,
                drained=True,
            ),
            next_action='All fenced timers, sockets, workflows, in-flight n8n executions, and writer services verified quiescent.',
        )


def record_browser_acceptance(release, *, operator, notes=''):
    """Record operator-verified Stage 5 browser acceptance evidence bound to exact revisions, profile, and export hash."""
    if not operator or not operator.strip():
        raise Stopped('Operator identity (--operator) is required to record browser acceptance')
    plan = release.plan()
    if not plan['ok']:
        raise Stopped('Cannot record browser acceptance while release checks are blocked: ' + ', '.join(plan['blocked']))
    appsmith_sha = (plan['steps'].get('appsmith') or {}).get('export_sha256')
    record = dict(
        schema_version=1,
        operator=operator.strip(),
        recorded_utc=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        profile_sha256=profile_sha256(release.profile),
        sources=plan['facts']['sources'],
        appsmith_export_sha256=appsmith_sha,
        checks={k: True for k in BROWSER_ACCEPTANCE_CHECKS},
        notes=notes.strip(),
    )
    target = release.args.state_dir / 'browser-acceptance.json'
    deploy.atomic_write_private(target, json.dumps(record, indent=2, sort_keys=True) + '\n')
    return dict(ok=True, path=str(target), record=record)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('plan', 'apply', 'verify', 'preflight', 'activate', 'rollback_or_fence', 'record-browser-acceptance'),
                        help='plan, apply, verify or record-browser-acceptance. The others belong to --component-interface')
    parser.add_argument('--component-interface', action='store_true', help='Answer the deployment component protocol on standard input')
    parser.add_argument('--confirm-plan-sha256', help='apply: the SHA-256 of the reviewed plan')
    parser.add_argument('--operator', help='record-browser-acceptance: operator name attesting Stage 5 browser checks')
    parser.add_argument('--notes', default='', help='record-browser-acceptance: optional sanitized acceptance note')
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
    if not args.component_interface and args.command not in ('plan', 'apply', 'verify', 'record-browser-acceptance'):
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
                if args.command in ('plan', 'record-browser-acceptance'):
                    parser.error(f'{args.command} is not a component operation')
                report = getattr(Component(release, json.load(sys.stdin)), args.command)()
                print(json.dumps(report))
                return  # ok is part of the answer; a failure to answer is a nonzero exit
            if args.command == 'plan':
                report = release.plan()
                if report['ok']:
                    release.store(report)
            elif args.command == 'record-browser-acceptance':
                if not args.operator:
                    parser.error('--operator is required')
                report = record_browser_acceptance(release, operator=args.operator, notes=args.notes)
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
