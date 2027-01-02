#!/usr/bin/env python3
"""One reviewed, resumable ERPNext application upgrade (#361). Run through erpnext/deploy.sh.

  prepare   build the release and rollback images; no live tag, container or volume changes
  plan      read-only: what would change, bound to Git revisions and image IDs by a digest
  apply     carry out that exact plan; repeating it resumes after an interruption
  status    the deployment receipts
  rollback  explicitly return application code to the installed revision (never the database)

Only the RootedOps apps change. Frappe, ERPNext, HRMS and Employee Self Service stay as installed:
the images are overlays on the current one, and a platform upgrade is a separate, separately
authorized operation. A failed step leaves ERPNext and the writers held.

It reuses erpnext_image_candidate.sh, erpnext_promote_persistent_image.sh, erpnext_image_parity.py,
erpnext/deploy.sh and backup/commerce-timer-fence.sh.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import erpnext_image_parity as parity  # noqa: E402
import erpnext_public_url as public  # noqa: E402

BACKEND = parity.SERVICES[0]
WHEEL = 'flit_core-3.12.0-py3-none-any.whl'
# Host units that write into ERPNext; the same names backup/commerce-timer-fence.sh drains.
WRITER_UNITS = tuple(f'{n}.timer' for n in (
    'dank-customer-sync', 'dank-woo-stock', 'rootedops-stock-publisher', 'rootedops-order-admission', 'rootedops-catalog-tax',
    'rootedops-postage-reconciliation', 'rootedops-commerce-notifications', 'rootedops-woo-scheduler',
    'dank-usps-label@production', 'dank-usps-tracking@production')) + tuple(
    f'rootedops-{n}.socket' for n in ('catalog-requests', 'catalog-metadata', 'tax-metadata'))
STEPS = ('hold', 'fence_writers', 'drain', 'backup', 'preserve', 'promote', 'deploy', 'accept',
         'release_hold', 'health', 'resume_writers')
ROLLBACK_STEPS = ('hold', 'fence_writers', 'drain', 'restore_code', 'release_hold', 'health', 'resume_writers')
# A job on each queue proves that a running worker takes and finishes work.
WORKERS = """
import sys, time, frappe
frappe.init(site=sys.argv[1]); frappe.connect()
for queue in ('short', 'long'):
    job = frappe.enqueue('frappe.ping', queue=queue)
    for attempt in range(120):
        if job.get_status(refresh=True) in ('finished', 'failed'):
            break
        time.sleep(1)
    assert job.get_status() == 'finished', (queue, job.get_status())
    print('PASS worker', queue)
"""
PING = """
import sys, urllib.request
request = urllib.request.Request('http://erpnext-frontend:8080/api/method/ping', headers={'Host': sys.argv[1]})
for attempt in range(60):
    try:
        print(urllib.request.urlopen(request, timeout=10).read().decode()); break
    except OSError as error:
        last = error; import time; time.sleep(2)
else:
    raise SystemExit(f'ERPNext does not answer: {last}')
