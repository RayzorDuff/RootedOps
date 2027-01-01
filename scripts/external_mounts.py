#!/usr/bin/env python3
"""Shared validation and lifecycle for external application mounts (#148, #394).

An active unit or a mount-table entry is not evidence of a usable filesystem. A
declared mount passes only when its type, remote and options match, and each
identity that needs it can read it within a time limit.

Output never contains file names, file contents or credentials.
"""
import argparse
import fcntl
import grp
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LIB_DIR = Path('/usr/local/lib/rootedops/external-mounts')
# The backup account must read the installed state, which holds no secrets.
BACKUP_DIR = Path('/var/lib/rootedops/external-mounts')
UNIT_DIR = Path('/etc/systemd/system')
READ_PROBE = ('ls -A -- "$1" >/dev/null || exit 1; '
              'f=$(find "$1" -maxdepth 2 -type f -print -quit) || exit 1; '
              '[ -z "$f" ] || head -c 1 -- "$f" >/dev/null')


class MountError(RuntimeError):
    """A check failed. The first argument is a stable code, the second a safe explanation."""

    def __init__(self, code, detail):
        super().__init__(code + ': ' + detail)
        self.code, self.detail = code, detail


def timeout_seconds():
    return float(os.environ.get('ROOTEDOPS_MOUNT_TIMEOUT_SECONDS') or 30)


def bounded(command, timeout=None):
    """Run a probe without ever blocking on a hung FUSE request.

    A process in uninterruptible sleep ignores SIGKILL, so give up on it rather than wait.
    """
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, text=True, errors='replace')
    try:
        out, err = process.communicate(timeout=timeout or timeout_seconds())
        return process.returncode, out, err
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return 124, '', 'timed out'


def classify(returncode, stderr):
    text = (stderr or '').lower()
    if returncode == 124:
        return 'hung'
    for needle, code in (('transport endpoint is not connected', 'disconnected'),
                         ('input/output error', 'io-error'),
                         ('permission denied', 'permission-denied'),
                         ('a password is required', 'sudo-unavailable'),
                         ('no such file', 'missing-path'),
                         ('bind source path does not exist', 'missing-path')):
        if needle in text:
            return code
    return 'access-failed'


def docker_command():
    return (os.environ.get('DOCKER_BIN') or ('docker' if os.geteuid() == 0 else 'sudo docker')).split()


def root_prefix():
    return [] if os.geteuid() == 0 else ['sudo', '-n']


def identity_prefix(uid, gid, supplementary=False):
    groups = '--init-groups' if supplementary else '--clear-groups'
    return root_prefix() + ['setpriv', '--reuid=%s' % uid, '--regid=%s' % gid, groups, '--']


def probe(path, prefix, script=READ_PROBE):
    code, _, err = bounded(prefix + ['sh', '-c', script, 'sh', str(path)])
    if code:
        raise MountError(classify(code, err), 'cannot read ' + str(path))


def unescape(value):
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), value)


def mount_table(text=None):
    if text is None:
        text = Path(os.environ.get('ROOTEDOPS_MOUNTINFO_PATH') or '/proc/self/mountinfo').read_text()
    entries = []
    for line in text.splitlines():
        left, _, right = line.partition(' - ')
        fields, tail = left.split(), right.split()
        if len(fields) < 6 or len(tail) < 3:
            continue
        entries.append({'id': fields[0], 'mountpoint': unescape(fields[4]),
                        'options': set(fields[5].split(',')), 'fstype': tail[0],
                        'source': unescape(tail[1]), 'super_options': set(tail[2].split(','))})
    return entries


def within(path, parent):
    return path == parent or path.startswith(parent.rstrip('/') + '/')


def containing_mount(path, entries):
    """The mount that serves a path; a later entry shadows an earlier one."""
    best = None
    for entry in entries:
        if within(path, entry['mountpoint']) and (best is None or len(entry['mountpoint']) >= len(best['mountpoint'])):
            best = entry
    return best


def declarations(env=None):
    env = os.environ if env is None else env
    directory = HERE if (HERE / 'rootedpsyche-board.json').is_file() else ROOT / 'config/external-mounts'
    result = []
    for path in sorted(directory.glob('*.json')):
        spec = json.loads(path.read_text())
        state = Path(env.get('ROOTEDOPS_MOUNT_STATE_DIR') or LIB_DIR) / (spec['name'] + '.state')
        installed = json.loads(state.read_text()) if state.is_file() else {}
        for key in ('remote', 'mountpoint', 'consumer_uid', 'consumer_gid', 'operator', 'consumer_project',
                    'rclone_config'):
            if key in installed:
                spec[key] = installed[key]
        result.append(spec)
    return result


