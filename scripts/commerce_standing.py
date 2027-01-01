"""Standing authorization: commerce components that keep running across an ordinary reboot.

An authorization belongs to the installed environment, not to one boot session. This module keeps, private to root in
/var/lib/rootedops-commerce, what an operator approved on this host: the digests of each component's policy, runtime
files and authorization, the databases they reach, and whether each unit should run. ``rootedops-commerce-resume``
rebuilds /run/rootedops from .env and the approved policies after a boot, checks everything against those digests, and
starts only the units that should run. Nothing is approved here: a difference leaves that component off, with a reason.

Everything stays off when the record is absent (new installation), belongs to another machine (rebuilt or cloned host),
or the file ``fenced`` exists next to it (restored data). Only ``enroll`` creates a record or releases that fence.

Operators use the commands of ``deploy_commerce_release_b.py``. Run directly, this file only reads the identity of the
databases named in one environment file, with the commerce virtual environment.
"""
import contextlib
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(ROOT / 'scripts'), str(ROOT / 'integrations/commerce')) if p not in sys.path]
import commerce_component_deploy as scoped  # noqa: E402
import commerce_shipping_worker_env as shipping  # noqa: E402
from commerce_order_worker_env import dotenv_dsn, project as project_env  # noqa: E402

STATE_DIR = Path('/var/lib/rootedops-commerce')
RESUME, OBSERVE = 'rootedops-commerce-resume.service', 'rootedops-commerce-observe.service'
BOOT_UNITS = (RESUME, OBSERVE)
# Units to start, in this order: services and sockets that others call, then the scheduled workers.
UNITS = {
    'checkout-tax': ('rootedops-checkout-tax.service',),
    'operator': ('rootedops-order-operator.service',),
    'receiver': ('rootedops-order-receiver.service',),
    'catalog-participants': tuple(f'rootedops-catalog-participant@{n}.service' for n in ('erp', 'worker', 'woo', 'checkout')),
    'catalog-requests': ('rootedops-catalog-requests.socket',),
    'catalog-metadata': ('rootedops-catalog-metadata.socket',),
    'tax-metadata': ('rootedops-tax-metadata.socket',),
    'admission': ('rootedops-order-admission.timer',),
    'gift-admission': ('rootedops-order-admission.timer',),
    'stock': ('rootedops-stock-publisher.timer',),
    'woo-scheduler': ('rootedops-woo-scheduler.timer',),
    'catalog-tax': ('rootedops-catalog-tax.timer',),
    'postage': ('rootedops-postage-reconciliation.timer',),
    'notifications': ('rootedops-commerce-notifications.timer',),
    'usps-label': ('dank-usps-label@production.timer',),
    'usps-tracking': ('dank-usps-tracking@production.timer',),
}
USPS_MARKERS = {'usps-label': ('usps-production-authorized',), 'usps-tracking': ('usps-tracking-production-authorized',)}
ADMISSION = ('admission', 'gift-admission')  # one worker, one marker
DATABASE_SETTING = re.compile(r'[A-Z_]+_DSN|MP_SHIPPING_DATABASE_URL')
RUNTIME_PATH = re.compile(r'/(run|etc)/rootedops/([A-Za-z0-9_.@-]+(?:/[A-Za-z0-9_.@-]+)*)')
PAUSED = ('commerce-deploy-paused-timers', 'commerce-backup-paused-units')  # stopped by a tool for a moment, not by a person
WAITING, REFUSED = 75, 3  # exit codes of the boot service: try again, or needs a person
PLACEHOLDER_SERIAL = re.compile(r'(?i)(none|n/?a|default string|system serial number|to be filled.*|not (specified|available|applicable)|unknown|[0.\-x ]*|123456789?0?)')


class Refused(RuntimeError):
    """A reason that needs a person. Safe to print: names, never values."""