"""


class Stopped(RuntimeError):
    """A named reason that is safe to print."""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def write(path, value):
    """Atomic and private: a receipt is either the old one or the new one."""
    partial = path.with_name(path.name + '.partial')
    with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as handle:
        handle.write(json.dumps(value, indent=2, sort_keys=True) + '\n')
    os.replace(partial, path)


def now():
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')


class Host:
    """Every effect on the machine. Child output is shown, so a failed check is never silent."""

    def __init__(self, site, root=ROOT, run=subprocess.run):
        self.root, self.runner, self.site = root, run, site
        self.images = parity.Host(root, run)
        self.compose = [*parity.docker_command(), 'compose', '--env-file', './.env', '-f', 'docker/docker-compose.yml']
        self.blobs = {}
        env = dict(re.findall(r'^([A-Z_]+)=["\']?([^"\'\s#]*)', (root / '.env').read_text(), re.M)) if (root / '.env').is_file() else {}
        self.site = site or env.get('ERPNEXT_SITE_NAME') or 'erp.danks.store'
        self.tag = 'rootedops-erpnext:' + (env.get('ERPNEXT_IMAGE_TAG') or 'version-16')

    def call(self, argv, check=True, show=False, **options):
        result = self.runner([str(a) for a in argv], cwd=str(self.root), text=True, capture_output=True, **options)
        if show or (check and result.returncode):
            sys.stderr.write((result.stdout or '') + (result.stderr or ''))
        if check and result.returncode:
            raise Stopped(f'{Path(str(argv[0])).name} {" ".join(map(str, argv[1:4]))} failed (exit {result.returncode})')
        return result

    def git(self, *args):
        return self.call(['git', '--no-optional-locks', *args]).stdout.strip()

    def backend(self, *args, **options):
        return self.call([*parity.docker_command(), 'exec', BACKEND, *args], **options)

    def bench(self, *args, **options):
        return self.backend('bench', '--site', self.site, *args, **options)

    # --- discovery
    def check_source(self, revision):
        if self.git('rev-parse', 'HEAD') != revision:
            raise Stopped(f'The checkout is not at {revision}; nothing is pulled for you')
        if self.git('status', '--porcelain', '--untracked-files=no'):
            raise Stopped('Tracked files have uncommitted changes')
        if self.git('ls-files', '--others', '--exclude-standard', '--', 'erpnext/apps'):
            raise Stopped('erpnext/apps has uncommitted files')

    def installed_apps(self):
        listed = self.bench('list-apps').stdout
        apps = [a for a in parity.APPS if re.search(rf'^{a}\b', listed, re.M)]
        if not apps:
            raise Stopped(f'No RootedOps app is installed on {self.site}')
        return apps

    def source_hashes(self, revision, apps):
        listing = self.git('ls-tree', '-r', '-z', revision, '--', *(f'erpnext/apps/{a}' for a in apps))
        result = {}
        for item in filter(None, listing.split('\0')):
            meta, path = item.split('\t', 1)
            oid = meta.split()[2]
            if oid not in self.blobs:
                blob = self.runner(['git', '-C', str(self.root), 'cat-file', 'blob', oid], capture_output=True)
                self.blobs[oid] = hashlib.sha256(blob.stdout).hexdigest()
            result[path.removeprefix('erpnext/apps/')] = self.blobs[oid]
        return result

    def discover(self, apps, hints, named=None):
        """(revision the services run, differences from it). Without an exact match only a named revision is used."""
        running = self.images.service_hashes(BACKEND, apps)
        if named:
            revision = self.git('rev-parse', '--verify', f'{named}^{{commit}}')
            return revision, parity.compare(self.source_hashes(revision, apps), running)
        history = self.git('rev-list', '--max-count=300', 'HEAD', '--', 'erpnext/apps').split()
        for revision in [h for h in hints if h] + history:
            if self.runner(['git', '-C', str(self.root), 'cat-file', '-e', f'{revision}^{{commit}}']).returncode:
                continue
            difference = parity.compare(self.source_hashes(revision, apps), running)
            if not parity.differs(difference):
                return revision, difference
        raise Stopped('The running application matches no reviewed commit; name the installed one with --installed '
                      'after checking it with erpnext_image_parity.py report')

    def image(self, reference):
        return self.images.image(reference)

    def parity(self, revision, apps, image=None):
        return parity.report(self.images, image or self.tag, revision, apps)['problems']

    def public_url(self):
        """(what Frappe generates now, what ERPNEXT_PUBLIC_URL calls for)"""
        return (public.Site(self.site, self.runner).effective(),
                public.origin(public.settings(self.root / '.env')[1]))

    # --- preparation
    def wheel(self, revision, folder, supplied=None):
        pinned = re.search(r"'([0-9a-f]{64})  /opt/build-wheels/" + re.escape(WHEEL),
                           self.git('show', f'{revision}:docker/erpnext-apps-overlay.Dockerfile'))
        if not pinned:
            raise Stopped('The target revision pins no build dependency checksum')
        path = Path(supplied) if supplied else folder / WHEEL
        if not path.is_file():
            self.call([sys.executable, '-m', 'pip', 'download', '--no-deps', 'flit_core==3.12.0', '-d', folder])
        if hashlib.sha256(path.read_bytes()).hexdigest() != pinned[1]:
            raise Stopped(f'{path.name} does not have the pinned checksum')
        return path

    def build(self, revision, tag, base_id, wheel, source=None):
        argv = ['bash', 'scripts/erpnext_image_candidate.sh', '--build', '--from-existing-image', self.tag, '--tag', tag]
        if source:
            argv += ['--source-revision', source]
        self.call(argv, show=True, env=dict(os.environ, APPROVED_BASE_ID=base_id, FLIT_WHEEL=str(wheel)))
        return self.image(tag)['id']

    # --- holds and writers
    def hold_state(self):
        config = json.loads(self.backend('cat', f'/home/frappe/frappe-bench/sites/{self.site}/site_config.json').stdout)
        return {key: int(config.get(key) or 0) for key in ('maintenance_mode', 'pause_scheduler')}

    def set_hold(self, values):
        for key, value in values.items():
            self.bench('set-config', '-p', key, str(value))

    def unit(self, verb, unit, *extra):
        return self.call(['sudo', 'systemctl', verb, unit, *extra], check=False).stdout.strip()

    def writers(self):
        """(units present, units active) among the known writers."""
        present = [u for u in WRITER_UNITS if self.unit('show', u, '--property=LoadState', '--value') == 'loaded']
        return present, [u for u in present if self.unit('is-active', u) == 'active']

    def fence(self):
        self.call(['bash', '-c', 'set -euo pipefail; source backup/commerce-timer-fence.sh; COMMERCE_PAUSED_UNITS=/nonexistent/x; '
                   'BACKUP_FENCE_COMMERCE_TIMERS=true fence_commerce_timers'], show=True)

    def start(self, units):
        for unit in units:
            if self.unit('is-enabled', unit) in ('disabled', 'masked'):
                print(f'LEFT_STOPPED: {unit} was disabled or masked during the deployment')
                continue
            self.call(['sudo', 'systemctl', 'start', unit])

    def drain(self, seconds=300):
        deadline = time.monotonic() + seconds
        while self.bench('ready-for-migration', check=False).returncode:
            if time.monotonic() > deadline:
                raise Stopped('Background jobs did not drain; nothing was promoted')
            time.sleep(5)

    # --- data and files
    def stream(self, argv, path):
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as handle:
            result = self.runner([*parity.docker_command(), 'exec', BACKEND, *argv], stdout=handle, stderr=subprocess.PIPE)
        if result.returncode:
            raise Stopped(f'Copying from {BACKEND} failed: {result.stderr.decode(errors="replace")[-300:]}')

    def backup(self, folder, name):
        inside = f'/home/frappe/frappe-bench/sites/{self.site}/private/backups/{name}'
        self.backend('rm', '-rf', inside)
        self.bench('backup', '--with-files', '--backup-path', inside, show=True)
        archive = folder / 'backup.tar'
        self.stream(['tar', '-C', inside, '-cf', '-', '.'], archive)
        verified = verify_backup(archive)
        self.backend('rm', '-rf', inside)  # the verified copy is the one kept
        return verified

    def preserve(self, paths, folder):
        if paths:
            self.stream(['tar', '-C', parity.BENCH_APPS, '-cf', '-', '--', *paths], folder / 'unexpected-files.tar')

    # --- change
    def promote(self, tag, release_id, base_id):
        if self.image(self.tag)['id'] == release_id:
            return
        self.call(['bash', 'scripts/erpnext_promote_persistent_image.sh', '--candidate', tag, '--target', self.tag], show=True,
                  env=dict(os.environ, APPROVED_CANDIDATE_ID=release_id, APPROVED_BASE_ID=base_id))

    def deploy(self, revision, apps):
        selection = 'all' if len(apps) > 1 else apps[0].removeprefix('rootedops_')
        self.call(['bash', 'erpnext/deploy.sh', self.site, selection, '--revision', revision], show=True)

    def accept(self, revision, apps):
        problems = self.parity(revision, apps)
        if problems:
            raise Stopped('Parity failed: ' + '; '.join(problems))
        for service in (BACKEND, 'erpnext-scheduler', 'erpnext-queue-short', 'erpnext-queue-long'):
            self.call([*parity.docker_command(), 'exec', service, '/home/frappe/frappe-bench/env/bin/python', '-c',
                       'import ' + ', '.join(apps)])
        self.backend('bash', '-c', 'cd /home/frappe/frappe-bench/sites && ../env/bin/python -c "$0" "$1"', WORKERS, self.site, show=True)
        self.check_assets()
        identity = 'erpnext/apps/rootedops_payroll/rootedops_payroll/tests/acceptance/identity.py'
        if 'rootedops_payroll' in apps and (self.root / identity).is_file():
            code = self.call([sys.executable, identity, 'erpnext/apps/rootedops_payroll/rootedops_payroll']).stdout.strip()
            self.backend('bash', '-c', 'cd /home/frappe/frappe-bench/sites && ../env/bin/python -m '
                         'rootedops_payroll.tests.acceptance.identity "$0" "$1"', self.site, code, show=True)

    def check_assets(self):
        """Every asset the image requires is served by the frontend, byte for byte (#369)."""
        with open(Path(__file__).with_name('erpnext_assets_check.py'), 'rb') as script:
            self.call([*parity.docker_command(), 'exec', '-i', 'erpnext-frontend', 'python3', '-', self.site],
                      show=True, stdin=script)

    def assets_served(self):
        try:
            self.check_assets()
        except Stopped:
            return False
        return True

    def health(self, ask=True):
        if ask:
            self.backend('/home/frappe/frappe-bench/env/bin/python', '-c', PING, self.site, show=True)
        stopped = [s for s in parity.SERVICES if not (self.images.inspect(s) or {}).get('State', {}).get('Running')]
        if stopped:
            raise Stopped('Not running: ' + ', '.join(stopped))

    def restore_code(self, rollback_id, revision, apps):
        self.images.docker('tag', rollback_id, self.tag)
        parity.sync(self.images, self.tag, apps)
        self.call([*self.compose, 'up', '-d', '--force-recreate', '--no-deps', '--no-build', *parity.SERVICES], show=True)
        # Redis outlives the containers and still holds the newer code's hooks, which can name classes the older code lacks.
        self.bench('clear-cache', show=True)
        problems = self.parity(revision, apps)
        if problems:
            raise Stopped('Rollback parity failed: ' + '; '.join(problems))


def verify_backup(archive):
    """The database dump decompresses to its completion marker and both file archives can be read through."""
    seen, result = set(), {}
    with tarfile.open(archive) as outer:
        for member in filter(lambda m: m.isfile(), outer):
            name = Path(member.name).name
            data = outer.extractfile(member)
            if name.endswith('-database.sql.gz'):
                tail = b''
                with gzip.open(data) as dump:
                    while block := dump.read(1 << 20):
                        tail = (tail + block)[-4096:]
                if b'Dump completed' not in tail:
                    raise Stopped('The database backup is incomplete')
                seen.add('database')
            elif name.endswith('-files.tar') or name.endswith('-files.tgz'):
                with tarfile.open(fileobj=data, mode='r|*') as inner:
                    for _ in inner:
                        pass
                seen.add('private' if '-private-files' in name else 'public')
            result[name] = member.size
    if seen != {'database', 'public', 'private'}:
        raise Stopped('The backup lacks ' + ', '.join(sorted({'database', 'public', 'private'} - seen)))
    hasher = hashlib.sha256()
    with open(archive, 'rb') as handle:
        while block := handle.read(1 << 20):
            hasher.update(block)
    return {'archive': str(archive), 'sha256': hasher.hexdigest(), 'members': result}


class Lifecycle:
    def __init__(self, host, state, fault=None):
        self.host, self.state, self.fault = host, state, fault
        state.mkdir(parents=True, exist_ok=True, mode=0o700)

    def load(self, name):
        path = self.state / name
        return json.loads(path.read_text()) if path.is_file() else None

    def receipts(self):
        return [json.loads(p.read_text()) for p in sorted(self.state.glob('*/receipt.json'))]

    def latest(self):
        found = self.receipts()
        return found[-1] if found else None

    def prepare(self, revision, installed=None, wheel=None):
        host = self.host
        host.check_source(revision)
        apps = host.installed_apps()
        base = host.image(host.tag)
        last = self.latest() or {}
        source, _ = host.discover(apps, [base['source_revision'], last.get('plan', {}).get('target')], installed)
        folder = self.state / 'prepared'
        folder.mkdir(exist_ok=True, mode=0o700)
        wheel = host.wheel(revision, folder, wheel)
        release = f'rootedops-erpnext:review-release-{revision[:12]}'
        rollback = f'rootedops-erpnext:review-rollback-{source[:12]}'
        prepared = {'target': revision, 'installed': source, 'base_id': base['id'], 'release_tag': release, 'rollback_tag': rollback,
                    'rollback_id': host.build(revision, rollback, base['id'], wheel, source=source),
                    'release_id': host.build(revision, release, base['id'], wheel)}
        write(self.state / 'prepared.json', prepared)
        return prepared

    def plan(self, installed=None, allow_drift=False):
        host, prepared = self.host, self.load('prepared.json')
        if not prepared:
            raise Stopped('Run prepare --revision SHA first')
        host.check_source(prepared['target'])
        apps = host.installed_apps()
        url, wanted = host.public_url()
        # Matching code is not enough: an image built before assets were part of it must still be replaced (#369).
        if not host.parity(prepared['target'], apps) and host.assets_served():
            if url != wanted:
                return {'state': 'blocked', 'blockers': [f'the code is current but Frappe generates {url}, expected {wanted}; '
                                                         'run scripts/erpnext_public_url.py apply']}
            return {'state': 'current', 'target': prepared['target'], 'site': host.site, 'public_url': url}
        source, difference = host.discover(apps, [prepared['installed']], installed)
        current = host.image(host.tag)['id']
        blockers = []
        if source != prepared['installed']:
            blockers.append('the installed revision changed since prepare')
        if current != prepared['base_id']:
            blockers.append('the persistent image changed since prepare')
        for tag, expected in ((prepared['release_tag'], prepared['release_id']), (prepared['rollback_tag'], prepared['rollback_id'])):
            if host.image(tag)['id'] != expected:
                blockers.append(f'{tag} changed since prepare')
        drift = sorted(difference['changed'] + difference['extra'])
        if parity.differs(difference) and not allow_drift:
            blockers.append(f'the running application differs from {source[:12]}; review, then plan with --allow-drift')
        present, active = host.writers()
        plan = dict(prepared, public_url={'current': url, 'after': wanted}, site=host.site, apps=apps, image_tag=host.tag, unexpected_files=drift,
                    missing_files=difference['missing'], writer_units=present, steps=list(STEPS))
        result = {'state': 'blocked' if blockers else 'ready', 'blockers': blockers, 'plan': plan, 'active_writers': active}
        result['plan_sha256'] = digest(plan)
        return result

    def step(self, receipt, folder, name, action):
        if receipt['steps'].get(name) == 'done':
            return
        receipt['steps'][name] = 'running'
        write(folder / 'receipt.json', receipt)
        print(f'=== {name} ===', flush=True)
        if self.fault == name:
            raise Stopped(f'Injected failure at {name}')
        action()
        receipt['steps'][name] = 'done'
        write(folder / 'receipt.json', receipt)

    def run(self, receipt, folder, steps, actions):
        receipt.update(status='running', error=None)
        try:
            for name in steps:
                self.step(receipt, folder, name, actions[name])
        except BaseException as error:
            receipt.update(status='failed', error=str(error) or type(error).__name__)
            write(folder / 'receipt.json', receipt)
            raise
        receipt.update(status='complete' if steps is STEPS else 'rolled-back', finished=now())
        write(folder / 'receipt.json', receipt)
        return receipt

    def holds(self, receipt, folder):
        """Actions shared by apply and rollback. What was held or stopped before stays so."""
        host = self.host

        def hold():
            receipt.setdefault('previous_hold', host.hold_state())
            write(folder / 'receipt.json', receipt)
            host.set_hold({'maintenance_mode': 1, 'pause_scheduler': 1})

        def fence_writers():
            present, active = host.writers()
            receipt['restart_units'] = sorted(set(receipt.get('restart_units', [])) | set(active))
            write(folder / 'receipt.json', receipt)  # recorded before anything is stopped
            if present:
                host.fence()

        return {'hold': hold, 'fence_writers': fence_writers, 'drain': host.drain,
                'release_hold': lambda: host.set_hold(receipt['previous_hold']),
                'health': lambda: self.healthy(receipt, folder),
                'resume_writers': lambda: host.start(receipt.get('restart_units', []))}

    def healthy(self, receipt, folder):
        try:
            # A maintenance hold that preceded the deployment stays, so there is no page to ask for.
            self.host.health(ask=not receipt['previous_hold']['maintenance_mode'])
        except BaseException:
            # Do not leave an unhealthy site open: hold it again and repeat the release on resume.
            self.host.set_hold({'maintenance_mode': 1, 'pause_scheduler': 1})
            receipt['steps'].pop('release_hold', None)
            raise

    def apply(self, confirm):
        host, last = self.host, self.latest()
        if last and last['status'] == 'complete' and last['plan_sha256'] == confirm \
                and not host.parity(last['plan']['target'], last['plan']['apps']):
            return dict(last, repeated=True)
        if last and last['status'] not in ('complete', 'rolled-back'):
            if last['plan_sha256'] != confirm:
                raise Stopped(f'Deployment {last["id"]} is unfinished; apply its plan {last["plan_sha256"]} again, or roll it back')
            if last.get('direction') == 'rollback':
                raise Stopped(f'Deployment {last["id"]} is being rolled back; finish the rollback')
            receipt = last
            host.check_source(receipt['plan']['target'])
        else:
            accepted = self.load('accepted-plan.json')
            reviewed = accepted and accepted['plan_sha256'] == confirm
            found = self.plan(accepted['plan']['installed'] if reviewed else None, allow_drift=True)
            if found['state'] == 'current':
                return {'status': 'current', 'target': found['target']}
            if not reviewed or found['state'] != 'ready' or found['plan_sha256'] != confirm:
                raise Stopped('The plan no longer matches what was reviewed; run plan again'
                              + ''.join('; ' + b for b in found.get('blockers', [])))
            receipt = {'id': now(), 'plan_sha256': confirm, 'plan': found['plan'], 'steps': {}, 'started': now()}
        folder = self.state / receipt['id']
        folder.mkdir(exist_ok=True, mode=0o700)
        plan = receipt['plan']

        def backup():
            receipt['backup'] = host.backup(folder, f'deploy-{receipt["id"]}')

        def deploy():
            host.deploy(plan['target'], plan['apps'])
            host.set_hold({'maintenance_mode': 1, 'pause_scheduler': 1})  # the site stays closed until accepted

        actions = dict(self.holds(receipt, folder), backup=backup,
                       preserve=lambda: host.preserve(plan['unexpected_files'], folder),
                       promote=lambda: host.promote(plan['release_tag'], plan['release_id'], plan['base_id']),
                       deploy=deploy,
                       accept=lambda: host.accept(plan['target'], plan['apps']))
        return self.run(receipt, folder, STEPS, actions)

    def rollback(self, confirm):
        receipt = self.latest()
        if not receipt or receipt['plan_sha256'] != confirm:
            raise Stopped('Only the latest deployment can be rolled back; confirm its plan digest')
        if receipt['status'] == 'rolled-back':
            return dict(receipt, repeated=True)
        host, folder, plan = self.host, self.state / receipt['id'], receipt['plan']
        if receipt.get('direction') != 'rollback':
            # The holds recorded before the deployment stay the ones to restore.
            receipt.update(direction='rollback', deployed_steps=receipt['steps'], steps={})
            if receipt['deployed_steps'].get('resume_writers') == 'done':
                receipt.pop('previous_hold', None)
                receipt['restart_units'] = []
        def restore_code():
            if 'promote' not in receipt['deployed_steps']:
                print('Nothing was promoted; the installed code was never replaced.')
                return
            host.restore_code(plan['rollback_id'], plan['installed'], plan['apps'])

        actions = dict(self.holds(receipt, folder), restore_code=restore_code)
        return self.run(receipt, folder, ROLLBACK_STEPS, actions)


def main(argv=None, host=None):
    parser = argparse.ArgumentParser(prog='erpnext/deploy.sh', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('prepare', 'plan', 'apply', 'status', 'rollback'))
    parser.add_argument('--site')
    parser.add_argument('--revision', help='prepare: the reviewed commit, which must be checked out')
    parser.add_argument('--installed', help='the commit production runs, when the running files match none exactly')
    parser.add_argument('--allow-drift', action='store_true', help='plan: replace unexpected files after archiving them')
    parser.add_argument('--wheel', help=f'prepare: a local {WHEEL}; downloaded otherwise; checksum enforced either way')
    parser.add_argument('--confirm-plan-sha256', help='apply and rollback: the reviewed digest')
    parser.add_argument('--state-dir', type=Path, default=Path(
        os.environ.get('ROOTEDOPS_ERPNEXT_STATE') or Path.home() / '.local/state/rootedops/erpnext-deploy'))
    args = parser.parse_args(argv)
    if args.command == 'prepare' and not re.fullmatch('[0-9a-f]{40}', args.revision or ''):
        parser.error('prepare needs --revision with the full 40-character commit')
    if args.command in ('apply', 'rollback') and not args.confirm_plan_sha256:
        parser.error(f'{args.command} needs --confirm-plan-sha256')
    fault = os.environ.get('ERPNEXT_LIFECYCLE_FAIL_AT') if os.environ.get('GITHUB_ACTIONS') == 'true' else None
    lifecycle = Lifecycle(host or Host(args.site), args.state_dir, fault)
    with open(args.state_dir / 'lock', 'w') as lock:
        try:
            if args.command == 'status':
                result = lifecycle.receipts()
            else:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if args.command == 'prepare':
                    result = lifecycle.prepare(args.revision, args.installed, args.wheel)
                elif args.command == 'plan':
                    result = lifecycle.plan(args.installed, args.allow_drift)
                    if result['state'] == 'ready':
                        write(args.state_dir / 'accepted-plan.json', result)
                elif args.command == 'apply':
                    result = lifecycle.apply(args.confirm_plan_sha256)
                else:
                    result = lifecycle.rollback(args.confirm_plan_sha256)
        except BlockingIOError:
            print('ERPNEXT_DEPLOY_STOPPED: another deployment command is running', file=sys.stderr)
            return 1
        except (Stopped, parity.Refused, OSError, ValueError, tarfile.TarError) as error:
            print(f'ERPNEXT_DEPLOY_STOPPED: {error}', file=sys.stderr)
            print('Holds stay in place. See status; apply the same plan again to resume, or rollback.', file=sys.stderr)
            return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if isinstance(result, dict) and result.get('state') == 'blocked' else 0


if __name__ == '__main__':
    sys.exit(main())