def declaration(name):
    for spec in declarations():
        if spec['name'] == name:
            return spec
    raise MountError('undeclared', 'no external mount declaration named ' + name)


def required_paths(spec):
    return [os.path.join(spec['mountpoint'], sub) if sub else spec['mountpoint']
            for sub in spec['required_directories']]


def consumer_ids(spec):
    if 'consumer_uid' in spec and 'consumer_gid' in spec:
        return int(spec['consumer_uid']), int(spec['consumer_gid'])
    try:
        account = pwd.getpwnam(spec['consumer_user'])
    except KeyError:
        raise MountError('unknown-consumer', 'account %s does not exist on this host' % spec['consumer_user']) from None
    return account.pw_uid, account.pw_gid


def check_identity(spec, entries=None):
    """Mount-table checks only. Never touches the filesystem behind the mount."""
    entries = mount_table() if entries is None else entries
    point = spec['mountpoint']
    entry = containing_mount(point, entries)
    if entry is None or entry['mountpoint'] != point:
        raise MountError('not-mounted', '%s is not a mount; anything there is local fallback data' % point)
    if entry['fstype'] != 'fuse.rclone':
        raise MountError('wrong-filesystem', '%s is %s, not fuse.rclone' % (point, entry['fstype']))
    if entry['source'].rstrip('/') != spec['remote'].rstrip('/'):
        raise MountError('wrong-remote', '%s does not serve the configured remote subtree' % point)
    if 'ro' not in entry['options']:
        raise MountError('writable', '%s is not mounted read-only' % point)
    missing = {'allow_other', 'default_permissions'} - entry['super_options']
    if missing:
        raise MountError('unsafe-options', '%s lacks %s' % (point, ', '.join(sorted(missing))))
    for path in required_paths(spec):
        if containing_mount(path, entries) != entry:
            raise MountError('shadowed', 'another mount covers ' + path)
    if not spec.get('operator'):
        # A mount installed before this tooling: the FUSE mounting user is the operator.
        for option in entry['super_options']:
            if option.startswith('user_id='):
                try:
                    spec['operator'] = pwd.getpwuid(int(option[8:])).pw_name
                except KeyError:
                    pass
    return entry


def denied_accounts(spec):
    configured = os.environ.get('ROOTEDOPS_MOUNT_DENIED_USERS', '').replace(',', ' ').split()
    names = configured or [a.pw_name for a in pwd.getpwall() if a.pw_name.startswith('ai-')]
    allowed = {'root', spec['consumer_user'], spec.get('operator')}
    accounts = []
    for name in sorted(set(names + ['nobody']) - allowed):
        try:
            accounts.append(pwd.getpwnam(name))
        except KeyError:
            raise MountError('unknown-account', 'denied-access account %s does not exist' % name) from None
    return accounts


def group_members(gid):
    members = set()
    try:
        members.update(grp.getgrgid(gid).gr_mem)
    except KeyError:
        pass
    members.update(a.pw_name for a in pwd.getpwall() if a.pw_gid == gid)
    return members


def check_group(spec):
    gid = consumer_ids(spec)[1]
    extra = group_members(gid) - {'root', spec['consumer_user'], spec.get('operator')}
    if extra:
        raise MountError('unrelated-group-member', 'gid %d also admits: %s' % (gid, ', '.join(sorted(extra))))


def check_access(spec, negative=True):
    """Docker daemon and consumer can read; unrelated accounts cannot."""
    uid, gid = consumer_ids(spec)
    for path in required_paths(spec):
        probe(path, root_prefix())
        probe(path, identity_prefix(uid, gid))
    code, out, err = bounded(root_prefix() + ['stat', '-c', '%g %a', '--', spec['mountpoint']])
    if code:
        raise MountError(classify(code, err), 'cannot stat ' + spec['mountpoint'])
    owner_group, mode = out.split()
    if int(owner_group) != gid or int(mode, 8) & 0o027:
        raise MountError('unsafe-permissions', '%s is gid %s mode %s' % (spec['mountpoint'], owner_group, mode))
    if not negative:
        return
    check_group(spec)
    for account in denied_accounts(spec):
        code, _, err = bounded(identity_prefix(account.pw_uid, account.pw_gid, True) +
                               ['ls', '-A', '--', spec['mountpoint']])
        if code == 0:
            raise MountError('unrelated-account-access', '%s can read %s' % (account.pw_name, spec['mountpoint']))
        if classify(code, err) != 'permission-denied':
            raise MountError('negative-test-inconclusive', 'could not prove %s is denied' % account.pw_name)


