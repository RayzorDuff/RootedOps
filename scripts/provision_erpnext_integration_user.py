#!/usr/bin/env python3
"""Plan, provision, verify, reconcile and rotate reviewed ERPNext integration identities.

Each identity is described by a reviewed, nonsecret profile in
``config/erpnext-integration-identities/<profile>.json``: the user, its user
type, a dedicated role, the exact Custom DocPerm grants (every flag explicit,
``export`` always 0), roles the user must not hold, permission probes and the
private dotenv key that stores the ``token <api_key>:<api_secret>``
Authorization value.

Subcommands:

  plan       read-only report of the user, roles, grants, API key presence, dotenv
             key presence (never its value), pending recovery and drift
  provision  create or complete the identity and store a newly issued credential;
             an existing matching credential is reused and never replaced
  verify     Frappe-side checks (effective roles, permission probes, credential
             match) and, with --origin, HTTPS probes through the RootedOps
             commerce client; --after-restore is the restore posture: verify only
  reconcile  finish an interrupted credential commit and repair role or grant
             drift without issuing or rotating a credential
  rotate     replace the credential; requires --confirm-rotate <user>
  rollback   remove only the grants a provision receipt recorded as added;
             requires --confirm-rollback <user>

Frappe runs as the bench user in ``<bench>/sites`` (``--bench-user`` and
``--bench-root``) or inside a bench container (``--docker-container``). The
Frappe-side module and the request travel on standard input; secrets never
appear in argv, the environment, output or receipts. Output is one JSON object.

Exit status: 0 success, 1 verification failure or error, 2 invalid usage or
profile, 3 credential action required (mismatch or interrupted commit).
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import ssl
import stat
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
PROFILE_DIR = ROOT / 'config/erpnext-integration-identities'
FRAPPE_SIDE = SCRIPTS / 'erpnext_identity_frappe.py'
sys.path.insert(0, str(SCRIPTS))
from erpnext_identity_frappe import (AUTHORIZATION_RE, PERM_FLAGS, RESULT_MARK,  # noqa: E402
                                     redact as _redact)

BOOTSTRAP = ("import json,sys\n"
             "d=json.loads(sys.stdin.buffer.read())\n"
             "g={'__name__':'rootedops_erpnext_identity'}\n"
             "exec(compile(d.pop('source'),'erpnext_identity_frappe.py','exec'),g)\n"
             "sys.exit(g['main'](d))\n")
NAME_RE = {
    'profile': re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$'),
    'site': re.compile(r'^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$'),
    'bench_user': re.compile(r'^[a-z_][a-z0-9_-]{0,31}$'),
    'container': re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$'),
    'path': re.compile(r'^/(?:[A-Za-z0-9._-]+/?)+$'),
    'role': re.compile(r'^[A-Za-z][A-Za-z0-9 ._-]{2,139}$'),
    'doctype': re.compile(r'^[A-Za-z][A-Za-z0-9 _-]{1,139}$'),
    'dotenv_key': re.compile(r'^[A-Z][A-Z0-9_]{2,127}_AUTHORIZATION$'),
    'marker': re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$'),
    'http_path': re.compile(r'^/api/(?:resource|method)/[A-Za-z0-9%._/-]+(?:\?[A-Za-z0-9%._=&-]*)?$'),
}
USER_TYPES = ('Website User', 'System User')
MANDATORY_FORBIDDEN = {'Administrator', 'System Manager'}
PROFILE_KEYS = {'schema_version', 'profile', 'description', 'user', 'role', 'assign_roles', 'forbidden_roles',
                'grants', 'frappe_probes', 'http_probes', 'dotenv_key', 'runtime_markers', 'rationale'}
# Optional: roles an earlier profile version assigned. provision removes them from this integration
# user only; afterwards they are treated as forbidden.
OPTIONAL_PROFILE_KEYS = {'retired_roles'}
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_ACTION = 0, 1, 2, 3


class UsageError(Exception):
    pass


class CommandError(Exception):
    """Stops the command with a stable code; never carries secrets."""

    def __init__(self, code, detail='', exit_code=EXIT_FAILED, **facts):
        super().__init__(code)
        self.code, self.detail, self.exit_code, self.facts = code, detail, exit_code, facts


# ---------------------------------------------------------------------------
# Profiles

def _flag(value):
    return isinstance(value, int) and not isinstance(value, bool) and value in (0, 1)


def validate_profile(data, expected_name=None):
    """Return a list of problems; an empty list means the profile is valid."""
    problems = []
    if not isinstance(data, dict):
        return ['profile must be a JSON object']
    unknown, absent = set(data) - PROFILE_KEYS - OPTIONAL_PROFILE_KEYS, PROFILE_KEYS - set(data)
    problems += [f'unknown key {k}' for k in sorted(unknown)] + [f'missing key {k}' for k in sorted(absent)]
    if absent:
        return problems
    if data['schema_version'] != 1:
        problems.append('schema_version must be 1')
    if not isinstance(data['profile'], str) or not NAME_RE['profile'].match(data['profile']):
        problems.append('profile name is invalid')
    elif expected_name and data['profile'] != expected_name:
        problems.append('profile name must match the file name')
    user = data['user']
    if not isinstance(user, dict) or set(user) != {'pattern', 'full_name', 'user_type'}:
        problems.append('user needs exactly pattern, full_name and user_type')
    else:
        pattern = user['pattern']
        if not isinstance(pattern, str) or not pattern.startswith('^') or not pattern.endswith('$'):
            problems.append('user.pattern must be an anchored regular expression')
        else:
            try:
                re.compile(pattern)
            except re.error:
                problems.append('user.pattern does not compile')
        if not isinstance(user['full_name'], str) or not 0 < len(user['full_name']) <= 140:
            problems.append('user.full_name is invalid')
        if user['user_type'] not in USER_TYPES:
            problems.append('user.user_type must be Website User or System User')
    role = data['role']
    if not isinstance(role, dict) or set(role) != {'name', 'desk_access'}:
        problems.append('role needs exactly name and desk_access')
        role = {'name': None}
    else:
        if not isinstance(role['name'], str) or not NAME_RE['role'].match(role['name']):
            problems.append('role.name is invalid')
        if not _flag(role['desk_access']):
            problems.append('role.desk_access must be 0 or 1')
    roles = data['assign_roles']
    if not isinstance(roles, list) or not roles or not all(isinstance(r, str) and NAME_RE['role'].match(r)
                                                            for r in roles):
        problems.append('assign_roles must be a non-empty list of role names')
        roles = []
    elif role.get('name') not in roles:
        problems.append('assign_roles must include the dedicated role')
    forbidden = data['forbidden_roles']
    if not isinstance(forbidden, list) or not all(isinstance(r, str) and NAME_RE['role'].match(r) for r in forbidden):
        problems.append('forbidden_roles must be a list of role names')
        forbidden = []
    if not MANDATORY_FORBIDDEN <= set(forbidden):
        problems.append('forbidden_roles must include Administrator and System Manager')
    if set(forbidden) & set(roles):
        problems.append('a role cannot be both assigned and forbidden')
    retired = data.get('retired_roles', [])
    if not isinstance(retired, list) or not all(isinstance(r, str) and NAME_RE['role'].match(r) for r in retired):
        problems.append('retired_roles must be a list of role names')
        retired = []
    if set(retired) & (set(roles) | set(forbidden) | MANDATORY_FORBIDDEN):
        problems.append('a retired role cannot also be assigned, forbidden, Administrator or System Manager')
    granted = set()
    grants = data['grants']
    if not isinstance(grants, list) or not grants:
        problems.append('grants must be a non-empty list')
        grants = []
    seen = set()
    for index, grant in enumerate(grants):
        where = f'grants[{index}]'
        if not isinstance(grant, dict) or set(grant) != {'doctype', 'permlevel', *PERM_FLAGS}:
            problems.append(f'{where} must name doctype, permlevel and every permission flag explicitly')
            continue
        if not isinstance(grant['doctype'], str) or not NAME_RE['doctype'].match(grant['doctype']):
            problems.append(f'{where}.doctype is invalid')
        if not isinstance(grant['permlevel'], int) or isinstance(grant['permlevel'], bool) or \
                not 0 <= grant['permlevel'] <= 9:
            problems.append(f'{where}.permlevel must be 0-9')
        if not all(_flag(grant[f]) for f in PERM_FLAGS):
            problems.append(f'{where} flags must be 0 or 1')
            continue
        if grant['export'] != 0:
            problems.append(f'{where}.export must be 0')
        if not grant['read'] and any(grant[f] for f in PERM_FLAGS if f not in ('read', 'select')):
            problems.append(f'{where} grants changes without read')
        identity = (grant['doctype'], grant['permlevel'])
        if identity in seen:
            problems.append(f'{where} duplicates {identity}')
        seen.add(identity)
        granted |= {(grant['doctype'], f) for f in PERM_FLAGS if grant[f] and grant['permlevel'] == 0}
    probes = data['frappe_probes']
    if not isinstance(probes, dict) or set(probes) != {'allowed', 'denied'}:
        problems.append('frappe_probes needs allowed and denied')
    else:
        for group in ('allowed', 'denied'):
            items = probes[group]
            if not isinstance(items, list) or not items:
                problems.append(f'frappe_probes.{group} must be a non-empty list')
                continue
            for probe in items:
                if not isinstance(probe, dict) or set(probe) != {'doctype', 'ptype'} or \
                        not isinstance(probe['doctype'], str) or not NAME_RE['doctype'].match(probe['doctype']) or \
                        probe['ptype'] not in PERM_FLAGS:
                    problems.append(f'frappe_probes.{group} has an invalid probe')
                elif group == 'denied' and (probe['doctype'], probe['ptype']) in granted:
                    problems.append(f'denied probe {probe["doctype"]} {probe["ptype"]} is granted by the profile')
    http = data['http_probes']
    if not isinstance(http, dict) or set(http) != {'allowed', 'denied'}:
        problems.append('http_probes needs allowed and denied')
    else:
        for group in ('allowed', 'denied'):
            items = http[group]
            if not isinstance(items, list) or not items:
                problems.append(f'http_probes.{group} must be a non-empty list')
                continue
            for probe in items:
                if not isinstance(probe, dict) or set(probe) != {'label', 'path'} or \
                        not isinstance(probe['path'], str) or not NAME_RE['http_path'].match(probe['path']) or \
                        not isinstance(probe['label'], str) or not probe['label']:
                    problems.append(f'http_probes.{group} has an invalid probe')
    if not isinstance(data['dotenv_key'], str) or not NAME_RE['dotenv_key'].match(data['dotenv_key']):
        problems.append('dotenv_key must be an upper-case *_AUTHORIZATION name')
    markers = data['runtime_markers']
    if not isinstance(markers, list) or not all(isinstance(m, str) and NAME_RE['marker'].match(m) for m in markers):
        problems.append('runtime_markers must be a list of marker names')
    if not isinstance(data['rationale'], dict) or not data['rationale'] or \
            not all(isinstance(k, str) and isinstance(v, str) and v for k, v in data['rationale'].items()):
        problems.append('rationale must map each grant or role decision to its reason')
    if not isinstance(data['description'], str) or not data['description']:
        problems.append('description is required')
    return problems


def load_profile(name):
    if not NAME_RE['profile'].match(name or ''):
        raise UsageError('Profile names are lower-case words joined by hyphens')
    path = PROFILE_DIR / f'{name}.json'
    if not path.is_file():
        raise UsageError(f'No reviewed profile {name} in config/erpnext-integration-identities')
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
    except ValueError:
        raise UsageError(f'Profile {name} is not valid JSON') from None
    problems = validate_profile(data, name)
    if problems:
        raise UsageError(f'Profile {name} is invalid: ' + '; '.join(problems))
    return data, hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Private files

def _check_private(fd, label):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise CommandError('private_file_invalid', f'{label} must be a regular file')
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise CommandError('private_file_invalid', f'{label} must not be readable by group or others (mode 600)')
    if info.st_uid not in (os.geteuid(), 0) and os.geteuid() != 0:
        raise CommandError('private_file_invalid', f'{label} must be owned by the invoking user or root')
    return info


def read_private(path, label='dotenv'):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise CommandError('private_file_missing', f'{label} does not exist') from None
    except OSError:
        raise CommandError('private_file_invalid', f'{label} cannot be opened (symbolic links are refused)') from None
    with os.fdopen(fd, 'rb') as handle:
        info = _check_private(handle.fileno(), label)
        return handle.read(), info


def _line_re(key):
    return re.compile(rb'^([ \t]*(?:export[ \t]+)?)' + re.escape(key.encode()) + rb'[ \t]*=(.*?)(\r?\n)?\Z', re.S)


def dotenv_value(raw, key):
    """Value of ``key`` with one layer of matching quotes removed, or None when absent."""
    pattern = _line_re(key)
    hits = [m for m in (pattern.match(line) for line in raw.splitlines(keepends=True)) if m]
    if len(hits) > 1:
        raise CommandError('dotenv_duplicate_key', f'{key} appears more than once in the dotenv')
    if not hits:
        return None
    value = hits[0].group(2).strip()
    if len(value) >= 2 and value[:1] in (b"'", b'"') and value.endswith(value[:1]):
        value = value[1:-1]
    return value.decode()


def replace_dotenv_value(raw, key, value):
    """Return ``raw`` with only ``key`` replaced (or appended); every other byte is preserved."""
    if not AUTHORIZATION_RE.match(value):
        raise CommandError('authorization_malformed', 'Refusing to store a malformed authorization value')
    pattern = _line_re(key)
    lines = raw.splitlines(keepends=True)
    hits = [i for i, line in enumerate(lines) if pattern.match(line)]
    if len(hits) > 1:
        raise CommandError('dotenv_duplicate_key', f'{key} appears more than once in the dotenv')
    if hits:
        match = pattern.match(lines[hits[0]])
        old = match.group(2).strip()
        quote = old[:1] if len(old) >= 2 and old[:1] in (b"'", b'"') and old.endswith(old[:1]) else b''
        lines[hits[0]] = match.group(1) + key.encode() + b'=' + quote + value.encode() + quote + (
            match.group(3) or b'')
        return b''.join(lines)
    prefix = b'' if not raw or raw.endswith(b'\n') else b'\n'
    return raw + prefix + key.encode() + b'=' + value.encode() + b'\n'


def _fsync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _own_like(fd, info):
    if os.geteuid() == 0 and info is not None and (info.st_uid, info.st_gid) != (0, 0):
        os.fchown(fd, info.st_uid, info.st_gid)


def atomic_write(path, data, info):
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.tmp-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        _own_like(fd, info)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_dir(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_new_private(path, data, like):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        _own_like(fd, like)
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(path.parent)


# ---------------------------------------------------------------------------
# Frappe launcher

def minimal_environment():
    keep = ('PATH', 'HOME', 'LANG', 'LC_ALL', 'DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_CONFIG', 'DOCKER_CERT_PATH',
            'DOCKER_TLS_VERIFY')
    return {k: os.environ[k] for k in keep if k in os.environ}


def current_user():
    return pwd.getpwuid(os.geteuid()).pw_name


def build_launcher(args):
    """Return (argv, cwd) for the bench Python; every element is validated, no shell is used."""
    tail = ['-E', '-s', '-c', BOOTSTRAP]
    if args.docker_container:
        if args.bench_user:
            raise UsageError('--bench-user is for a native bench; use --docker-user with --docker-container')
        if not NAME_RE['container'].match(args.docker_container):
            raise UsageError('Invalid container name')
        root = args.bench_root or '/home/frappe/frappe-bench'
        if not NAME_RE['path'].match(root) or '..' in root.split('/'):
            raise UsageError('Invalid bench root')
        argv = ['docker', 'exec', '-i', '-w', f'{root.rstrip("/")}/sites']
        if args.docker_user:
            if not NAME_RE['bench_user'].match(args.docker_user):
                raise UsageError('Invalid container user')
            argv += ['-u', args.docker_user]
        return argv + [args.docker_container, f'{root.rstrip("/")}/env/bin/python'] + tail, None
    if args.docker_user:
        raise UsageError('--docker-user requires --docker-container')
    if not args.bench_root:
        raise UsageError('Choose --bench-root (with --bench-user) or --docker-container')
    root = args.bench_root.rstrip('/')
    if not NAME_RE['path'].match(args.bench_root) or '..' in root.split('/'):
        raise UsageError('Invalid bench root')
    bench_user = args.bench_user or 'frappe'
    if not NAME_RE['bench_user'].match(bench_user):
        raise UsageError('Invalid bench user')
    argv = [f'{root}/env/bin/python'] + tail
    if bench_user != current_user():
        argv = ['sudo', '-n', '-u', bench_user, '-H', '--'] + argv
    return argv, f'{root}/sites'


class SubprocessBackend:
    """Runs one Frappe-side operation; the request (including any secret) goes only to stdin."""

    def __init__(self, argv, cwd, timeout=300):
        self.argv, self.cwd, self.timeout = list(argv), cwd, timeout

    def __call__(self, request):
        payload = json.dumps(dict(request, source=FRAPPE_SIDE.read_text())).encode()
        try:
            completed = subprocess.run(self.argv, input=payload, capture_output=True, cwd=self.cwd,
                                       env=minimal_environment(), timeout=self.timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CommandError('frappe_launch_failed', type(exc).__name__) from None
        for line in reversed(completed.stdout.decode(errors='replace').splitlines()):
            if line.startswith(RESULT_MARK):
                return json.loads(line[len(RESULT_MARK):])
        tail = completed.stderr.decode(errors='replace')[-800:]
        raise CommandError('frappe_no_result', _redact(tail, _request_secrets(request)),
                           returncode=completed.returncode)


def _request_secrets(request):
    found = []
    for value in ((request.get('credential') or {}).get('authorization'), request.get('authorization')):
        if value:
            found.append(value)
            match = AUTHORIZATION_RE.match(value)
            if match:
                found.append(match.group(2))
    return found


# ---------------------------------------------------------------------------
# HTTPS acceptance through the existing RootedOps commerce client

def classify_http_error(code, headers, body):
    """Name who refused a request: Frappe (JSON exc_type) or an edge in front of it."""
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    try:
        data = json.loads(body[:262144]) if body else None
    except ValueError:
        data = None
    exc_type = data.get('exc_type') if isinstance(data, dict) else None
    frappe_body = isinstance(data, dict) and bool(exc_type or 'exception' in data or '_server_messages' in data)
    if 300 <= code < 400:
        return 'redirect_refused'
    if code == 403 and exc_type == 'PermissionError':
        return 'frappe_denied'
    if code in (401, 403) and exc_type in ('AuthenticationError', 'InvalidAuthorizationToken', 'CSRFTokenError'):
        return 'authentication_failed'
    if code == 401 and frappe_body:
        return 'authentication_failed'
    if code in (401, 403, 429, 503) and not frappe_body:
        return 'edge_denied'
    if code == 403:
        return 'frappe_denied' if frappe_body else 'edge_denied'
    if code == 404:
        return 'not_found'
    return 'frappe_error' if frappe_body else 'http_error'


def http_probe(call, origin, authorization, probe, ca_file):
    result = {'label': probe['label'], 'path': probe['path']}
    try:
        call(origin, authorization, probe['path'], ca_file=ca_file)
        result.update(outcome='allowed', status=200)
    except HTTPError as exc:
        try:
            body = exc.read(262145)
        except Exception:
            body = b''
        headers = dict(exc.headers.items()) if exc.headers else {}
        result.update(outcome=classify_http_error(exc.code, headers, body), status=exc.code,
                      edge='cloudflare' if ('cf-ray' in {k.lower() for k in headers}
                                            or 'cloudflare' in str(headers.get('Server', headers.get('server', ''))).lower())
                      else None)
    except (URLError, ssl.SSLError, OSError, TimeoutError) as exc:
        result.update(outcome='transport_error', detail=type(exc).__name__)
    except ValueError as exc:
        result.update(outcome='unexpected_response', detail=type(exc).__name__)
    return result


def default_http_call():
    from commerce_catalog_tax import request
    return request


# ---------------------------------------------------------------------------
# Assessment

def _managed_row(state, role, permlevel):
    for row in (state or {}).get('rows', []):
        if (row['role'], row['permlevel'], row['if_owner']) == (role, permlevel, 0):
            return row
    return None


def assess(profile, facts, dotenv_present):
    findings = []
    role_name = profile['role']['name']
    if facts.get('missing_doctypes'):
        findings.append({'code': 'doctype_missing', 'doctypes': facts['missing_doctypes']})
    user = facts.get('user')
    if not user:
        findings.append({'code': 'user_missing'})
    else:
        if not user['enabled']:
            findings.append({'code': 'user_disabled'})
        if user['user_type'] != profile['user']['user_type']:
            findings.append({'code': 'user_type_mismatch', 'expected': profile['user']['user_type'],
                             'actual': user['user_type']})
        for role in profile['assign_roles']:
            if role not in user['roles']:
                findings.append({'code': 'role_not_assigned', 'role': role})
        effective = set(facts.get('effective_roles') or [])
        for role in profile['assign_roles']:
            if role not in effective:
                findings.append({'code': 'effective_role_missing', 'role': role})
        for role in sorted(set(profile['forbidden_roles']) & effective):
            findings.append({'code': 'forbidden_role', 'role': role})
        for role in sorted(set(profile.get('retired_roles', [])) & effective):
            # Assigned by an earlier profile version; provision removes it from this user.
            findings.append({'code': 'retired_role_present', 'role': role,
                             'direct': role in user['roles']})
    role = facts.get('role')
    if not role:
        findings.append({'code': 'role_missing', 'role': role_name})
    else:
        if role['desk_access'] != profile['role']['desk_access']:
            findings.append({'code': 'role_desk_access_mismatch', 'expected': profile['role']['desk_access'],
                             'actual': role['desk_access']})
        if role.get('disabled'):
            findings.append({'code': 'role_disabled', 'role': role_name})
    for grant in profile['grants']:
        row = _managed_row(facts.get('grants', {}).get(grant['doctype']), role_name, grant['permlevel'])
        if row is None:
            findings.append({'code': 'grant_missing', 'doctype': grant['doctype'], 'permlevel': grant['permlevel']})
            continue
        differ = {f: {'expected': grant[f], 'actual': row[f]} for f in PERM_FLAGS if row[f] != grant[f]}
        if differ:
            findings.append({'code': 'grant_flags_differ', 'doctype': grant['doctype'],
                             'permlevel': grant['permlevel'], 'flags': differ})
    for extra in facts.get('role_grants_elsewhere') or []:
        findings.append(dict(extra, code='extra_grant'))
    probes = facts.get('probes') or {}
    for group, expected in (('allowed', True), ('denied', False)):
        for probe in probes.get(group) or []:
            if probe['result'] is not None and bool(probe['result']) != expected:
                findings.append({'code': 'permission_probe_failed', 'doctype': probe['doctype'],
                                 'ptype': probe['ptype'], 'expected': 'allowed' if expected else 'denied'})
    credential = facts.get('credential') or {}
    if user:
        if not credential.get('api_key_present') and not credential.get('secret_present'):
            findings.append({'code': 'credential_missing'})
        elif not dotenv_present:
            findings.append({'code': 'dotenv_credential_missing', 'dotenv_key': profile['dotenv_key']})
        elif credential.get('matches') is False:
            findings.append({'code': 'credential_mismatch', 'dotenv_key': profile['dotenv_key']})
    return findings


CREDENTIAL_ACTION = {'credential_mismatch', 'dotenv_credential_missing', 'pending_credential'}


# ---------------------------------------------------------------------------
# Commands

class Context:
    def __init__(self, args, backend, http_call, now):
        self.args = args
        self.profile, self.profile_sha256 = load_profile(args.profile)
        if not re.match(self.profile['user']['pattern'], args.user or ''):
            raise UsageError('The user does not match the profile user pattern')
        if not NAME_RE['site'].match(args.site or ''):
            raise UsageError('Invalid site name')
        # A role an administrator gave this user before the profile existed. Named explicitly, so the tool
        # never guesses that an unknown role is obsolete.
        prior = sorted(set(getattr(args, 'retire_role', None) or []))
        if prior:
            self.profile = dict(self.profile, retired_roles=sorted({*self.profile.get('retired_roles', []), *prior}))
            problems = validate_profile(self.profile, args.profile)
            if problems:
                raise UsageError('--retire-role is not possible: ' + '; '.join(problems))
        self.user = args.user
        self.key = self.profile['dotenv_key']
        self.backend = backend
        self.http_call = http_call
        self.now = now
        self.secrets = []
        self.dotenv = Path(args.dotenv).absolute() if getattr(args, 'dotenv', None) else None

    # -- Frappe ------------------------------------------------------------
    def frappe(self, op, **extra):
        request = dict(op=op, site=self.args.site, profile=self.profile, user=self.user, **extra)
        result = self.backend(request)
        if not isinstance(result, dict):
            raise CommandError('frappe_result_invalid')
        if not result.get('ok'):
            raise CommandError(result.get('error') or 'frappe_failed', result.get('detail') or '',
                               **{k: v for k, v in result.items() if k in ('facts', 'exception')})
        return result

    # -- private files -----------------------------------------------------
    def pending_path(self):
        return self.dotenv.parent / f'{self.dotenv.name}.{self.key}.pending'

    @contextmanager
    def lock(self):
        path = self.dotenv.parent / f'{self.dotenv.name}.identity-lock'
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CommandError('busy', 'Another identity operation holds the dotenv lock') from None
            yield
        finally:
            os.close(fd)

    def dotenv_read(self, required=True):
        if self.dotenv is None:
            if required:
                raise UsageError('--dotenv is required for this subcommand')
            return None, None, None
        raw, info = read_private(self.dotenv)
        value = dotenv_value(raw, self.key)
        if value:
            self.secrets.append(value)
        return raw, info, value or None

    def dotenv_store(self, value):
        raw, info = read_private(self.dotenv)
        updated = replace_dotenv_value(raw, self.key, value)
        if updated == raw:
            return False
        atomic_write(self.dotenv, updated, info)
        return True

    def pending_read(self):
        path = self.pending_path()
        if not os.path.lexists(path):
            return None
        raw, _ = read_private(path, 'pending credential file')
        try:
            data = json.loads(raw)
        except ValueError:
            raise CommandError('pending_invalid', 'The pending credential file is not valid JSON') from None
        if data.get('authorization'):
            self.secrets.append(data['authorization'])
        if (data.get('profile'), data.get('user'), data.get('dotenv_key')) != (
                self.profile['profile'], self.user, self.key) or data.get('mode') not in ('issue', 'rotate') or \
                not AUTHORIZATION_RE.match(data.get('authorization') or ''):
            raise CommandError('pending_conflict', 'The pending credential belongs to a different identity or is '
                               'malformed; review it before continuing', exit_code=EXIT_ACTION)
        return data

    def pending_write(self, mode, authorization, info):
        data = {'schema_version': 1, 'profile': self.profile['profile'], 'user': self.user,
                'dotenv_key': self.key, 'mode': mode, 'authorization': authorization,
                'created_at': self.now().isoformat()}
        write_new_private(self.pending_path(), (json.dumps(data, sort_keys=True) + '\n').encode(), info)

    def pending_remove(self):
        os.unlink(self.pending_path())
        _fsync_dir(self.dotenv.parent)

    def new_authorization(self):
        value = f'token {secrets.token_hex(8)[:15]}:{secrets.token_hex(24)}'
        self.secrets.append(value)
        return value

    # -- shared --------------------------------------------------------------
    def command_line(self, subcommand, *extra):
        argv = ['sudo', 'python3', 'scripts/provision_erpnext_integration_user.py', subcommand,
                '--profile', self.profile['profile'], '--user', self.user, '--site', self.args.site]
        if self.args.docker_container:
            argv += ['--docker-container', self.args.docker_container]
            if self.args.docker_user:
                argv += ['--docker-user', self.args.docker_user]
            if self.args.bench_root:
                argv += ['--bench-root', self.args.bench_root]
        else:
            argv += ['--bench-user', self.args.bench_user or 'frappe', '--bench-root', self.args.bench_root]
        if self.dotenv:
            argv += ['--dotenv', str(self.dotenv)]
        return shlex.join(argv + list(extra))

    def markers(self):
        directory = Path(self.args.runtime_dir)
        return sorted(m for m in self.profile['runtime_markers'] if (directory / m).exists())


def summarize(facts, profile):
    user = facts.get('user')
    known = {*profile['assign_roles'], *profile.get('retired_roles', []), *profile['forbidden_roles']}
    return {# Directly assigned roles the profile does not name, for example an earlier role with another name.
            'unreviewed_roles': sorted(set(user['roles']) - known) if user else [],
            'versions': facts.get('versions'), 'site': facts.get('site'),
            'user': None if not user else {k: user[k] for k in ('name', 'enabled', 'user_type', 'roles',
                                                                  'api_key_present')},
            'effective_roles': facts.get('effective_roles'), 'role': facts.get('role'),
            'credential': {k: v for k, v in (facts.get('credential') or {}).items()}}


def recover_pending(ctx, *, allow_rotation_commit=False, discard=False):
    """Finish or explain an interrupted credential commit. Never starts a new rotation."""
    pending = ctx.pending_read()
    if pending is None:
        return None
    value = pending['authorization']
    facts = ctx.frappe('inspect', authorization=value)['credential']
    if facts.get('matches'):
        stored = ctx.dotenv_store(value)
        ctx.pending_remove()
        return {'pending': 'completed', 'committed_in_frappe': True, 'dotenv_updated': stored}
    if pending['mode'] == 'issue' and not facts.get('api_key_present') and not facts.get('secret_present'):
        result = ctx.frappe('provision', credential={'authorization': value, 'mode': 'issue'})
        stored = ctx.dotenv_store(value)
        ctx.pending_remove()
        return {'pending': 'completed', 'committed_in_frappe': False, 'dotenv_updated': stored,
                'changes': result['changes'], 'added': result['added']}
    if pending['mode'] == 'rotate' and allow_rotation_commit:
        result = ctx.frappe('provision', credential_only=True,
                            credential={'authorization': value, 'mode': 'rotate', 'confirm_user': ctx.user})
        stored = ctx.dotenv_store(value)
        ctx.pending_remove()
        return {'pending': 'completed', 'committed_in_frappe': False, 'dotenv_updated': stored,
                'changes': result['changes']}
    if discard:
        ctx.pending_remove()
        return {'pending': 'discarded', 'committed_in_frappe': False}
    raise CommandError('pending_credential_uncommitted',
                       'An interrupted credential was never stored in ERPNext; the current credential is unchanged',
                       exit_code=EXIT_ACTION, mode=pending['mode'],
                       next_steps=[ctx.command_line('rotate', '--confirm-rotate', ctx.user)
                                   if pending['mode'] == 'rotate' else ctx.command_line('provision'),
                                   ctx.command_line('reconcile', '--discard-pending')])


def commit_credential(ctx, value, **request):
    """Store a pending credential in Frappe; a definite refusal discards the never-stored pending file."""
    try:
        return ctx.frappe('provision', **request)
    except CommandError:
        if not ctx.frappe('inspect', authorization=value)['credential'].get('matches'):
            ctx.pending_remove()
        raise


def run_http(ctx, authorization):
    if not ctx.args.origin:
        return None
    from commerce_catalog_tax import origin as check_origin
    try:
        origin = check_origin(ctx.args.origin)
    except ValueError:
        raise UsageError('--origin must be an explicit HTTPS origin') from None
    if not authorization:
        return {'skipped': 'no credential in the dotenv'}
    call = ctx.http_call or default_http_call()
    results = {}
    for group, expected in (('allowed', 'allowed'), ('denied', 'frappe_denied')):
        results[group] = []
        for probe in ctx.profile['http_probes'][group]:
            outcome = http_probe(call, origin, authorization, probe, ctx.args.ca_file)
            outcome['expected'] = expected
            outcome['passed'] = outcome['outcome'] == expected
            results[group].append(outcome)
    return results


def http_findings(results):
    findings = []
    for group in ('allowed', 'denied'):
        for item in (results or {}).get(group) or []:
            if not item['passed']:
                findings.append({'code': 'http_probe_failed', 'label': item['label'], 'expected': item['expected'],
                                 'outcome': item['outcome'], 'status': item.get('status')})
    return findings


def verification(ctx, authorization, dotenv_present):
    facts = ctx.frappe('inspect', authorization=authorization)
    findings = assess(ctx.profile, facts, dotenv_present)
    http = None
    if not any(f['code'] in CREDENTIAL_ACTION | {'user_missing', 'credential_missing'} for f in findings):
        http = run_http(ctx, authorization)
        findings += http_findings(http)
    return facts, findings, http


def outcome_status(findings):
    codes = {f['code'] for f in findings}
    if codes & CREDENTIAL_ACTION:
        return 'credential_action_required', EXIT_ACTION
    return ('failed', EXIT_FAILED) if findings else ('ok', EXIT_OK)


def next_steps_for(ctx, findings):
    codes = {f['code'] for f in findings}
    steps = []
    if 'pending_credential' in codes:
        steps.append(ctx.command_line('reconcile'))
    if codes & {'credential_mismatch', 'dotenv_credential_missing'}:
        steps.append(ctx.command_line('rotate', '--confirm-rotate', ctx.user))
    if codes & {'user_missing', 'credential_missing'}:
        steps.append(ctx.command_line('provision'))
    elif codes & {'role_missing', 'role_desk_access_mismatch', 'grant_missing', 'grant_flags_differ',
                  'role_not_assigned', 'retired_role_present'}:
        steps.append(ctx.command_line('reconcile'))
    return steps


def cmd_plan(ctx):
    _, _, value = ctx.dotenv_read(required=False)
    facts = ctx.frappe('inspect', authorization=value)
    findings = assess(ctx.profile, facts, bool(value)) if ctx.dotenv else [
        f for f in assess(ctx.profile, facts, True) if f['code'] != 'credential_mismatch']
    pending = ctx.dotenv is not None and os.path.lexists(ctx.pending_path())
    if pending:
        findings.append({'code': 'pending_credential'})
    return EXIT_OK, dict(summarize(facts, ctx.profile), status='in_sync' if not findings else 'drift', findings=findings,
                         dotenv={'checked': ctx.dotenv is not None, 'key': ctx.key, 'present': bool(value)},
                         grants=facts.get('grants'), next_steps=next_steps_for(ctx, findings))


def cmd_verify(ctx):
    _, _, value = ctx.dotenv_read()
    findings = []
    if os.path.lexists(ctx.pending_path()):
        findings.append({'code': 'pending_credential'})
    facts, more, http = verification(ctx, value, bool(value))
    findings += more
    markers = ctx.markers()
    if ctx.args.after_restore and markers:
        findings.append({'code': 'runtime_authorization_present', 'markers': markers})
    status, code = outcome_status(findings)
    return code, dict(summarize(facts, ctx.profile), status=status, findings=findings, http=http,
                      after_restore=bool(ctx.args.after_restore), runtime_markers_present=markers,
                      writes=[], next_steps=next_steps_for(ctx, findings))


def _receipt(ctx, result, facts):
    if not ctx.args.receipt_dir:
        return None
    directory = Path(ctx.args.receipt_dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = ctx.now().strftime('%Y%m%dT%H%M%S%fZ')
    path = directory / f'{ctx.profile["profile"]}-{stamp}.json'
    body = {'schema_version': 1, 'profile': ctx.profile['profile'], 'profile_sha256': ctx.profile_sha256,
            'user': ctx.user, 'site': facts.get('site'), 'versions': facts.get('versions'),
            'created_at': ctx.now().isoformat(), 'changes': result.get('changes', []),
            'added': result.get('added', []), 'snapshot': result.get('snapshot', {}),
            'custom_permissions_initialized': result.get('custom_permissions_initialized', [])}
    write_new_private(path, (json.dumps(body, indent=2, sort_keys=True) + '\n').encode(), None)
    return str(path)


def cmd_provision(ctx):
    with ctx.lock():
        _, info, _ = ctx.dotenv_read()
        recovered = recover_pending(ctx)
        _, info, value = ctx.dotenv_read()
        facts = ctx.frappe('inspect', authorization=value)
        credential = facts['credential']
        if credential['api_key_present'] or credential['secret_present']:
            if not value or not credential['matches']:
                code = 'credential_mismatch' if value else 'dotenv_credential_missing'
                raise CommandError(code, 'The ERPNext credential is not the one in the dotenv; nothing was changed. '
                                   'Credentials are replaced only by an explicitly confirmed rotation.',
                                   exit_code=EXIT_ACTION,
                                   next_steps=[ctx.command_line('rotate', '--confirm-rotate', ctx.user)])
            result = ctx.frappe('provision')
            credential_action = 'reused'
        elif value:
            raise CommandError('dotenv_credential_unmatched',
                               'The dotenv holds a value for this key but the ERPNext user has no credential; '
                               'review and clear the dotenv key before provisioning', exit_code=EXIT_ACTION)
        else:
            issued = ctx.new_authorization()
            ctx.pending_write('issue', issued, info)
            result = commit_credential(ctx, issued, credential={'authorization': issued, 'mode': 'issue'})
            ctx.dotenv_store(issued)
            ctx.pending_remove()
            value, credential_action = issued, 'issued'
        receipt = _receipt(ctx, result, facts)
    facts, findings, http = verification(ctx, value, True)
    status, code = outcome_status(findings)
    return code, dict(summarize(facts, ctx.profile), status=status, findings=findings, http=http, changes=result['changes'],
                      added=result['added'], custom_permissions_initialized=result['custom_permissions_initialized'],
                      credential_action=credential_action, recovered=recovered, receipt=receipt,
                      next_steps=next_steps_for(ctx, findings))


def cmd_reconcile(ctx):
    with ctx.lock():
        ctx.dotenv_read()
        recovered = recover_pending(ctx, discard=ctx.args.discard_pending)
        _, _, value = ctx.dotenv_read()
        facts = ctx.frappe('inspect', authorization=value)
        findings = assess(ctx.profile, facts, bool(value))
        changes = []
        structural = [f for f in findings if f['code'] in (
            'role_missing', 'role_desk_access_mismatch', 'grant_missing', 'grant_flags_differ', 'role_not_assigned',
            'retired_role_present')]
        if facts.get('user') and structural:
            changes = ctx.frappe('provision')['changes']
    facts, findings, http = verification(ctx, value, bool(value))
    status, code = outcome_status(findings)
    return code, dict(summarize(facts, ctx.profile), status=status, findings=findings, http=http, changes=changes,
                      recovered=recovered, next_steps=next_steps_for(ctx, findings) or (
                          [ctx.command_line('provision')] if not facts.get('user') else []))


def cmd_rotate(ctx):
    if ctx.args.confirm_rotate != ctx.user:
        raise UsageError('--confirm-rotate must repeat the exact user')
    with ctx.lock():
        _, info, _ = ctx.dotenv_read()
        recovered = recover_pending(ctx, allow_rotation_commit=True)
        if recovered and recovered.get('pending') == 'completed':
            _, _, value = ctx.dotenv_read()
            changes = recovered.get('changes', [])
        else:
            facts = ctx.frappe('inspect')
            if not facts.get('user'):
                raise CommandError('user_missing', 'Provision the identity before rotating', exit_code=EXIT_FAILED)
            value = ctx.new_authorization()
            ctx.pending_write('rotate', value, info)
            changes = commit_credential(ctx, value, credential_only=True, credential={
                'authorization': value, 'mode': 'rotate', 'confirm_user': ctx.user})['changes']
            ctx.dotenv_store(value)
            ctx.pending_remove()
    facts, findings, http = verification(ctx, value, True)
    status, code = outcome_status(findings)
    return code, dict(summarize(facts, ctx.profile), status=status, findings=findings, http=http, changes=changes,
                      recovered=recovered, credential_action='rotated',
                      note='Projected runtime environments that carry this key must be projected and authorized '
                           'again before their endpoints run.')


def cmd_rollback(ctx):
    if ctx.args.confirm_rollback != ctx.user:
        raise UsageError('--confirm-rollback must repeat the exact user')
    raw, _ = read_private(Path(ctx.args.receipt), 'provision receipt')
    receipt = json.loads(raw)
    if (receipt.get('profile'), receipt.get('user')) != (ctx.profile['profile'], ctx.user):
        raise UsageError('The receipt belongs to a different profile or user')
    result = ctx.frappe('rollback', added=receipt.get('added') or [], confirm_user=ctx.user)
    return EXIT_OK, {'status': 'ok', 'removed': result['removed'],
                     'note': 'The user, its roles and its credential are unchanged.'}


COMMANDS = {'plan': cmd_plan, 'provision': cmd_provision, 'verify': cmd_verify, 'reconcile': cmd_reconcile,
            'rotate': cmd_rotate, 'rollback': cmd_rollback}


def parser():
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = top.add_subparsers(dest='command', required=True)
    for name in COMMANDS:
        p = sub.add_parser(name)
        p.add_argument('--profile', required=True, help='Reviewed profile name')
        p.add_argument('--user', required=True, help='ERPNext user (email) matching the profile pattern')
        p.add_argument('--site', required=True, help='Frappe site name')
        p.add_argument('--bench-user', help='Native bench owner (default frappe)')
        p.add_argument('--bench-root', help='Bench directory, for example /home/frappe/frappe-bench')
        p.add_argument('--docker-container', help='Bench container name for a containerized test bench')
        p.add_argument('--docker-user', help='User inside the container (default: the image user)')
        p.add_argument('--dotenv', help='Private RootedOps dotenv (mode 600)')
        p.add_argument('--origin', help='Explicit HTTPS ERPNext origin for HTTPS probes')
        p.add_argument('--ca-file', help='CA bundle for the HTTPS probes')
        p.add_argument('--runtime-dir', default='/run/rootedops', help='Volatile authorization marker directory')
        if name in ('plan', 'provision', 'reconcile'):
            p.add_argument('--retire-role', action='append', metavar='ROLE',
                           help='Remove this earlier role from this user only; the role and its permissions stay')
        if name == 'provision':
            p.add_argument('--receipt-dir', help='Directory for the nonsecret provision receipt (rollback input)')
        if name == 'verify':
            p.add_argument('--after-restore', action='store_true',
                           help='Restore posture: verify only and report any runtime authorization marker')
        if name == 'reconcile':
            p.add_argument('--discard-pending', action='store_true',
                           help='Discard an interrupted credential that ERPNext never stored')
        if name == 'rotate':
            p.add_argument('--confirm-rotate', required=True, metavar='USER')
        if name == 'rollback':
            p.add_argument('--receipt', required=True, help='Provision receipt naming the added grants')
            p.add_argument('--confirm-rollback', required=True, metavar='USER')
    return top


def emit(payload, secrets_seen):
    text = json.dumps(payload, sort_keys=True, default=str)
    print(_redact(text, secrets_seen))


def main(argv=None, *, backend=None, http_call=None, now=None):
    args = parser().parse_args(argv)
    now = now or (lambda: datetime.now(timezone.utc))
    ctx = None
    base = {'command': args.command, 'profile': args.profile, 'user': args.user, 'site': args.site}
    try:
        if backend is None:
            launcher, cwd = build_launcher(args)
            backend = SubprocessBackend(launcher, cwd)
        elif args.bench_root or args.docker_container:
            build_launcher(args)
        ctx = Context(args, backend, http_call, now)
        base['profile_sha256'] = ctx.profile_sha256
        base['frappe_module_sha256'] = hashlib.sha256(FRAPPE_SIDE.read_bytes()).hexdigest()
        code, payload = COMMANDS[args.command](ctx)
    except UsageError as exc:
        emit(dict(base, status='usage_error', error=str(exc)), ctx.secrets if ctx else [])
        return EXIT_USAGE
    except CommandError as exc:
        emit(dict(base, status='error' if exc.exit_code != EXIT_ACTION else 'credential_action_required',
                  error=exc.code, detail=exc.detail, **exc.facts), ctx.secrets if ctx else [])
        return exc.exit_code
    emit(dict(base, **payload), ctx.secrets)
    return code


if __name__ == '__main__':
    sys.exit(main())