class Waiting(RuntimeError):
    """A dependency that is not ready yet."""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def write_private(path, data):
    """Atomic and durable: a power loss leaves the old or the new file, never a part."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_marker(path):
    """An authorization. Its folder is private, so one that an operator made with touch is good too."""
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or mode & 0o022:
        raise Refused(f'{path} must be a regular file that only root can write')
    return path.read_bytes()


def read_private(path):
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or mode & 0o077:
        raise Refused(f'{path} must be a private (0600) regular file')
    return path.read_bytes()


def machine():
    """This installation on this machine. The DMI serial is the instance ID of a cloud server: a clone gets another one."""
    text = lambda path: Path(path).read_text().strip() if Path(path).is_file() else ''  # noqa: E731
    serial = text('/sys/class/dmi/id/product_serial')
    found = dict(machine_id=text('/etc/machine-id'), serial='' if PLACEHOLDER_SERIAL.fullmatch(serial) else serial)
    if not found['serial']:
        found['macs'] = sorted(text(p / 'address') for p in Path('/sys/class/net').iterdir() if (p / 'device').exists())
    return found


def machine_problem(recorded, found):
    if not found.get('machine_id') or found['machine_id'] != recorded.get('machine_id'):
        return 'This is another installation of the operating system'
    if recorded.get('serial'):
        return None if found.get('serial') == recorded['serial'] else 'This is another machine (hardware serial)'
    return None if set(recorded.get('macs') or ()) & set(found.get('macs') or ()) else 'This is another machine (network hardware)'


def probe(environment):
    """Identity and write position of every database in one private environment file. Reads only; prints no address."""
    import psycopg
    from isolated_target import database_identity
    found = {}
    for line in Path(environment).read_text().splitlines():
        name, separator, value = line.partition('=')
        if not separator or not DATABASE_SETTING.fullmatch(name.strip()):
            continue
        try:
            with psycopg.connect(dotenv_dsn(value), connect_timeout=5) as db:
                position = db.execute("SELECT CASE WHEN pg_is_in_recovery() THEN NULL ELSE (pg_current_wal_flush_lsn() - '0/0')::text END").fetchone()[0]
                found[name.strip()] = dict(database_identity(db), position=position)
        except psycopg.Error as exc:  # its message may quote the address
            found[name.strip()] = dict(error=type(exc).__name__)
    return found


class Standing:
    def __init__(self, *, state_dir=STATE_DIR, run_dir=Path('/run/rootedops'), etc_dir=Path('/etc/rootedops'),
                 runtime_root=ROOT, dotenv=None, run=subprocess.run, machine=machine, wait=time.sleep):
        self.state_dir, self.run_dir, self.etc_dir, self.runtime_root = map(Path, (state_dir, run_dir, etc_dir, runtime_root))
        self.dotenv = Path(dotenv or self.runtime_root / '.env')
        self.run, self.machine, self.wait = run, machine, wait
        self.path, self.fence_file = self.state_dir / 'standing.json', self.state_dir / 'fenced'
        self.session = self.run_dir / 'commerce-session.json'  # what this boot staged and started

    # --- state
    @contextlib.contextmanager
    def locked(self):
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.state_dir.is_symlink() or self.state_dir.stat().st_mode & 0o077 or self.state_dir.stat().st_uid != os.geteuid():
            raise Refused(f'{self.state_dir} must be private to root')
        with os.fdopen(os.open(self.state_dir / 'lock', os.O_RDWR | os.O_CREAT, 0o600)) as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def enrolled(self):
        return os.path.lexists(self.path)

    def load(self):
        """The record, or None where nothing was enrolled."""
        if not self.enrolled():
            return None
        try:
            record = json.loads(read_private(self.path))
            if record['version'] != 1 or set(record['components']) - set(UNITS):
                raise ValueError
            return record
        except (ValueError, KeyError, TypeError):
            raise Refused(f'{self.path} is damaged or from another release. Enroll again') from None

    def save(self, record):
        write_private(self.path, json.dumps(record, indent=1, sort_keys=True).encode() + b'\n')

    def fenced(self):
        if not os.path.lexists(self.fence_file):
            return None
        try:
            return self.fence_file.read_text().strip()[:200] or 'no reason recorded'
        except OSError:
            return 'no reason recorded'

    def read_session(self):
        try:
            return json.loads(self.session.read_text())
        except (OSError, ValueError):
            return dict(staged=[], started=[])

    def note_session(self, *, staged=(), started=(), forget=()):
        found = self.read_session()
        gone = set(forget) | {u for c in forget for u in UNITS.get(c, ())}
        found = dict(found, staged=sorted((set(found['staged']) | set(staged)) - gone), started=sorted((set(found['started']) | set(started)) - gone))
        self.run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(self.session, json.dumps(found).encode())

    def unlist(self, units, record=None):
        """A pause or revocation also holds for a backup or upgrade that is about to start these units again."""
        for name in PAUSED:
            path = self.run_dir / name
            if path.is_file():
                listed = path.read_text().split()
                if set(listed) & set(units):
                    write_private(path, ''.join(u + '\n' for u in listed if u not in units).encode())
        if record and record.get('deployment'):
            record['deployment']['timers'] = [t for t in record['deployment']['timers'] if t not in units]
            if not record['deployment']['timers']:
                del record['deployment']
        if record and record.get('endpoints'):
            record['endpoints'] = [u for u in record['endpoints'] if u not in units]

    def paused(self, record=None):
        """Units that a backup or upgrade stopped and will start again."""
        found = set(((record or {}).get('deployment') or {}).get('timers', [])) | set((record or {}).get('endpoints', []))
        for name in PAUSED:
            if (self.run_dir / name).is_file():
                found |= set((self.run_dir / name).read_text().split())
        return found

    # --- host
    def systemctl(self, *argv):
        return self.run(['systemctl', *argv], text=True, capture_output=True)

    def show(self, unit, *names):
        text = self.systemctl('show', *[x for n in names for x in ('-p', n)], unit).stdout
        found = dict(line.split('=', 1) for line in text.splitlines() if '=' in line)
        return [found.get(n, '') for n in names]

    def active(self, unit):
        return self.show(unit, 'ActiveState')[0]

    def drain(self, services, seconds=300):
        """Wait for running one-shots and connections. A payment, stock or carrier operation is never interrupted."""
        deadline = time.monotonic() + seconds
        for service in services:
            while self.active(service) not in ('inactive', 'failed', ''):
                if time.monotonic() > deadline:
                    raise Refused(f'{service} is still running. Look at it, then run the command again')
                self.wait(1)

    @staticmethod
    def markers(component):
        from deploy_commerce_release_b import COMPONENT_MARKERS
        return USPS_MARKERS.get(component) or COMPONENT_MARKERS[component]

    @staticmethod
    def services(component):
        """The service each unit runs. A socket starts one instance for every connection; any instance name shows its files."""
        return [re.sub(r'\.timer$', '.service', re.sub(r'\.socket$', '@enroll.service', u)) for u in UNITS[component]]

    def unit_files(self, component):
        """Paths under /run/rootedops and /etc/rootedops that the installed units and their overrides name."""
        runtime, private = set(), set()
        for unit in sorted({*UNITS[component], *self.services(component)}):
            fragment, dropins = self.show(unit, 'FragmentPath', 'DropInPaths')
            if not fragment:
                raise Refused(f'{unit} is not installed')
            instance = unit.rpartition('.')[0].partition('@')[2]
            for path in [fragment, *dropins.split()]:
                if path.startswith('/run/'):
                    raise Refused(f'{path} is a temporary override that a reboot removes. Install it in /etc/systemd/system or remove it')
                for line in Path(path).read_text().splitlines():
                    if line.lstrip().startswith(('#', ';')):
                        continue
                    for place, name in RUNTIME_PATH.findall(line.replace('%i', instance)):
                        (runtime if place == 'run' else private).add(name)
        return {n for n in runtime if not n.endswith('-authorized')}, private

    def projected(self, component, name):
        """How .env yields this runtime file: (source, bytes), or None when it is not a projection."""
        if name == 'mp-shipping.env':
            source, write = 'shipping', lambda target: shipping.project(self.dotenv, target)
        else:
            role = next((r for r in scoped.COMPONENT_ROLES.get(component, ()) if scoped.ROLE_FILES[r] == name), None)
            if role is None:
                return None
            source, write = 'role:' + role, lambda target: project_env(self.dotenv, target, role)
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'projection'
            try:
                write(target)
            except (ValueError, OSError):  # may quote a setting
                raise Refused(f'.env does not yield {name}. Restore the setting, or install and activate {component} again') from None
            return source, target.read_bytes()

    def probe(self, names):
        """Databases of the staged environment files, read by the commerce runtime."""
        found = {}
        for name in names:
            result = self.run([str(self.runtime_root / '.commerce-venv/bin/python'), '-B', str(self.runtime_root / 'scripts/commerce_standing.py'),
                               str(self.run_dir / name)], text=True, capture_output=True)
            try:
                found[name] = json.loads(result.stdout)
            except ValueError:
                found[name] = dict(runtime=dict(error='RuntimeUnavailable'))
        return found

    # --- what an operator approved
    def capture(self, component):
        """Record one authorized component exactly as it is now. Refuses whatever a reboot could not rebuild."""
        texts = []
        for name in self.markers(component):
            path = self.run_dir / name
            if not os.path.lexists(path):
                raise Refused('not authorized')
            texts.append(read_marker(path))
        if len(set(texts)) != 1:
            raise Refused('The authorizations of this component differ. Activate it again')
        runtime, private = self.unit_files(component)
        running = any(self.active(u) in ('active', 'activating') for u in UNITS[component])
        files, bodies, absent, queue = {}, {}, [], sorted(runtime)
        while queue:
            name = queue.pop(0)
            if name in files or name in absent:
                continue
            path = self.run_dir / name
            if not os.path.lexists(path):
                if running:
                    absent.append(name)  # an override replaced it; the unit runs without it
                    continue
                raise Refused(f'/run/rootedops/{name} is missing. Install the component again')
            body, projection = read_private(path), self.projected(component, name)
            if projection and projection[1] != body:
                raise Refused(f'{name} differs from .env. Install and activate {component} again so that it uses the current settings')
            files[name] = dict(sha256=sha(body), source=projection[0] if projection else 'copy')
            if not projection:
                bodies[sha(body)] = body
            else:  # settings may name further runtime files
                queue += [n for place, n in RUNTIME_PATH.findall(body.decode()) if place == 'run']
        etc = {}
        for name in sorted(private):
            if (self.etc_dir / name).is_file():
                etc[name] = sha(read_private(self.etc_dir / name))
        record = dict(marker_sha256=sha(texts[0]), policy=self.policy(component, texts[0], files, etc), files=files, etc=etc, absent=absent,
                      units={u: 'running' if self.active(u) in ('active', 'activating') else 'held' for u in UNITS[component]}, recorded_at=now())
        if record['policy'] and record['policy']['place'] == 'etc':
            etc.setdefault(record['policy']['name'], record['policy']['sha256'])
        return record, bodies

    def policy(self, component, text, files, etc):
        """The policy file that this authorization approved. An empty marker approves none."""
        if not text.strip():
            if component in ('usps-label', 'usps-tracking', 'operator'):
                return None
            raise Refused('Its authorization names no policy. Activate it again')
        first = text.decode(errors='replace').splitlines()[0]
        digest = first.partition(':')[2]
        if first.partition(':')[0] != component or not re.fullmatch('[0-9a-f]{64}', digest):
            raise Refused('Its authorization belongs to another component. Activate it again')
        for name, found in files.items():
            if found['sha256'] == digest:
                return dict(place='run', name=name, sha256=digest)
        for name in [*etc, 'commerce-order.json', 'commerce-order-operator.json']:
            path = self.etc_dir / name
            if path.is_file() and sha(read_private(path)) == digest:
                return dict(place='etc', name=name, sha256=digest)
        raise Refused('Its policy changed after the activation. Review the policy and activate it again')

    def authorized(self):
        """Components with a marker. Admission and gift admission share one; its text says which."""
        found = []
        for component in UNITS:
            path = self.run_dir / self.markers(component)[0]
            if path.is_file() and (component not in ADMISSION or
                                   component == ('gift-admission' if path.read_bytes().startswith(b'gift-admission:') else 'admission')):
                found.append(component)
        return found

    def survey(self):
        """What enroll would record: (record, private copies, components that cannot be covered)."""
        components, bodies, refused = {}, {}, {}
        for component in self.authorized():
            try:
                components[component], extra = self.capture(component)
                bodies.update(extra)
            except (Refused, OSError, ValueError) as exc:
                refused[component] = str(exc) if isinstance(exc, Refused) else type(exc).__name__
        names = sorted({n for c in components.values() for n, f in c['files'].items() if f['source'] != 'copy'})
        databases = {}
        for name, found in self.probe(names).items():
            for setting, identity in found.items():
                if 'error' in identity:
                    raise Waiting(f'A database of {name} cannot be read ({identity["error"]}). Start it, then run the command again')
                databases[f'{name}:{setting}'] = identity
        return dict(version=1, machine=self.machine(), components=components, databases=databases, firewall=self.firewall()), bodies, refused

    def enroll(self, confirm=None, drop=()):
        """Review, and with the digest record, the running installation. The only way to release a fence.
        A component that is authorized or was approved earlier is left out only when drop names it."""
        with self.locked(), self.backup_lock():
            try:
                previous = self.load()
            except Refused:
                previous = None
            if self.paused(previous):
                raise Refused('An upgrade or backup that was interrupted has units paused. Run the upgrade again until it succeeds, '
                              'or hold or roll back those components, then enroll: ' + ' '.join(sorted(self.paused(previous))))
            record, bodies, refused = self.survey()
            if not record['machine'].get('machine_id') or not (record['machine'].get('serial') or record['machine'].get('macs')):
                raise Refused('This machine reports no stable identity, so a copy of it could not be told apart')
            fence = self.fenced()
            forgets = sorted(set(previous['components'] if previous else ()) - set(record['components']) - set(refused))
            lost = sorted((set(refused) | set(() if fence else forgets)) - set(drop))  # a fence revoked them on purpose
            facts = dict(machine=record['machine'], fence=fence, not_covered=refused, forgets=forgets, dropped=sorted(drop), firewall=record['firewall'],
                         databases={k: {n: v[n] for n in v if n != 'position'} for k, v in record['databases'].items()},
                         components={k: {n: v[n] for n in v if n != 'recorded_at'} for k, v in record['components'].items()})
            digest = sha(json.dumps(facts, sort_keys=True).encode())
            report = dict(ok=True, enrolled=False, enrollment_sha256=digest, releases_fence=fence, not_covered=refused,
                          firewall_tables=sorted(record['firewall']), forgets=forgets, needs_a_decision=lost,
                          components={k: v['units'] for k, v in record['components'].items()})
            if confirm is None:
                return report
            if confirm != digest:
                raise Refused('The installation differs from what was reviewed. Review it again')
            if lost:
                raise Refused('A reboot would no longer start: ' + ', '.join(lost) + '. Correct the reason that not_covered names, '
                              'or leave a component out on purpose with --drop COMPONENT')
            record.update(enrolled_at=now())
            for component, found in record['components'].items():
                if found['units'] == (before := (previous or {'components': {}})['components'].get(component, {})).get('units') and before.get('hold'):
                    found['hold'] = True
            self.keep(bodies)
            self.save(record)
            self.fence_file.unlink(missing_ok=True)
            self.note_session(staged=record['components'], started=[u for c in record['components'].values() for u, s in c['units'].items() if s == 'running'])
            for argv in (('enable', RESUME, OBSERVE), ('start', OBSERVE)):
                if self.systemctl(*argv).returncode:
                    raise Refused(f'systemctl {argv[0]} failed for the boot services. Install the host services first, then enroll again')
            return dict(report, enrolled=True)

    def keep(self, bodies):
        for digest, body in bodies.items():
            write_private(self.state_dir / 'approved' / digest, body)

    def refuse_fenced(self):
        """Called before an authorization is written."""
        reason = self.fenced()
        if reason:
            raise Refused(f'Commerce is fenced on this host ({reason}). Review the restored data, then release it with enroll')
        record = self.load()
        problem = machine_problem(record['machine'], self.machine()) if record else None
        if problem:
            raise Refused(problem + '. Fence it, review it, then enroll it')

    def record(self, component, *, keep_units=False):
        """After a reviewed activation: remember it, so that the next boot does not need another one.
        An upgrade keeps which units should run, because it has stopped some of them itself."""
        if not self.enrolled():
            return dict(survives_reboot=False, reason='This host is not enrolled. Run enroll once')
        with self.locked():
            record = self.load()
            before = record['components'].get(component)
            original = json.loads(json.dumps(record))
            for other in (ADMISSION if component in ADMISSION else (component,)):
                record['components'].pop(other, None)
            try:
                record['components'][component], bodies = self.capture(component)
                if keep_units and before:
                    record['components'][component].update(units=before['units'], hold=before.get('hold', False))
                self.keep(bodies)
                for name, found in self.probe([n for n, f in record['components'][component]['files'].items() if f['source'] != 'copy']).items():
                    for setting, identity in found.items():
                        if 'error' in identity:
                            raise Refused(f'A database of {name} cannot be read ({identity["error"]})')
                        record['databases'][f'{name}:{setting}'] = identity
            except Refused as exc:
                if keep_units:  # the earlier approval stays: if it no longer fits, the next boot and standing say why
                    self.save(original)
                    return dict(survives_reboot=False, reason=str(exc))
                record['components'].pop(component, None)
                self.save(record)
                return dict(survives_reboot=False, reason=str(exc))
            self.save(record)
            units = record['components'][component]['units']
            self.note_session(staged=[component], started=[u for u in units if self.active(u) in ('active', 'activating')])
            return dict(survives_reboot=True, units=units)

    def forget(self, components):
        """Before an authorization is removed, so that an interruption cannot leave it to the next boot."""
        components = set(components) | (set(ADMISSION) if set(components) & set(ADMISSION) else set())
        units = {u for c in components for u in UNITS[c]}
        if not self.enrolled():
            self.unlist(units)
            return
        with self.locked():
            try:
                record = self.load()
            except Refused:
                return
            for component in components:
                record['components'].pop(component, None)
            self.unlist(units, record)
            self.save(record)
            if self.session.exists():
                self.note_session(forget=components)

    def fence(self, reason):
        """Before data is replaced: no commerce unit runs now or after any reboot until enroll releases it."""
        with self.locked():
            write_private(self.fence_file, (f'{now()} {reason}'[:200] + '\n').encode())
            try:
                record = self.load()
            except Refused:
                record = None
            self.unlist({u for units in UNITS.values() for u in units}, record)
            if record:
                self.save(record)
        if self.run_dir.is_dir():
            for path in self.run_dir.glob('*-authorized'):
                path.unlink()
        self.session.unlink(missing_ok=True)
        try:
            loaded = [u for u in dict.fromkeys(u for units in UNITS.values() for u in units) if self.show(u, 'LoadState')[0] == 'loaded']
        except FileNotFoundError:
            loaded = []  # no systemd here
        for unit in loaded:
            if self.systemctl('stop', unit).returncode:
                raise Refused(f'{unit} did not stop')
        self.drain([u[:-6] + '.service' for u in loaded if u.endswith('.timer')])
        for component in ('catalog-requests', 'catalog-metadata', 'tax-metadata'):
            if UNITS[component][0] in loaded:
                self.drain(scoped.running_instances(scoped.COMPONENT_RUNTIME[component][1], lambda c: self.run(c, text=True, capture_output=True)))
        return dict(fenced=True, reason=self.fenced(), stopped=loaded)

    # --- host firewall
    def firewall(self):
        """The reviewed nftables tables of the private endpoints. A table that was added by hand is gone after a reboot."""
        try:
            listed = self.run(['nft', 'list', 'tables'], text=True, capture_output=True)
        except FileNotFoundError:
            return {}
        names = re.findall(r'^table (inet rootedops_[a-z0-9_]+)$', listed.stdout, re.M) if not listed.returncode else []
        return {n: self.run(['nft', '-s', 'list', 'table', *n.split()], text=True, capture_output=True).stdout for n in names}

    def restore_firewall(self, record):
        present = self.firewall()
        for name, text in record.get('firewall', {}).items():
            if name not in present and self.run(['nft', '-f', '-'], input=text, text=True, capture_output=True).returncode:
                raise Refused(f'The reviewed firewall table {name} cannot be restored')

    # --- pause and continue
    def change(self, component, state):
        if not self.enrolled():
            raise Refused('This host is not enrolled. Run enroll once')
        with self.locked():
            record = self.load()
            if component not in record['components']:
                raise Refused(f'{component} has no standing authorization. Activate it first')
            if state == 'held':  # first the record: an interruption leaves the component off
                record['components'][component].update(units=dict.fromkeys(UNITS[component], 'held'), hold=True)
                self.unlist(UNITS[component], record)
                self.save(record)
                for unit in UNITS[component]:
                    if self.systemctl('stop', unit).returncode:
                        raise Refused(f'{unit} did not stop')
                return dict(component=component, held=True, note='It stays off across reboots until resume. Work that had started finishes by itself')
            units = [u for u, s in record['components'][component]['units'].items() if s == 'held'] or list(UNITS[component])
            record['components'][component].update(units=dict.fromkeys(UNITS[component], 'running'), hold=False)
            self.save(record)
            found = self.read_session()
            write_private(self.session, json.dumps(dict(found, started=sorted(set(found['started']) - set(units)))).encode())
        return self.resume([component])

    def deployment(self, timers=None):
        """Timers that a deployment stopped before it changed anything. They stay off, also after a reboot, until one succeeds."""
        if not self.enrolled():
            return []
        with self.locked():
            record = self.load()
            if timers is not None:
                record.pop('deployment', None)
                if timers:
                    record['deployment'] = dict(timers=sorted(timers), since=now())
                self.save(record)
                if not timers:  # it started them again
                    self.note_session(started=[u for c in record['components'].values() for u in c['units'] if self.active(u) == 'active'])
            return (record.get('deployment') or {}).get('timers', [])

    # --- renewed settings (commerce_projection_refresh.py)
    def expect(self, component, files, marker_sha256, stopped):
        """Before an upgrade renews settings: record what they will be, and the endpoints that it stops meanwhile."""
        if not self.enrolled():
            return
        with self.locked():
            record = self.load()
            found = record['components'].get(component)
            if not found:
                return  # running, but not covered; status says so
            for name, digest in files.items():
                if name in found['files']:
                    found['files'][name]['sha256'] = digest
                if found['policy'] and found['policy'] == dict(found['policy'], place='run', name=name):
                    found['policy']['sha256'] = digest
            if marker_sha256:
                found['marker_sha256'] = marker_sha256
            record['endpoints'] = sorted(set(record.get('endpoints', [])) | set(stopped))
            self.save(record)

    def stopped_endpoints(self):
        """Endpoints that an upgrade stopped and has not started again. One that is held or revoked is not listed."""
        return self.load().get('endpoints', []) if self.enrolled() else []

    def endpoints_started(self, units):
        with self.locked():
            record = self.load()
            record['endpoints'] = sorted(set(record.get('endpoints', [])) - set(units))
            self.save(record)
            self.note_session(started=units)

    def observe(self):
        """Follow plain systemctl start and stop, and rm of a marker. Runs at shutdown, before the units stop."""
        if not self.enrolled():
            return dict(observed=False)
        with self.locked():
            record = self.load()
            if self.fenced() or machine_problem(record['machine'], self.machine()):
                return dict(observed=False)
            session, changes = self.read_session(), {}
            paused = self.paused(record)
            for component, found in list(record['components'].items()):
                if component not in session['staged']:
                    continue  # this boot never got to it: that says nothing about what the operator wants
                if not all((self.run_dir / m).is_file() for m in self.markers(component)):
                    del record['components'][component]
                    changes[component] = 'authorization was removed'
                    continue
                for unit, wanted in found['units'].items():
                    state = self.active(unit)
                    if state in ('active', 'activating') and wanted != 'running' and not found.get('hold'):
                        found['units'][unit] = changes[unit] = 'running'
                    elif state == 'inactive' and wanted == 'running' and unit in session['started'] and unit not in paused:
                        found['units'][unit] = changes[unit] = 'held'
            for key, identity in self.current_databases(record).items():
                if 'error' not in identity and self.database_problem(record, key, identity) is None:
                    record['databases'][key] = identity
            self.save(record)
            self.note_session(started=[u for c in record['components'].values() for u, s in c['units'].items() if s == 'running' and self.active(u) in ('active', 'activating')])
            return dict(observed=True, changes=changes)

    # --- databases
    def current_databases(self, record, components=None):
        names = sorted({n for c, r in record['components'].items() if components is None or c in components
                        for n, f in r['files'].items() if f['source'] != 'copy' and (self.run_dir / n).is_file()})
        return {f'{name}:{setting}': identity for name, found in self.probe(names).items() for setting, identity in found.items()}

    @staticmethod
    def database_problem(record, key, found):
        recorded = record['databases'].get(key)
        if recorded is None:
            return f'{key.partition(":")[2]} was not reviewed'
        if any(found[n] != recorded[n] for n in ('database', 'database_oid', 'system_identifier')):
            return 'A database was replaced or restored since the last approval'
        if found['position'] and recorded['position'] and int(found['position']) < int(recorded['position']):
            return 'A database is older than when commerce last used it. It was probably restored'
        return None

    # --- after a boot
    def problems(self, component, record):
        """Differences between the approved component and what this host would run now. Starts and changes nothing."""
        found = []
        for name, wanted in record['files'].items():
            try:
                if wanted['source'] == 'copy':
                    body = read_private(self.state_dir / 'approved' / wanted['sha256'])
                else:
                    body = self.projected(component, name)[1]
                if sha(body) != wanted['sha256']:
                    found.append(f'{name} in .env changed' if wanted['source'] != 'copy' else f'The approved copy of {name} is damaged')
            except (Refused, OSError) as exc:
                found.append(str(exc) if isinstance(exc, Refused) else f'The approved copy of {name} is missing')
        for name, digest in record['etc'].items():
            try:
                if sha(read_private(self.etc_dir / name)) != digest:
                    found.append(f'{name} changed')
            except (Refused, OSError):
                found.append(f'{name} is missing or not private')
        try:
            runtime, _ = self.unit_files(component)
            if runtime - set(record['files']) - set(record['absent']):
                found.append('Its installed unit names another runtime file')
        except (Refused, OSError) as exc:
            found.append(str(exc) if isinstance(exc, Refused) else 'Its installed unit cannot be read')
        return found

    def stage(self, component, record):
        """Write the runtime files and the authorization, through the same checks as a manual activation."""
        import deploy_commerce_release_b as deploy
        for name, wanted in record['files'].items():
            body = (read_private(self.state_dir / 'approved' / wanted['sha256']) if wanted['source'] == 'copy' else self.projected(component, name)[1])
            if sha(body) != wanted['sha256']:
                raise Refused(f'{name} changed')
            write_private(self.run_dir / name, body)
        names, policy = self.markers(component), record['policy']
        if policy is None:
            texts = [b'']
        else:
            place = self.run_dir if policy['place'] == 'run' else self.etc_dir
            try:
                deploy.activate_component(component, self.run_dir, place / policy['name'], policy['sha256'], etc_dir=self.etc_dir,
                                          runtime_root=self.runtime_root, run=self.run)
            except (ValueError, OSError) as exc:
                self.revoke(names)
                if component == 'stock' and str(exc).startswith(('The stock publication target could not', 'Stock publication refused: WordPress')):
                    raise Waiting('WordPress or the MushroomProcess database is not ready') from None
                raise Refused(str(exc) if isinstance(exc, ValueError) else 'Its policy cannot be read') from None
            texts = [(self.run_dir / n).read_bytes() for n in names]
        if {sha(t) for t in texts} != {record['marker_sha256']}:
            self.revoke(names)
            raise Refused('It would reach another target than the approved one')
        if policy is None:
            for name in names:
                write_private(self.run_dir / name, b'')

    def revoke(self, names):
        for name in names:
            (self.run_dir / name).unlink(missing_ok=True)

    def backup_lock(self):
        """Not while a backup or a deployment runs: both stop units on purpose. Held only while this starts units."""
        import commerce_credentials as credentials
        parent = os.environ.get('LOCAL_STAGING_PARENT') or credentials.settings(credentials.read(self.dotenv)[0]).get('LOCAL_STAGING_PARENT', '').strip('\'"')
        path = Path(parent or '/var/tmp/rootedops-backups') / '.rootedops-backup.lock'
        if not path.is_file():
            return contextlib.nullcontext()
        handle = path.open()
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise Waiting('A backup or deployment is running') from None
        return handle

    def resume(self, components=None):
        """One attempt. Safe to repeat: a component that this boot already staged and started is left alone."""
        report = dict(ok=False, at=now(), started=[], held=[], waiting={}, refused={})
        if not self.enrolled():
            return dict(report, ok=True, enrolled=False)
        try:
            with self.locked():
                record = self.load()
                if self.fenced():
                    return self.finish(dict(report, ok=components is None, fenced=self.fenced()))
                problem = machine_problem(record['machine'], self.machine())
                if problem:
                    raise Refused(problem + '. Nothing was started')
                self.run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                self.run_dir.chmod(0o700)
                self.restore_firewall(record)  # before a private endpoint listens
                with self.backup_lock():
                    for component in [c for c in UNITS if c in record['components'] and (components is None or c in components)]:
                        try:
                            self.resume_component(component, record, report)
                        except Waiting as exc:
                            report['waiting'][component] = str(exc)
                        except Refused as exc:
                            report['refused'][component] = str(exc)
                    self.save(record)
        except Waiting as exc:
            report['waiting']['all'] = str(exc)
        except Refused as exc:
            report['refused']['all'] = str(exc)
        return self.finish(dict(report, ok=not report['waiting'] and not report['refused']))

    def resume_component(self, component, record, report):
        found, session = record['components'][component], self.read_session()
        wanted = [u for u, s in found['units'].items() if s == 'running']
        if component in session['staged'] and set(wanted) <= set(session['started']):
            return  # done earlier in this boot; whoever stopped it since then meant it
        if component not in session['staged'] or not all((self.run_dir / m).is_file() for m in self.markers(component)):
            problems = self.problems(component, found)
            if problems:
                raise Refused('; '.join(problems) + '. Review the change, activate the component again, then run enroll')
            for name, wanted_file in found['files'].items():  # the database check needs the projection, never the authorization
                if wanted_file['source'] != 'copy':
                    write_private(self.run_dir / name, self.projected(component, name)[1])
            for key, identity in self.current_databases(record, [component]).items():
                if 'error' in identity:
                    raise Waiting(f'A database is not ready ({identity["error"]})')
                problem = self.database_problem(record, key, identity)
                if problem:
                    raise Refused(problem + '. Review the data, then fence and enroll')
                record['databases'][key] = identity
            self.stage(component, found)
            self.note_session(staged=[component])
        interrupted = set((record.get('deployment') or {}).get('timers', [])) | set(record.get('endpoints', []))
        for unit in found['units']:
            if unit not in wanted:
                report['held'].append(unit)
            elif unit in interrupted:
                raise Refused('A deployment was interrupted. Run it again; it starts this timer when it succeeds')
            elif self.systemctl('start', unit).returncode or self.active(unit) not in ('active', 'activating'):
                raise Waiting(f'{unit} did not start')
            else:
                self.note_session(started=[unit])
                report['started'].append(unit)

    def finish(self, report):
        if self.run_dir.is_dir():
            write_private(self.run_dir / 'commerce-resume.json', json.dumps(report).encode())
        return report

    # --- report
    def status(self):
        """What the next reboot would do, and what needs attention. Reads only."""
        attention, components, record = [], {}, None
        fence = self.fenced()
        try:
            record = self.load()
            problem = machine_problem(record['machine'], self.machine()) if record else None
        except Refused as exc:
            problem = str(exc)
        marked = self.authorized()
        if problem:
            attention.append(problem)
        if fence:
            attention.append(f'Commerce is fenced ({fence}). Review the restored data, then release it with enroll')
        elif record is None and marked and not problem:
            attention.append('A reboot would stop commerce: this host is not enrolled. Run enroll')
        for component, found in (record['components'] if record else {}).items():
            problems, states = self.problems(component, found), {u: self.active(u) for u in found['units']}
            if component not in marked:
                problems.append('Its authorization is missing')
            for unit, state in states.items():
                running = state in ('active', 'activating')
                if running != (found['units'][unit] == 'running'):
                    problems.append(f'{unit} is {"running, but a reboot would leave it off" if running else "not running, but should"}. '
                                    f'Use resume or hold --component {component}')
            components[component] = dict(units=found['units'], states=states, problems=problems)
            attention += [f'{component}: {p}' for p in problems]
        if record and not fence:
            attention += [f'{c}: a reboot would leave it off. Run enroll' for c in marked if c not in record['components']]
            for unit in (*BOOT_UNITS, 'docker.service'):
                if self.show(unit, 'UnitFileState')[0] != 'enabled':
                    attention.append(f'{unit} is not enabled' + ('' if unit == 'docker.service' else '. Run enroll'))
            if (record.get('deployment') or {}).get('timers') or record.get('endpoints'):
                attention.append('A deployment was interrupted. Run it again')
        try:
            last = json.loads((self.run_dir / 'commerce-resume.json').read_text())
        except (OSError, ValueError):
            last = None
        attention += [f'{u} is running, but nothing starts it after a reboot' for u in self.uncovered(set(marked) | set(components))]
        return dict(enrolled=record is not None, fenced=fence, components=components, last_resume=last,
                    authorized=marked, attention=attention, ok=not attention)

    def uncovered(self, covered):
        """Running commerce units outside this record that no boot target, timer or socket starts."""
        listed = self.systemctl('list-units', '--plain', '--no-legend', '--state=active', 'rootedops-*', 'dank-*').stdout
        known = {u for c in covered for u in (*UNITS[c], *self.services(c))} | set(BOOT_UNITS)
        found = []
        for unit in [line.split()[0] for line in listed.splitlines() if line.strip()]:
            if unit in known:
                continue
            state, triggered, kind = self.show(unit, 'UnitFileState', 'TriggeredBy', 'Type')
            if unit.endswith(('.service', '.timer', '.socket')) and state in ('static', 'disabled', 'transient', '') and not triggered and kind != 'oneshot':
                found.append(unit)
        return found


if __name__ == '__main__':
    print(json.dumps(probe(sys.argv[1])))