def check_remote(spec):
    """Bounded, read-only proof that the configured remote subtree still answers."""
    prefix = []
    operator = spec.get('operator')
    if operator and pwd.getpwuid(os.geteuid()).pw_name != operator:
        prefix = ['sudo', '-n', '-H', '-u', operator]
    # The backup destination's RCLONE_CONFIG may be a different file from the mount's.
    config = ['--config', spec['rclone_config']] if spec.get('rclone_config') else []
    code, _, _ = bounded(prefix + ['env', '-u', 'RCLONE_CONFIG', 'rclone', *config, 'lsf', '--max-depth', '1', '--retries', '1',
                                  '--contimeout', '10s', '--timeout', '20s', spec['remote']],
                         timeout_seconds() * 2)
    if code:
        raise MountError('remote-unreachable', 'the configured remote subtree did not answer')


def validate(spec, remote=False, negative=True):
    entry = check_identity(spec)
    check_access(spec, negative)
    if remote:
        check_remote(spec)
    return entry


def retried(operation, attempts=None, delay=None):
    attempts = attempts or int(os.environ.get('ROOTEDOPS_MOUNT_ATTEMPTS') or 3)
    delay = float(os.environ.get('ROOTEDOPS_MOUNT_RETRY_SECONDS') or 5) if delay is None else delay
    for attempt in range(attempts):
        try:
            return operation()
        except MountError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def plan(binds):
    """Sort captured bind sources into declared mounts and other external paths."""
    specs, declared, other = declarations(), {}, []
    for record in binds:
        source, target = record['source'], record.get('destination', '')
        match = next((s for s in specs if within(source, s['mountpoint'])), None)
        if match:
            declared[match['name']] = match
        elif source.startswith('/mnt/'):
            protected = any(target in s['targets'] for s in specs)
            other.append((source, protected))
    return list(declared.values()), sorted(set(other))


def check_other(source, protected, entries):
    """A /mnt source without a declaration: refuse fallback directories and unreadable mounts."""
    entry = containing_mount(source, entries)
    if entry is None or entry['mountpoint'] == '/':
        raise MountError('not-mounted', '%s is served by the root filesystem (fallback directory?)' % source)
    if protected and entry['fstype'] != 'fuse.rclone':
        raise MountError('wrong-filesystem', '%s holds protected documents but is not fuse.rclone' % source)
    probe(source, root_prefix(), 'if [ -d "$1" ]; then ls -A -- "$1" >/dev/null; else head -c 1 -- "$1" >/dev/null; fi')
    return entry


def unit_invocation(unit):
    """systemd's id for this start of the mount unit; empty without a unit."""
    code, out, _ = bounded(['systemctl', 'show', unit, '--property=InvocationID', '--value'])
    return out.strip() if code == 0 else ''


def check_binds(binds, remote=False):
    """Validate every external source. Returns an identity per path to detect a later remount.

    Linux reuses a freed mount id at once, so a declared mount also carries its unit's invocation.
    """
    declared, other = plan(binds)
    identity = {}
    for spec in declared:
        entry = retried(lambda: validate(spec, remote))
        identity[spec['mountpoint']] = entry['id'] + ':' + unit_invocation(spec['unit'])
    for source, protected in other:
        identity[source] = retried(lambda: check_other(source, protected, mount_table()))['id']
    return identity


def confirm_binds(binds, identity):
    current = check_binds(binds)
    changed = sorted(k for k in set(identity) | set(current) if identity.get(k) != current.get(k))
    if changed:
        raise MountError('remounted', 'mount replaced during the backup: ' + ', '.join(changed))


def inspect(names):
    code, out, _ = bounded(docker_command() + ['inspect', *names], 60)
    if code:
        raise MountError('docker-failed', 'docker inspect failed')
    return json.loads(out)


