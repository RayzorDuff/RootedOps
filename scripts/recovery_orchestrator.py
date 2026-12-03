#!/usr/bin/env python3
"""Persistent, explicitly authorized isolated recovery phase controller.

No shell commands, background AI service, production mode, or destructive retry.
The worker runs existing recovery programs inside the selected target.
"""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid

PHASES = ('launch', 'identity', 'inputs', 'clean', 'images', 'preflight', 'restore',
          'audit', 'startup', 'readiness', 'application', 'evidence', 'shutdown')
REQUIRED = ('host_recovery.py', 'full_restore.py', 'recovery_bundle.py',
            'recovery_acceptance.py', 'recovery_worker.py', 'recovery_orchestrator.py')
RETRYABLE = {'service_starting'}
GUEST_SLOTS = Path('/var/lib/rootedops-recovery-guest-slot')


class Blocked(Exception):
    def __init__(self, category):
        self.category = category
        super().__init__(category)


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        while data := f.read(1024 * 1024):
            h.update(data)
    return h.hexdigest()


def seal(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def private_dir(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077:
        raise Blocked('unsafe_state_permissions')
    return path


def read(path):
    path = Path(path)
    if path.is_symlink() or path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077:
        raise Blocked('unsafe_state_permissions')
    try:
        return json.loads(path.read_text())
    except (ValueError, UnicodeError):
        raise Blocked('corrupt_receipt') from None


def write(path, value, exclusive=False):
    path = Path(path)
    if exclusive and path.exists():
        raise Blocked('evidence_already_exists')
    # All callers hold the run/target lock; never overwrite immutable receipts.
    tmp = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, sort_keys=True, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if exclusive:
            os.link(tmp, path)
            tmp.unlink()
        else:
            os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if tmp.exists():
            tmp.unlink()


@contextmanager
def locked(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if os.fstat(fd).st_uid != os.geteuid() or os.fstat(fd).st_mode & 0o077:
            raise Blocked('unsafe_state_permissions')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Blocked('controller_or_target_busy') from None
        yield
    finally:
        os.close(fd)


def process_identity(pid):
    try:
        stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        if stat[0] == 'Z':
            return None
        return {'pid': pid, 'start_ticks': stat[19],
                'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except OSError:
        return None


def active(identity):
    return bool(identity and process_identity(identity['pid']) == identity)


def repository_seal(repo):
    repo = Path(repo).resolve()
    try:
        revision = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
        if subprocess.run(['git', '-C', str(repo), 'diff', '--quiet', 'HEAD', '--'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            raise Blocked('repository_changed')
        paths = subprocess.check_output(['git', '-C', str(repo), 'ls-files', '-z']).decode().split('\0')
        # Pin all tracked source, not just imported entry points.
        files = {p: digest(repo / p) for p in paths if p and (repo / p).is_file()}
        for p in REQUIRED:
            if 'scripts/' + p not in files:
                raise Blocked('missing_recovery_predecessor')
        return {'revision': revision, 'files': files}
    except subprocess.SubprocessError:
        raise Blocked('repository_unavailable') from None


def safe_path(value):
    return isinstance(value, str) and value.startswith('/') and '..' not in Path(value).parts and '\n' not in value


def validate_plan(plan):
    if not isinstance(plan, dict):
        raise Blocked('invalid_plan')
    if plan.get('format') != 1 or plan.get('scope') != 'isolated-rehearsal' or plan.get('authorized') is not True:
        raise Blocked('explicit_isolated_authorization_required')
    candidates = plan.get('candidates', [])
    if not isinstance(candidates, list) or any(not isinstance(c, dict) for c in candidates):
        raise Blocked('invalid_candidates')
    if not candidates or len(candidates) > 16:
        raise Blocked('invalid_candidates')
    identities, names, containers, sockets = set(), set(), set(), set()
    for c in candidates:
        if not re.fullmatch('[a-z0-9][a-z0-9-]{0,47}', c.get('id', '')) or c['id'] in names:
            raise Blocked('invalid_candidate_identity')
        names.add(c['id'])
        if c.get('workload', 'full-stack') not in ('full-stack', 'orchestration-fixture'):
            raise Blocked('unsupported_acceptance_workload')
        if c.get('workload') == 'orchestration-fixture' and (
                c.get('application_checks') != [{'script':'scripts/recovery_fixture_worker.py'}]
                or c.get('startup_checks') or c.get('readiness_checks')):
            raise Blocked('fixed_fixture_workload_does_not_run_application_hooks')
        if not re.fullmatch('[a-f0-9]{32}', c.get('machine_id', '')) or c['machine_id'] in identities:
            raise Blocked('distinct_target_identities_required')
        identities.add(c['machine_id'])
        if not re.fullmatch('[a-f0-9]{64}', c.get('manifest_sha256', '')) or not re.fullmatch('[a-f0-9]{64}', c.get('inventory_sha256', '')):
            raise Blocked('input_identity_required')
        for field in ('backup', 'environment', 'worker_state', 'repository'):
            if not safe_path(c.get(field)):
                raise Blocked('absolute_private_paths_required')
        if not re.fullmatch('[a-zA-Z0-9.-]+', c.get('source_site', '')):
            raise Blocked('invalid_source_site')
        if not isinstance(c.get('application_checks'), list) or not c.get('application_checks'):
            raise Blocked('application_acceptance_required')
        for group in ('startup_checks', 'readiness_checks', 'application_checks'):
            if not isinstance(c.get(group, []), list) or any(not isinstance(check, dict) for check in c.get(group, [])):
                raise Blocked('invalid_acceptance_checks')
            for check in c.get(group, []):
                if group == 'readiness_checks' and check.get('read_only') is not True:
                    raise Blocked('readiness_retry_requires_read_only_probe')
                script = check.get('script', '')
                if group == 'application_checks' and script == 'scripts/recovery_http_acceptance.py':
                    raise Blocked('http_availability_is_not_application_acceptance')
                if not re.fullmatch(r'scripts/[a-zA-Z0-9_./-]+\.(py|sh)', script) or '..' in Path(script).parts:
                    raise Blocked('repository_check_required')
                if not isinstance(check.get('args', []), list) or any(not isinstance(a, str) or '\0' in a for a in check.get('args', [])):
                    raise Blocked('invalid_check_arguments')
        transport = c.get('transport', {'kind': 'local'})
        if not isinstance(transport, dict) or transport.get('kind') not in ('local', 'qga'):
            raise Blocked('unsupported_transport')
        for setting, default in (('guest_start_timeout', 1800), ('guest_shutdown_timeout', 300)):
            if type(c.get(setting, default)) is not int or not 1 <= c.get(setting, default) <= 86400:
                raise Blocked('invalid_guest_wait_interval')
        if transport['kind'] == 'qga':
            if c.get('shutdown') is not True:
                raise Blocked('sequential_guests_require_verified_shutdown')
            if not safe_path(transport.get('socket')) or not re.fullmatch('[0-9a-f]{64}', transport.get('container_id', '')):
                raise Blocked('invalid_guest_socket_or_container')
            if transport['container_id'] in containers or transport['socket'] in sockets:
                raise Blocked('distinct_guest_endpoints_required')
            containers.add(transport['container_id']); sockets.add(transport['socket'])
            if not isinstance(transport.get('writable_mounts', []), list) or any(
                    not isinstance(m, dict) for m in transport.get('writable_mounts', [])):
                raise Blocked('invalid_guest_writable_mount_contract')
            for mount in transport.get('writable_mounts', []):
                if not safe_path(mount.get('source')) or mount['source'] in ('/', '/home', '/root', '/etc', '/run', '/var/run', '/var/lib/docker') or not safe_path(mount.get('destination')):
                    raise Blocked('invalid_guest_writable_mount_contract')
            if not transport.get('read_only_mounts') or any(not safe_path(x) for x in transport['read_only_mounts']):
                raise Blocked('guest_read_only_mount_contract_required')
        if c.get('shutdown', False) and transport['kind'] != 'qga':
            raise Blocked('host_shutdown_forbidden')
        disk_floor = 16 * 1024**2 if c.get('workload') == 'orchestration-fixture' else 20 * 1024**3
        if int(c.get('min_free_bytes', 20 * 1024**3)) < disk_floor or int(c.get('min_available_memory', 512 * 1024**2)) < 1:
            raise Blocked('resource_guard_cannot_be_relaxed')
    return plan


def prepare(config, repo, state_root, authorized):
    if not authorized:
        raise Blocked('explicit_isolated_authorization_required')
    plan = json.loads(Path(config).read_text())
    if not isinstance(plan, dict):
        raise Blocked('invalid_plan')
    plan.setdefault('format', 1)
    plan.setdefault('scope', 'isolated-rehearsal')
    plan['authorized'] = True
    validate_plan(plan)
    source = repository_seal(repo)
    for c in plan['candidates']:
        for group in ('startup_checks', 'readiness_checks', 'application_checks'):
            if any(x['script'] not in source['files'] for x in c.get(group, [])):
                raise Blocked('untracked_acceptance_check')
    plan.update(run_id=uuid.uuid4().hex, repository=str(Path(repo).resolve()), source=source)
    root = private_dir(state_root)
    run = private_dir(root / plan['run_id'])
    write(run / 'plan.json', plan, exclusive=True)
    write(run / 'state.json', {'format': 1, 'run_id': plan['run_id'], 'plan_seal': seal(plan),
          'created': now(), 'status': 'prepared', 'completed': [], 'attempts': {},
          'phase': None, 'candidate': None, 'controller': None, 'last_failure': None,
          'next_action': 'start'}, exclusive=True)
    return run


class Transport:
    """QGA calls only reap their own short-lived status queries, never foreign PIDs."""
    def __init__(self, plan, candidate):
        self.plan, self.c = plan, candidate
        self.kind = candidate.get('transport', {'kind': 'local'})['kind']
        self.children = []

    def qga(self, execute, arguments=None):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(30)
            s.connect(self.c['transport']['socket'])
            f = s.makefile('rb')
            token = uuid.uuid4().int & ((1 << 63) - 1)
            s.sendall(b'\xff' + json.dumps({'execute': 'guest-sync-delimited', 'arguments': {'id': token}}).encode() + b'\n')
            while True:
                line = f.readline(1024 * 1024).split(b'\xff')[-1]
                try:
                    if json.loads(line).get('return') == token:
                        break
                except ValueError:
                    pass
                if not line:
                    raise Blocked('guest_transport_unavailable')
            s.sendall(json.dumps({'execute': execute, 'arguments': arguments or {}}).encode() + b'\n')
            if execute == 'guest-shutdown':
                # QGA sends no success reply. The caller verifies actual VM exit.
                return None
            data = json.loads(f.readline(1024 * 1024))
            if 'error' in data:
                raise Blocked('guest_transport_error')
            return data['return']

    def container_state(self):
        if self.kind != 'qga':
            raise Blocked('host_shutdown_forbidden')
        data = json.loads(subprocess.check_output(
            ['docker', 'inspect', self.c['transport']['container_id']], stderr=subprocess.DEVNULL))[0]
        expected = self.c['transport']
        if data['Id'] != expected['container_id'] or data['HostConfig']['NetworkMode'] != 'none':
            raise Blocked('guest_identity_or_isolation_changed')
        if set(data.get('NetworkSettings', {}).get('Networks', {})) - {'none'}:
            raise Blocked('guest_identity_or_isolation_changed')
        if data['HostConfig'].get('RestartPolicy', {}).get('Name', 'no') not in ('no', ''):
            raise Blocked('guest_automatic_restart_forbidden')
        mounts = data['Mounts']
        if any(m['Destination'].endswith('docker.sock') or str(m.get('Source', '')).endswith('docker.sock') or m.get('Source') == '/' for m in mounts):
            raise Blocked('guest_host_socket_forbidden')
        for destination in expected['read_only_mounts']:
            found = [m for m in mounts if m['Destination'] == destination]
            if len(found) != 1 or found[0].get('RW') is not False:
                raise Blocked('guest_read_only_mount_contract_changed')
        writable = {m['destination']: m['source'] for m in expected.get('writable_mounts', [])}
        if len(mounts) != len(expected['read_only_mounts']) + len(writable):
            raise Blocked('unexpected_guest_mount')
        for m in mounts:
            if m['Destination'] in writable and (m.get('Source') != writable[m['Destination']] or m.get('RW') is not True):
                raise Blocked('guest_writable_mount_contract_changed')
        if {m['Destination'] for m in mounts} != set(expected['read_only_mounts']) | set(writable):
            raise Blocked('unexpected_guest_mount')
        return {'running': data['State']['Running'], 'status': data['State']['Status'], 'exit_code': data['State']['ExitCode'],
                'oom': data['State']['OOMKilled']}

    def request(self, action, phase, attempt):
        return {'action': action, 'phase': phase, 'attempt': attempt, 'run_id': self.plan['run_id'],
                'plan_seal': seal(self.plan), 'source': self.plan['source'], 'candidate': self.c}

    def argv(self):
        name = 'recovery_fixture_worker.py' if self.c.get('workload') == 'orchestration-fixture' else 'recovery_worker.py'
        return ['/usr/bin/python3', self.c['repository'] + '/scripts/' + name]

    def invoke(self, action, phase, attempt):
        payload = json.dumps(self.request(action, phase, attempt)).encode()
        if self.kind == 'local':
            if action == 'run':
                p = subprocess.Popen(self.argv(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
                p.stdin.write(payload); p.stdin.close()
                self.children.append(p)
                return {'worker_pid': p.pid}
            p = subprocess.run(self.argv(), input=payload, capture_output=True)
            if p.returncode:
                raise Blocked('worker_query_failed')
            return json.loads(p.stdout)
        if not self.container_state()['running']:
            raise Blocked('guest_not_running')
        args = {'path': self.argv()[0], 'arg': self.argv()[1:],
                'input-data': base64.b64encode(payload).decode(), 'capture-output': action != 'run'}
        child = self.qga('guest-exec', args)
        if action == 'run':
            return {'guest_pid': child['pid']}
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            status = self.qga('guest-exec-status', {'pid': child['pid']})
            if status['exited']:
                if status.get('exitcode') != 0 or status.get('out-truncated'):
                    raise Blocked('worker_query_failed')
                return json.loads(base64.b64decode(status.get('out-data', '')))
            time.sleep(.2)
        raise Blocked('worker_query_timeout')

    def bootstrap_ready(self):
        # Guest Agent may start before cloud-init mounts the sealed source. This
        # short read-only probe can be repeated without dispatching a phase.
        code = ("import pathlib,sys; r=pathlib.Path(sys.argv[1]); "
                "ok=(pathlib.Path('/etc/machine-id').read_text().strip()==sys.argv[2] "
                "and r.is_file() and pathlib.Path(sys.argv[3]).is_file() "
                "and pathlib.Path(sys.argv[3]).read_text().strip()==sys.argv[4]); "
                "sys.exit(0 if ok else 1)")
        child = self.qga('guest-exec', {'path':'/usr/bin/python3', 'arg':['-c',code,
                         self.argv()[-1],self.c['machine_id'],
                         str(Path(self.c['environment']) / ('ORCHESTRATION_FIXTURE' if self.c.get('workload')=='orchestration-fixture' else 'TEST_ENVIRONMENT')),
                         'synthetic-only-v1' if self.c.get('workload')=='orchestration-fixture' else 'rootedops-full-test'], 'capture-output':True})
        deadline=time.monotonic()+60
        while time.monotonic()<deadline:
            result=self.qga('guest-exec-status',{'pid':child['pid']})
            if result['exited']:return result.get('exitcode')==0
            time.sleep(.2)
        raise Blocked('guest_bootstrap_probe_timeout')

    def launch(self):
        subprocess.run(['docker', 'start', self.c['transport']['container_id']],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

    def shutdown(self):
        if self.kind != 'qga':
            raise Blocked('host_shutdown_forbidden')
        # Success is the later observed QEMU exit, not acceptance of this request.
        self.qga('guest-shutdown', {'mode': 'powerdown'})


def receipt_ok(receipt, plan, c, phase, attempt):
    if not isinstance(receipt, dict) or any(receipt.get(k) != v for k, v in {
            'run_id': plan['run_id'], 'plan_seal': seal(plan), 'candidate': c['id'],
            'machine_id': c['machine_id'], 'phase': phase, 'attempt': attempt}.items()):
        raise Blocked('receipt_identity_mismatch')
    if receipt.get('status') not in ('passed', 'failed') or not isinstance(receipt.get('exit_code'), int):
        raise Blocked('corrupt_receipt')
    if receipt['status'] == 'passed' and receipt['exit_code'] != 0:
        raise Blocked('corrupt_receipt')
    return receipt


class Controller:
    def __init__(self, run, factory=Transport, poll=2):
        self.run = private_dir(run)
        self.plan = validate_plan(read(self.run / 'plan.json'))
        self.state = read(self.run / 'state.json')
        expected = {c['id'] + ':' + phase for c in self.plan['candidates'] for phase in PHASES}
        if (not isinstance(self.state, dict) or self.state.get('run_id') != self.plan.get('run_id')
                or not isinstance(self.state.get('completed'), list)
                or any(not isinstance(key, str) or key not in expected for key in self.state['completed'])
                or len(set(self.state['completed'])) != len(self.state['completed'])
                or not isinstance(self.state.get('attempts'), dict)
                or any(key not in expected or type(value) is not int or not 1 <= value <= 3
                       for key, value in self.state['attempts'].items())):
            raise Blocked('corrupt_controller_state')
        if self.state['plan_seal'] != seal(self.plan):
            raise Blocked('plan_changed')
        self.factory, self.poll = factory, poll

    def save(self):
        write(self.run / 'state.json', self.state)

    def fail(self, category):
        self.state.update(status='blocked', last_failure=category,
                          next_action='inspect_private_evidence_then_explicit_resume', updated=now())
        self.save()

    def execute(self, resume=False):
        with locked(self.run / 'controller.lock'):
            # Objects may have been constructed before another controller ran.
            # The lock protects the read as well as every subsequent write.
            fresh = Controller(self.run, self.factory, self.poll)
            self.plan, self.state = fresh.plan, fresh.state
            if active(self.state.get('controller')):
                raise Blocked('controller_or_target_busy')
            try:
                if repository_seal(self.plan['repository']) != self.plan['source']:
                    raise Blocked('repository_changed')
            except Blocked as exc:
                self.fail(exc.category)
                return
            if resume and (self.run / 'STOP').exists():
                (self.run / 'STOP').unlink()
            self.state.update(controller=process_identity(os.getpid()), status='running')
            self.save()
            try:
                for c in self.plan['candidates']:
                    # Lock is held across ALL phases, including controller reattachment.
                    locks = private_dir(self.run.parent / 'targets')
                    with locked(locks / c['machine_id']), self.guest_slot(c):
                        self.candidate(c)
                self.state.update(status='passed', next_action='report', completed_at=now(), last_failure=None)
            except (Blocked, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                if isinstance(exc, Blocked) and exc.category == 'boundary_stop':
                    self.state.update(status='stopped', next_action='resume')
                else:
                    self.fail(exc.category if isinstance(exc, Blocked) else 'invalid_or_unavailable_state')
                return
            finally:
                self.state['controller'] = None
                self.save()

    @contextmanager
    def guest_slot(self, c):
        if c.get('transport', {}).get('kind') != 'qga':
            yield
            return
        # Fixed host-wide location, independent of caller-selected state_root.
        # A killed controller releases flock, but NOT this durable reservation.
        root = private_dir(GUEST_SLOTS)
        with locked(root / 'slot.lock'):
            owner = root / 'owner.json'
            binding = {'run_id': self.plan['run_id'], 'plan_seal': seal(self.plan),
                       'container_id': c['transport']['container_id']}
            if c['id'] + ':shutdown' in self.state['completed']:
                self.verify_saved(c['id'] + ':shutdown')
                if self.factory(self.plan, c).container_state()['running']:
                    raise Blocked('accepted_guest_running_again')
                if owner.exists() and read(owner) == binding:
                    owner.unlink()
                yield
                return
            if owner.exists() and read(owner) != binding:
                raise Blocked('another_guest_reserved_preserve_and_review')
            if not owner.exists():
                write(owner, binding, exclusive=True)
            yield
            if c['id'] + ':shutdown' in self.state['completed']:
                self.verify_saved(c['id'] + ':shutdown')
                # Observe the actual pinned container even when replaying saved
                # phases; a later manual start must not free the reservation.
                state = self.factory(self.plan, c).container_state()
                if state['running']:
                    raise Blocked('accepted_guest_running_again')
                owner.unlink()
                fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)

    def candidate(self, c):
        transport = self.factory(self.plan, c)
        for phase_index, phase in enumerate(PHASES):
            self.state['phase_prerequisites'] = [c['id'] + ':' + PHASES[phase_index - 1]] if phase_index else []
            if not phase_index:
                candidate_index = self.plan['candidates'].index(c)
                if candidate_index:
                    self.state['phase_prerequisites'] = [self.plan['candidates'][candidate_index - 1]['id'] + ':shutdown']
            key = c['id'] + ':' + phase
            self.state.update(candidate=c['id'], phase=phase, updated=now())
            self.save()
            if key in self.state['completed']:
                self.verify_saved(key)
                continue
            if (self.run / 'STOP').exists():
                self.state.update(status='stopped', next_action='resume', controller=None)
                self.save()
                raise Blocked('boundary_stop')
            if phase == 'launch':
                if c.get('transport', {'kind': 'local'})['kind'] == 'qga':
                    self.launch(c, transport, key)
                else:
                    self.complete(key, {'status': 'not_requested', 'phase': phase})
                continue
            if phase == 'shutdown':
                if c.get('shutdown'):
                    self.shutdown(c, transport, key)
                else:
                    self.complete(key, {'status': 'not_requested', 'phase': phase})
                continue
            attempt = self.state['attempts'].get(key, 0)
            startup_deadline = None
            while True:
                if attempt:
                    observation = transport.invoke('inspect', phase, attempt)
                else:
                    observation = {'status': 'absent'}
                if observation['status'] == 'absent':
                    if attempt:
                        # An acknowledged fresh process can exist before its
                        # private startup metadata is published. Observe briefly;
                        # never redispatch. Resumed uncertainty has no grace.
                        if startup_deadline is not None and time.monotonic() < startup_deadline:
                            time.sleep(self.poll)
                            continue
                        raise Blocked('interrupted_phase_requires_review')
                    attempt = 1
                    self.dispatch(key, transport, phase, attempt)
                    startup_deadline = time.monotonic() + 30
                elif observation['status'] == 'running':
                    pass  # Worker identity is checked by the worker status endpoint.
                elif observation['status'] == 'complete':
                    result = receipt_ok(observation['receipt'], self.plan, c, phase, attempt)
                    if 'resources' in result:
                        self.state['resources'] = result['resources']
                        self.state['resources_observed_at'] = result.get('completed', now())
                    if result['status'] == 'passed':
                        self.complete(key, result)
                        break
                    failure_name = key + f'.failure-attempt-{attempt}.json'
                    failure_path = self.run / failure_name
                    if failure_path.exists():
                        if read(failure_path) != result:
                            raise Blocked('receipt_changed')
                    else:
                        write(failure_path, result, exclusive=True)
                    self.state['last_failure_receipt'] = failure_name
                    self.state['private_diagnostic'] = result.get('diagnostic')
                    self.save()
                    # Only reviewed readiness probes can request this bounded retry.
                    if (phase == 'readiness' and result.get('classification') in RETRYABLE
                            and attempt < 3):
                        retry_path = self.run / (key + f'.attempt-{attempt}.json')
                        if retry_path.exists():
                            if read(retry_path) != result:
                                raise Blocked('receipt_changed')
                        else:
                            write(retry_path, result, exclusive=True)
                        attempt += 1
                        time.sleep(self.poll)
                        self.dispatch(key, transport, phase, attempt)
                        startup_deadline = time.monotonic() + 30
                    else:
                        raise Blocked(result.get('classification', 'phase_failed'))
                else:
                    raise Blocked('interrupted_phase_requires_review')
                time.sleep(self.poll)

    def dispatch(self, key, transport, phase, attempt):
        # Persist uncertainty BEFORE dispatch: a lost reply must never cause replay.
        self.state['attempts'][key] = attempt
        self.state['next_action'] = 'reconcile_worker_receipt'
        self.save()
        launch = transport.invoke('run', phase, attempt)
        self.state['worker'] = launch
        self.save()

    def complete(self, key, receipt):
        path = self.run / (key + '.json')
        if path.exists():
            if read(path) != receipt:
                raise Blocked('receipt_changed')
        else:
            write(path, receipt, exclusive=True)
        if key not in self.state['completed']:
            self.state['completed'].append(key)
        self.state.setdefault('receipt_seals', {})[key] = seal(receipt)
        self.state['last_success'] = key
        self.state['next_action'] = 'next_phase'
        self.save()

    def verify_saved(self, key):
        if seal(read(self.run / (key + '.json'))) != self.state['receipt_seals'].get(key):
            raise Blocked('receipt_changed')

    def launch(self, c, transport, key):
        state = transport.container_state()
        if key not in self.state['attempts']:
            if state['status'] != 'created' or state['running']:
                raise Blocked('guest_must_be_precreated_never_started')
            details = json.loads(subprocess.check_output(
                ['docker', 'inspect', c['transport']['container_id']], stderr=subprocess.DEVNULL))[0]
            limit = details['HostConfig'].get('Memory', 0)
            available = int(next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines()
                                 if line.startswith('MemAvailable:'))) * 1024
            if limit <= 0 or available < limit + 512 * 1024**2:
                raise Blocked('insufficient_host_capacity_preserve_prepared_guest')
            self.state['attempts'][key] = 1
            self.save()
            transport.launch()
            state = transport.container_state()
        deadline = time.monotonic() + c.get('guest_start_timeout', 1800)
        while True:
            if not state['running']:
                if state.get('oom'):
                    raise Blocked('guest_launch_oom_preserve_guest')
                raise Blocked('guest_launch_interrupted_requires_review')
            try:
                transport.qga('guest-ping')
                if transport.bootstrap_ready():
                    break
                if time.monotonic() >= deadline:
                    raise Blocked('guest_startup_timeout')
                time.sleep(self.poll)
            except (Blocked, OSError, ValueError):
                if time.monotonic() >= deadline:
                    raise Blocked('guest_startup_timeout') from None
                time.sleep(self.poll)
            state = transport.container_state()
        self.complete(key, {'status': 'passed', 'phase': 'launch',
                           'container_id': c['transport']['container_id'], 'completed': now()})

    def shutdown(self, c, transport, key):
        state = transport.container_state()
        if key not in self.state['attempts']:
            if not state['running']:
                raise Blocked('guest_stopped_without_shutdown_receipt')
            self.state['attempts'][key] = 1
            self.state['shutdown_requested_at'] = now()
            self.save()
            transport.shutdown()
        deadline = time.monotonic() + c.get('guest_shutdown_timeout', 300)
        while state['running'] and time.monotonic() < deadline:
            time.sleep(self.poll)
            state = transport.container_state()
        if state['running'] or state['exit_code'] != 0 or state['oom']:
            raise Blocked('graceful_shutdown_not_verified')
        self.complete(key, {'status': 'passed', 'phase': 'shutdown',
                           'container_exit_code': 0, 'oom': False, 'completed': now()})

    def report(self):
        for key in self.state['completed']:
            self.verify_saved(key)
        elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(self.state['created'])).total_seconds()
        controller_active = active(self.state.get('controller'))
        interrupted = self.state['status'] == 'running' and not controller_active
        return {'run_id': self.plan['run_id'], 'revision': self.plan['source']['revision'],
                'candidate': self.state['candidate'], 'phase': self.state['phase'],
                'workloads': {c['id']: c.get('workload','full-stack') for c in self.plan['candidates']},
                'full_stack_certified': False,
                'controller_active': controller_active,
                'status': 'controller_interrupted' if interrupted else self.state['status'], 'completed_phases': self.state['completed'],
                'elapsed_seconds': round(elapsed, 1), 'last_successful_receipt': self.state.get('last_success'),
                'last_failure_classification': self.state.get('last_failure'),
                'last_failure_receipt': self.state.get('last_failure_receipt'),
                'phase_prerequisites': self.state.get('phase_prerequisites', []),
                'operator_intervention_required': interrupted or self.state['status'] == 'blocked',
                'next_action': 'resume_to_reconcile_worker' if interrupted else self.state['next_action'],
                'incomplete_gates': [c['id'] + ':' + p for c in self.plan['candidates'] for p in PHASES
                                     if c['id'] + ':' + p not in self.state['completed']],
                'application_acceptance': {c['id']: {k: read(self.run / (c['id'] + ':application.json')).get(k)
                     for k in ('checks', 'scopes')} for c in self.plan['candidates']
                     if c['id'] + ':application' in self.state['completed']},
                'target_resources': self.state.get('resources', {}),
                'resources_observed_at': self.state.get('resources_observed_at'),
                'native_acceptance_claim': False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    s = p.add_subparsers(dest='action', required=True)
    q = s.add_parser('prepare'); q.add_argument('config', type=Path)
    q.add_argument('--repository', type=Path, required=True); q.add_argument('--state-root', type=Path, required=True)
    q.add_argument('--authorize-isolated', action='store_true')
    for action in ('start', 'resume', 'status', 'report', 'stop'):
        s.add_parser(action).add_argument('run', type=Path)
    a = p.parse_args()
    os.umask(0o077)
    try:
        if a.action == 'prepare':
            print(prepare(a.config, a.repository, a.state_root, a.authorize_isolated)); return
        c = Controller(a.run)
        if a.action == 'stop':
            write(c.run / 'STOP', {'requested': now()}); print('Stop requested at next phase boundary'); return
        if a.action in ('start', 'resume'):
            c.execute(resume=a.action == 'resume')
        print(json.dumps(c.report(), indent=2))
        if c.state['status'] == 'blocked':
            raise SystemExit(2)
    except (Blocked, OSError, ValueError, KeyError) as exc:
        print(json.dumps({'status': 'blocked', 'classification': exc.category if isinstance(exc, Blocked)
                          else 'invalid_or_unavailable_state'}))
        raise SystemExit(2) from None


if __name__ == '__main__':
    main()