def check_container(spec, container):
    """The running consumer sees the documents. A container can hold a dead mount after a remount."""
    record = inspect([container])[0]
    mounts = {m['Destination']: m for m in record.get('Mounts', [])}
    for target in spec['targets']:
        mount = mounts.get(target)
        if not mount or not within(mount.get('Source', ''), spec['mountpoint']) or mount.get('RW', True):
            raise MountError('legacy-binding', '%s must be recreated: %s is not a read-only bind of %s'
                             % (container, target, spec['mountpoint']))
        code, _, err = bounded(docker_command() + ['exec', '-u', spec['consumer_user'], container,
                                                   'sh', '-c', READ_PROBE, 'sh', target])
        if code:
            raise MountError('container-' + classify(code, err), '%s cannot read %s' % (container, target))


def consumer_container(spec, project=None):
    command = docker_command() + ['ps', '-aq', '--filter', 'label=com.docker.compose.service=' + spec['consumer_service'],
                                  '--filter', 'label=com.docker.compose.project=' + (project or spec['consumer_project'])]
    code, out, _ = bounded(command, 60)
    if code:
        raise MountError('docker-failed', 'cannot list containers')
    ids = out.split()
    if len(ids) > 1:
        raise MountError('ambiguous-consumer', 'more than one %s container' % spec['consumer_service'])
    return ids[0] if ids else None


def docker_action(action, container):
    code, _, err = bounded(docker_command() + [action, container], 180)
    if code:
        raise MountError('container-' + classify(code, err), 'docker %s failed' % action)


def reconcile(spec):
    """Start or rebind the consumer after the mount (re)starts. Leaves deliberate stops alone."""
    retried(lambda: validate(spec, negative=False),
            int(os.environ.get('ROOTEDOPS_MOUNT_ATTEMPTS') or 12),
            float(os.environ.get('ROOTEDOPS_MOUNT_RETRY_SECONDS') or 10))
    check_access(spec)  # A privacy failure must never be followed by starting the consumer.
    container = consumer_container(spec)
    if container is None:
        return 'no consumer container; nothing to do'
    record = inspect([container])[0]
    state = record['State']
    if state.get('Running'):
        try:
            check_container(spec, container)
            return 'consumer already reads the mount'
        except MountError as error:
            if error.code == 'legacy-binding':
                raise
        action = 'restart'
    else:
        policy = record.get('HostConfig', {}).get('RestartPolicy', {}).get('Name', '')
        if policy in ('', 'no') or spec['mountpoint'] not in (state.get('Error') or ''):
            return 'consumer is stopped for another reason; left stopped'
        action = 'start'
    docker_action(action, container)
    retried(lambda: check_container(spec, container))
    return 'consumer %sed and verified' % action


def hold_backup_lock(env_parent):
    """Wait for a running backup, which owns the consumer's state until it finishes."""
    path = Path(env_parent) / '.rootedops-backup.lock'
    if not path.is_file():
        return None
    stream = path.open('rb')  # Read-only: never create a root-owned lock the backup cannot open.
    deadline = time.time() + 300
    while True:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return stream
        except BlockingIOError:
            if time.time() > deadline:
                raise MountError('backup-running', 'the backup still holds its lock')
            time.sleep(5)


# --- administration -----------------------------------------------------------

def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def require_root():
    if os.geteuid():
        raise MountError('not-root', 'run this command with sudo')


def safe_value(value):
    if not value or re.search(r'["\\%\n\r$]', value):
        raise MountError('unsafe-value', 'value cannot be written into a systemd unit')
    return value


def render(template, values):
    text = template.read_text()
    for key, value in values.items():
        text = text.replace('@%s@' % key, safe_value(str(value)))
    left = re.findall(r'@[A-Z_]+@', text)
    if left:
        raise MountError('template', 'unfilled placeholders: ' + ', '.join(left))
    return text


def resolve_identities(spec, operator, gid=None, uid=None):
    try:
        account = pwd.getpwnam(operator)
    except KeyError:
        raise MountError('unknown-operator', 'operator account does not exist') from None
    if account.pw_uid == 0:
        raise MountError('unsafe-operator', 'the mount must belong to a non-root operator')
    code, out, _ = bounded(docker_command() + ['info', '--format', '{{json .SecurityOptions}}'], 60)
    if code:
        raise MountError('docker-failed', 'cannot inspect the Docker daemon')
    if 'userns' in out:
        raise MountError('userns-remap', 'Docker user namespaces are enabled; container ids differ from host ids')
    if uid is None or gid is None:
        container = consumer_container(spec)
        found = []
        if container and inspect([container])[0]['State'].get('Running'):
            for flag in ('-u', '-g'):
                code, out, _ = bounded(docker_command() + ['exec', container, 'id', flag, spec['consumer_user']])
                if code:
                    raise MountError('unknown-consumer', 'cannot resolve the consumer identity in the container')
                found.append(int(out.strip()))
        else:
            found = list(consumer_ids(spec))
        uid, gid = (found[0] if uid is None else uid), (found[1] if gid is None else gid)
    if gid == 0 or uid == 0:
        raise MountError('unsafe-consumer', 'the consumer must not be root')
    return account, uid, gid


def check_mountpoint(spec, account, gid):
    """Create only the mountpoint itself; never a source beneath it, never over existing data."""
    point = Path(spec['mountpoint'])
    entry = containing_mount(str(point), mount_table())
    if entry and entry['mountpoint'] == str(point):
        if entry['fstype'] != 'fuse.rclone' or entry['source'].rstrip('/') != spec['remote'].rstrip('/'):
            raise MountError('wrong-remote', '%s on %s is not the configured remote %s'
                             % (entry['source'], point, spec['remote']))
        return
    if point.is_symlink():
        raise MountError('unsafe-mountpoint', 'mountpoint is a symlink')
    if point.exists() and any(point.iterdir()):
        raise MountError('fallback-data', '%s holds local files; preserve and review them before mounting' % point)
    point.mkdir(mode=0o750, exist_ok=True)
    os.chown(point, account.pw_uid, gid)
    point.chmod(0o750)


def install(spec, args):
    require_root()
    operator = args.operator or spec.get('operator') or os.environ.get('SUDO_USER')
    if not operator:
        raise MountError('unknown-operator', 'pass --operator')
    spec['remote'] = args.remote or spec['remote']
    account, uid, gid = resolve_identities(spec, operator, args.consumer_gid, args.consumer_uid)
    spec.update(operator=operator, consumer_uid=uid, consumer_gid=gid)
    check_group(spec)
    config = Path(args.rclone_config or Path(account.pw_dir) / '.config/rclone/rclone.conf')
    if not config.is_file() or config.stat().st_uid != account.pw_uid or config.stat().st_mode & 0o077:
        raise MountError('rclone-config', '%s must exist, belong to %s and be private (0600)' % (config, operator))
    code, out, _ = bounded(['sudo', '-n', '-H', '-u', operator, 'rclone', '--config', str(config), 'listremotes'])
    if code or spec['remote'].split(':')[0] + ':' not in out.split():
        raise MountError('rclone-config', 'the configured remote is not defined for ' + operator)
    fuse = Path('/etc/fuse.conf')
    if not re.search(r'(?m)^\s*user_allow_other\s*$', fuse.read_text() if fuse.is_file() else ''):
        if not args.enable_user_allow_other:
            raise MountError('fuse-conf', 'enable user_allow_other in /etc/fuse.conf or pass --enable-user-allow-other')
        if not args.dry_run:
            with fuse.open('a') as stream:
                stream.write('\nuser_allow_other\n')
    spec['rclone_config'] = str(config)
    values = {'OPERATOR': operator, 'OPERATOR_GROUP': grp.getgrgid(account.pw_gid).gr_name,
              'OPERATOR_UID': account.pw_uid, 'CONSUMER_GID': gid, 'REMOTE': spec['remote'],
              'MOUNTPOINT': spec['mountpoint'], 'RCLONE_CONFIG': config,
              'CACHE_DIR': Path(account.pw_dir) / '.cache' / ('rclone-' + spec['name']),
              'CONSUMER_UNIT': spec['consumer_unit'], 'MOUNT_UNIT': spec['unit'],
              'LIB_DIR': LIB_DIR, 'NAME': spec['name'],
              'LOCK_DIR': (env_values(args.env_file).get('LOCAL_STAGING_PARENT') if Path(args.env_file).is_file()
                           else None) or '/var/tmp/rootedops-backups'}
    units = {name: render(ROOT / 'config/external-mounts' / name, values)
             for name in (spec['unit'], spec['consumer_unit'])}
    changed = [n for n, text in units.items()
               if not (UNIT_DIR / n).is_file() or (UNIT_DIR / n).read_text() != text]
    if args.dry_run:
        print('DRY_RUN changed units: ' + (', '.join(changed) or 'none'))
        return
    check_mountpoint(spec, account, gid)
    if changed:
        saved = BACKUP_DIR / time.strftime('%Y%m%d-%H%M%S')
        saved.mkdir(parents=True, mode=0o700, exist_ok=True)
        for name in units:
            if (UNIT_DIR / name).is_file():
                shutil.copy2(UNIT_DIR / name, saved / name)
        (saved / 'units.json').write_text(json.dumps(sorted(units)))
        print('Previous units saved in %s' % saved)
    for directory in (LIB_DIR.parent, LIB_DIR):
        directory.mkdir(mode=0o755, exist_ok=True)
        directory.chmod(0o755)
    shutil.copyfile(Path(__file__).resolve(), LIB_DIR / 'external_mounts.py')
    shutil.copyfile(ROOT / 'config/external-mounts' / (spec['name'] + '.json'), LIB_DIR / (spec['name'] + '.json'))
    for name in ('external_mounts.py', spec['name'] + '.json'):
        (LIB_DIR / name).chmod(0o644)
    state = LIB_DIR / (spec['name'] + '.state')
    state.write_text(json.dumps({k: spec[k] for k in ('operator', 'consumer_uid', 'consumer_gid', 'remote',
                                                      'mountpoint', 'consumer_project', 'rclone_config')},
                                indent=2) + '\n')
    state.chmod(0o644)
    for name, text in units.items():
        (UNIT_DIR / name).write_text(text)
        (UNIT_DIR / name).chmod(0o644)
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', spec['unit'], spec['consumer_unit']])
    active = subprocess.run(['systemctl', 'is-active', '--quiet', spec['unit']]).returncode == 0
    # Remembered across runs: by the next run the unit file no longer differs.
    pending = LIB_DIR / (spec['name'] + '.restart-pending')
    if active and spec['unit'] in changed:
        pending.touch()
    if not active:
        run(['systemctl', 'start', spec['unit']])
        pending.unlink(missing_ok=True)
    elif pending.exists():
        if not args.restart:
            print('RESTART_PENDING: the running mount predates this unit; rerun with --restart '
                  'in a maintenance window (restarts the mount, then WordPress)')
        else:
            run(['systemctl', 'restart', spec['unit']])
            pending.unlink()
    retried(lambda: validate(spec, remote=True))
    print('MOUNT_OK: %s uid=%d gid=%d' % (spec['mountpoint'], uid, gid))


def env_values(path):
    values = {}
    for line in Path(path).read_text().splitlines():
        match = re.match(r'^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=(.*)$', line)
        if match:
            values[match.group(1)] = match.group(2).strip().strip('"\'')
    return values


def migrate_env(spec, env_file):
    """Point only the Board host paths at the dedicated mount. Keeps a private copy of the original."""
    path = Path(env_file).resolve(strict=True)
    wanted = {key: os.path.join(spec['mountpoint'], sub) if sub else spec['mountpoint']
              for key, sub in spec['host_paths'].items()}
    current = env_values(path)
    if all(current.get(k) == v for k, v in wanted.items()):
        return 'unchanged'
    original = path.read_text()
    lines, seen = [], set()
    for line in original.splitlines():
        match = re.match(r'^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=', line)
        if match and match.group(1) in wanted:
            if match.group(1) not in seen:
                lines.append('%s="%s"' % (match.group(1), wanted[match.group(1)]))
                seen.add(match.group(1))
            continue
        lines.append(line)
    lines += ['%s="%s"' % (k, v) for k, v in wanted.items() if k not in seen]
    info = path.stat()
    saved = path.with_name(path.name + '.before-%s-%s' % (spec['name'], time.strftime('%Y%m%d-%H%M%S')))
    for target, text in ((saved, original), (path.with_name(path.name + '.new'), '\n'.join(lines) + '\n')):
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            stream.write(text)
        if os.geteuid() == 0:
            os.chown(target, info.st_uid, info.st_gid)
    path.with_name(path.name + '.new').replace(path)
    return 'updated; original saved as ' + str(saved)


def deploy(spec, env_file):
    """Recreate only the consumer service, with its current image, after the mount validates."""
    env = env_values(env_file)
    for key, sub in spec['host_paths'].items():
        expected = os.path.join(spec['mountpoint'], sub) if sub else spec['mountpoint']
        if env.get(key) != expected:
            raise MountError('legacy-env', '%s is not the dedicated mount; run migrate-env' % key)
    validate(spec, remote=True)
    container = consumer_container(spec)
    record = inspect([container])[0] if container else None
    labels = record['Config']['Labels'] if record else {}
    workdir = labels.get('com.docker.compose.project.working_dir') or str(ROOT / 'docker')
    files = [f for f in labels.get('com.docker.compose.project.config_files', '').split(',') if f]
    files = files or [str(ROOT / spec['compose_file'])]
    command = docker_command() + ['compose', '--env-file', str(Path(env_file).resolve()),
                                  '-p', labels.get('com.docker.compose.project') or spec['consumer_project']]
    for name in files:
        path = name if os.path.isabs(name) else os.path.join(workdir, name)
        if not Path(path).is_file():
            raise MountError('compose-file', 'missing Compose file, refusing a partial recreation: ' + path)
        command += ['-f', path]
    if record:
        code, out, _ = bounded(command + ['config', '--format', 'json'], 120)
        if code:
            raise MountError('compose-file', 'Compose configuration is invalid')
        image = json.loads(out)['services'][spec['consumer_service']]['image']
        code, out, _ = bounded(docker_command() + ['image', 'inspect', '--format', '{{.Id}}', image])
        if code or out.strip() != record['Image']:
            raise MountError('image-change', 'Compose names a different WordPress image; review that separately')
    # Never --remove-orphans: other RootedOps services share this Compose project.
    run(command + ['up', '-d', '--no-deps', *(['--pull', 'never'] if record else []), spec['consumer_service']])
    container = consumer_container(spec)
    retried(lambda: check_container(spec, container), 12, 5)
    print('DEPLOY_OK: %s reads the dedicated mount' % spec['consumer_service'])


def rollback(spec, env_backup=None, env_file=None):
    """Restore the units saved by the last install. The mount itself stays as it was before."""
    require_root()
    saved = sorted(p for p in BACKUP_DIR.glob('*') if (p / 'units.json').is_file())
    if not saved:
        raise MountError('no-backup', 'no saved units to restore')
    latest = saved[-1]
    for name in json.loads((latest / 'units.json').read_text()):
        if (latest / name).is_file():
            shutil.copy2(latest / name, UNIT_DIR / name)
            print('Restored ' + name)
        elif (UNIT_DIR / name).is_file():
            run(['systemctl', 'disable', '--now', name])
            (UNIT_DIR / name).unlink()
            print('Removed ' + name)
    run(['systemctl', 'daemon-reload'])
    latest.rename(latest.with_name(latest.name + '.restored'))
    (LIB_DIR / (spec['name'] + '.restart-pending')).unlink(missing_ok=True)
    if env_backup:
        shutil.copyfile(env_backup, Path(env_file).resolve())
        print('Restored the environment file; recreate WordPress only after checking those paths are usable')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'verify', 'migrate-env', 'deploy', 'reconcile', 'rollback'))
    parser.add_argument('--name', default='rootedpsyche-board')
    parser.add_argument('--env-file', default=str(ROOT / '.env'))
    parser.add_argument('--operator')
    parser.add_argument('--remote')
    parser.add_argument('--rclone-config')
    parser.add_argument('--consumer-uid', type=int)
    parser.add_argument('--consumer-gid', type=int)
    parser.add_argument('--enable-user-allow-other', action='store_true')
    parser.add_argument('--restart', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--env-backup')
    parser.add_argument('--lock-dir', default='/var/tmp/rootedops-backups')
    args = parser.parse_args(argv)
    try:
        spec = declaration(args.name)
        if args.action == 'install':
            install(spec, args)
        elif args.action == 'verify':
            validate(spec, remote=True)
            container = consumer_container(spec)
            if container is None:
                raise MountError('no-consumer', 'the consumer container does not exist')
            check_container(spec, container)
            print('VERIFY_OK: mount, remote, permissions, denied accounts and consumer container')
        elif args.action == 'migrate-env':
            print('ENV_' + migrate_env(spec, args.env_file))
        elif args.action == 'deploy':
            deploy(spec, args.env_file)
        elif args.action == 'reconcile':
            lock = hold_backup_lock(args.lock_dir)
            print(reconcile(spec))
            del lock
        else:
            rollback(spec, args.env_backup, args.env_file)
    except (MountError, subprocess.CalledProcessError) as error:
        print('external mount %s FAILED: %s' % (args.action, error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
