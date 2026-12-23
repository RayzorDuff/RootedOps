"""Frappe-side half of ``provision_erpnext_integration_user.py``.

The host driver sends this file's source and one JSON request on standard input
to the bench Python (``python -c BOOTSTRAP``), started in the bench ``sites``
directory as the bench user or inside the bench container. The request never
travels in argv or the environment. The result is one JSON line prefixed with
``RESULT_MARK`` on the original standard output; anything Frappe itself prints
goes to standard error.

Operations (``request['op']``):

``inspect``   read-only facts: versions, site, user, effective roles, managed role,
              effective DocPerm rows of each granted doctype, grants of the managed
              role elsewhere, permission probes and credential facts (a match is
              computed here with a constant-time comparison; no secret is returned).
``provision`` create or complete the role, Custom DocPerm grants, user and role
              assignment, and optionally store an issued or explicitly rotated API
              credential; existing rows of every other role must be byte-for-byte
              unchanged or the transaction is rolled back. One commit at the end.
``rollback``  remove only the managed-role Custom DocPerm rows recorded as added
              by an earlier provision receipt; other roles are verified unchanged.

Frappe access is isolated in ``FrappeAPI`` so the logic can be tested without a
bench. Only the standard Frappe APIs listed there are used.
"""
import hmac
import json
import os
import re
import sys

RESULT_MARK = '@@ROOTEDOPS-ERPNEXT-IDENTITY@@ '
PERM_FLAGS = ('read', 'write', 'create', 'delete', 'submit', 'cancel', 'amend', 'report',
              'export', 'import', 'share', 'print', 'email', 'select')
AUTHORIZATION_RE = re.compile(r'^token ([A-Za-z0-9]{1,140}):([A-Za-z0-9]{1,256})$')
TOKEN_TEXT_RE = re.compile(r'(?i)\b(token|basic|bearer)\s+[A-Za-z0-9+/=._:-]{6,}')


class IdentityError(Exception):
    """A definite refusal with a stable code; the message never contains secrets."""

    def __init__(self, code, detail='', **facts):
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.facts = facts


def parse_authorization(value):
    match = AUTHORIZATION_RE.match(value or '')
    if not match:
        raise IdentityError('authorization_malformed', 'Expected "token <api_key>:<api_secret>"')
    return match.group(1), match.group(2)


def redact(text, secrets=()):
    text = str(text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, '[REDACTED]')
    return TOKEN_TEXT_RE.sub(lambda m: m.group(1) + ' [REDACTED]', text)


def _row(record):
    row = {'role': str(record.get('role') or ''), 'permlevel': int(record.get('permlevel') or 0),
           'if_owner': int(record.get('if_owner') or 0)}
    for flag in PERM_FLAGS:
        row[flag] = int(record.get(flag) or 0)
    return row


def _key(row):
    return (row['role'], row['permlevel'], row['if_owner'])


class FrappeAPI:
    """The only place that touches Frappe. Every call is a documented Frappe 15/16 API."""

    def __init__(self, frappe):
        self.f = frappe

    def versions(self):
        result = {'frappe': str(getattr(self.f, '__version__', 'unknown'))}
        try:
            import erpnext
            result['erpnext'] = str(getattr(erpnext, '__version__', 'unknown'))
        except Exception:
            result['erpnext'] = None
        return result

    def site(self):
        return str(getattr(self.f.local, 'site', '') or '')

    def doctype_exists(self, doctype):
        return bool(self.f.db.exists('DocType', doctype))

    def user(self, name):
        if not self.f.db.exists('User', name):
            return None
        doc = self.f.get_doc('User', name)
        return {'name': doc.name, 'enabled': int(doc.enabled or 0), 'user_type': doc.user_type or '',
                'full_name': doc.full_name or '', 'roles': sorted({r.role for r in doc.get('roles') or []}),
                'api_key_present': bool(doc.api_key)}

    def secret_present(self, name):
        from frappe.utils.password import get_decrypted_password
        return bool(get_decrypted_password('User', name, 'api_secret', raise_exception=False))

    def credential_matches(self, name, api_key, api_secret):
        from frappe.utils.password import get_decrypted_password
        stored_key = self.f.db.get_value('User', name, 'api_key') or ''
        stored_secret = get_decrypted_password('User', name, 'api_secret', raise_exception=False) or ''
        key_ok = hmac.compare_digest(stored_key.encode(), api_key.encode())
        secret_ok = hmac.compare_digest(stored_secret.encode(), api_secret.encode())
        return bool(stored_key and stored_secret and key_ok and secret_ok)

    def insert_user(self, name, full_name, roles):
        doc = self.f.get_doc({'doctype': 'User', 'email': name, 'first_name': full_name, 'enabled': 1,
                              'send_welcome_email': 0, 'roles': [{'role': role} for role in roles]})
        doc.flags.no_welcome_mail = True
        doc.insert(ignore_permissions=True)

    def add_user_roles(self, name, roles):
        doc = self.f.get_doc('User', name)
        for role in roles:
            doc.append('roles', {'role': role})
        doc.save(ignore_permissions=True)

    def remove_user_roles(self, name, roles):
        doc = self.f.get_doc('User', name)
        doc.set('roles', [r for r in doc.get('roles') or [] if r.role not in set(roles)])
        doc.save(ignore_permissions=True)

    def set_credential(self, name, api_key, api_secret):
        doc = self.f.get_doc('User', name)
        doc.api_key = api_key
        doc.api_secret = api_secret  # Password field: Frappe encrypts it into __Auth on save
        doc.save(ignore_permissions=True)

    def role(self, name):
        if not self.f.db.exists('Role', name):
            return None
        doc = self.f.get_doc('Role', name)
        return {'name': doc.name, 'desk_access': int(doc.desk_access or 0), 'disabled': int(doc.disabled or 0)}

    def insert_role(self, name, desk_access):
        self.f.get_doc({'doctype': 'Role', 'role_name': name, 'desk_access': int(desk_access)}).insert(
            ignore_permissions=True)

    def set_role_desk_access(self, name, desk_access):
        doc = self.f.get_doc('Role', name)
        doc.desk_access = int(desk_access)
        doc.save(ignore_permissions=True)

    def effective_roles(self, user):
        return sorted(set(self.f.get_roles(user)))

    def has_permission(self, doctype, ptype, user):
        return bool(self.f.has_permission(doctype, ptype, user=user))

    def perm_rows(self, doctype):
        """Effective rows: Custom DocPerm when the doctype has any, otherwise standard DocPerm."""
        if self.f.db.exists('Custom DocPerm', {'parent': doctype}):
            source, table = 'custom', 'Custom DocPerm'
        else:
            source, table = 'standard', 'DocPerm'
        rows = self.f.get_all(table, filters={'parent': doctype}, fields=['*'])
        return source, sorted((_row(r) for r in rows), key=lambda r: (_key(r), json.dumps(r, sort_keys=True)))

    def role_grant_doctypes(self, role):
        found = set()
        for table in ('Custom DocPerm', 'DocPerm'):
            for record in self.f.get_all(table, filters={'role': role}, fields=['parent', 'permlevel']):
                found.add((record.get('parent'), int(record.get('permlevel') or 0)))
        return sorted(found)

    def add_permission(self, doctype, role, permlevel):
        from frappe.permissions import add_permission
        add_permission(doctype, role, permlevel)

    def update_permission_property(self, doctype, role, permlevel, ptype, value):
        from frappe.permissions import update_permission_property
        update_permission_property(doctype, role, permlevel, ptype, value)

    def remove_custom_permission(self, doctype, role, permlevel):
        from frappe.core.doctype.doctype.doctype import validate_permissions_for_doctype
        self.f.db.delete('Custom DocPerm', {'parent': doctype, 'role': role, 'permlevel': permlevel, 'if_owner': 0})
        validate_permissions_for_doctype(doctype, for_remove=True)

    def commit(self):
        self.f.db.commit()

    def rollback(self):
        self.f.db.rollback()


# ---------------------------------------------------------------------------
# Logic (Frappe-independent)

def _probe_doctypes(profile):
    probes = profile.get('frappe_probes') or {}
    return [p['doctype'] for group in ('allowed', 'denied') for p in probes.get(group, [])]


def _grant_doctypes(profile):
    return sorted({g['doctype'] for g in profile['grants']})


def _snapshot(api, doctypes):
    result = {}
    for doctype in doctypes:
        source, rows = api.perm_rows(doctype)
        result[doctype] = {'source': source, 'rows': rows}
    return result


def preservation_problems(before, after, managed_role):
    """Rows of every other role must be unchanged, with none added or removed."""
    problems = []
    for doctype, state in before.items():
        old = sorted(json.dumps(r, sort_keys=True) for r in state['rows'] if r['role'] != managed_role)
        new = sorted(json.dumps(r, sort_keys=True) for r in after[doctype]['rows'] if r['role'] != managed_role)
        if old != new:
            problems.append({'doctype': doctype, 'before': [json.loads(r) for r in old],
                             'after': [json.loads(r) for r in new]})
    return problems


def _managed_row(state, role, permlevel):
    for row in state['rows']:
        if _key(row) == (role, permlevel, 0):
            return row
    return None


def _credential_facts(api, user_name, authorization):
    user = api.user(user_name)
    facts = {'api_key_present': bool(user and user['api_key_present']),
             'secret_present': bool(user and api.secret_present(user_name)), 'matches': None}
    if user and authorization:
        try:
            key, secret = parse_authorization(authorization)
        except IdentityError:
            facts['matches'] = False
            facts['authorization_malformed'] = True
        else:
            facts['matches'] = api.credential_matches(user_name, key, secret)
    return facts


def inspect(api, request):
    profile, user_name = request['profile'], request['user']
    role_name = profile['role']['name']
    missing = sorted({d for d in _grant_doctypes(profile) + _probe_doctypes(profile) if not api.doctype_exists(d)})
    user = api.user(user_name)
    result = {'versions': api.versions(), 'site': api.site(), 'user': user, 'role': api.role(role_name),
              'missing_doctypes': missing, 'effective_roles': None, 'probes': None,
              'grants': _snapshot(api, [d for d in _grant_doctypes(profile) if d not in missing])}
    granted = {(g['doctype'], int(g['permlevel'])) for g in profile['grants']}
    result['role_grants_elsewhere'] = [
        {'doctype': d, 'permlevel': p} for d, p in api.role_grant_doctypes(role_name) if (d, p) not in granted]
    if user:
        result['effective_roles'] = api.effective_roles(user_name)
        probes = {}
        for group in ('allowed', 'denied'):
            probes[group] = [dict(p, result=(api.has_permission(p['doctype'], p['ptype'], user_name)
                                             if p['doctype'] not in missing else None))
                             for p in profile['frappe_probes'][group]]
        result['probes'] = probes
    result['credential'] = _credential_facts(api, user_name, request.get('authorization'))
    return result


def _apply_structure(api, profile, user, user_name, before, changes):
    """Role, managed grants and role assignment; returns the managed rows added."""
    role_cfg = profile['role']
    role_name = role_cfg['name']
    role = api.role(role_name)
    if role is None:
        api.insert_role(role_name, role_cfg['desk_access'])
        changes.append({'change': 'role_created', 'role': role_name})
    elif role['desk_access'] != int(role_cfg['desk_access']):
        api.set_role_desk_access(role_name, role_cfg['desk_access'])
        changes.append({'change': 'role_desk_access_set', 'role': role_name, 'desk_access': role_cfg['desk_access']})

    added = []
    for grant in profile['grants']:
        doctype, permlevel = grant['doctype'], int(grant['permlevel'])
        source, rows = api.perm_rows(doctype)
        current = _managed_row({'rows': rows if source == 'custom' else []}, role_name, permlevel)
        if current is None:
            api.add_permission(doctype, role_name, permlevel)
            added.append({'doctype': doctype, 'role': role_name, 'permlevel': permlevel, 'if_owner': 0})
            changes.append({'change': 'grant_added', 'doctype': doctype, 'permlevel': permlevel})
            source, rows = api.perm_rows(doctype)
            current = _managed_row({'rows': rows}, role_name, permlevel)
            if current is None:
                raise IdentityError('grant_not_created', 'Frappe did not create the managed permission row',
                                    doctype=doctype)
        for flag in PERM_FLAGS:
            desired = int(grant[flag])
            if int(current[flag]) != desired:
                api.update_permission_property(doctype, role_name, permlevel, flag, desired)
                changes.append({'change': 'grant_flag_set', 'doctype': doctype, 'permlevel': permlevel,
                                'flag': flag, 'value': desired})

    after = _snapshot(api, _grant_doctypes(profile))
    problems = preservation_problems(before, after, role_name)
    if problems:
        raise IdentityError('preservation_failed', 'Existing permissions of other roles changed', problems=problems)
    for grant in profile['grants']:
        row = _managed_row(after[grant['doctype']], role_name, int(grant['permlevel']))
        if row is None or any(int(row[f]) != int(grant[f]) for f in PERM_FLAGS):
            raise IdentityError('grant_verification_failed', 'Managed grant does not match the profile',
                                doctype=grant['doctype'])

    if user is None:
        api.insert_user(user_name, profile['user']['full_name'], profile['assign_roles'])
        changes.append({'change': 'user_created', 'user': user_name, 'roles': profile['assign_roles']})
    else:
        absent = [r for r in profile['assign_roles'] if r not in user['roles']]
        if absent:
            api.add_user_roles(user_name, absent)
            changes.append({'change': 'user_roles_added', 'user': user_name, 'roles': absent})
        # Roles an earlier profile version assigned: removed from this integration user only.
        retired = sorted(set(profile.get('retired_roles', [])) & set(user['roles']))
        if retired:
            api.remove_user_roles(user_name, retired)
            changes.append({'change': 'user_roles_retired', 'user': user_name, 'roles': retired})
    return added


def provision(api, request):
    profile, user_name = request['profile'], request['user']
    changes = []
    missing = sorted({d for d in _grant_doctypes(profile) + _probe_doctypes(profile) if not api.doctype_exists(d)})
    if missing:
        raise IdentityError('doctype_missing', 'Profile doctypes are not installed on this site', doctypes=missing)
    user = api.user(user_name)
    forbidden = set(profile['forbidden_roles'])
    if user:
        if not user['enabled']:
            raise IdentityError('user_disabled', 'The existing user is disabled; enable it deliberately first')
        present = sorted(forbidden & set(api.effective_roles(user_name)))
        if present:
            raise IdentityError('forbidden_role_present', 'The existing user holds roles the profile forbids',
                                roles=present)
    credential = request.get('credential')
    if credential:
        key, secret = parse_authorization(credential.get('authorization'))
        facts = _credential_facts(api, user_name, None)
        if credential.get('mode') == 'issue':
            if facts['api_key_present'] or facts['secret_present']:
                raise IdentityError('credential_exists', 'The user already has an API credential; it is never replaced '
                                    'except by an explicitly confirmed rotation')
        elif credential.get('mode') == 'rotate':
            if credential.get('confirm_user') != user_name:
                raise IdentityError('rotation_not_confirmed', 'Rotation requires the exact user confirmation')
            if not user:
                raise IdentityError('user_missing', 'Rotation requires an existing user')
        else:
            raise IdentityError('credential_mode_invalid')

    before = _snapshot(api, _grant_doctypes(profile))
    added = []
    try:
        if not request.get('credential_only'):
            added = _apply_structure(api, profile, user, user_name, before, changes)

        if credential:
            api.set_credential(user_name, key, secret)
            changes.append({'change': 'credential_stored', 'user': user_name, 'mode': credential['mode']})

        refreshed = api.user(user_name)
        effective = set(api.effective_roles(user_name))
        if refreshed['user_type'] != profile['user']['user_type']:
            raise IdentityError('user_type_mismatch', 'Frappe derived a different user type from the assigned roles',
                                expected=profile['user']['user_type'], actual=refreshed['user_type'])
        missing_roles = sorted(set(profile['assign_roles']) - effective)
        present = sorted((forbidden | set(profile.get('retired_roles', []))) & effective)
        if missing_roles or present:
            raise IdentityError('effective_roles_invalid', 'Effective roles do not match the profile',
                                missing=missing_roles, forbidden=present)
        if credential and not api.credential_matches(user_name, key, secret):
            raise IdentityError('credential_not_stored', 'Frappe did not store the credential as sent')
    except Exception:
        api.rollback()
        raise
    api.commit()
    after = _snapshot(api, _grant_doctypes(profile))
    initialized = sorted(d for d in before if before[d]['source'] == 'standard' and after[d]['source'] == 'custom')
    return {'changes': changes, 'snapshot': before, 'added': added, 'custom_permissions_initialized': initialized}


def rollback(api, request):
    profile, user_name = request['profile'], request['user']
    role_name = profile['role']['name']
    if request.get('confirm_user') != user_name:
        raise IdentityError('rollback_not_confirmed', 'Rollback requires the exact user confirmation')
    allowed = {(g['doctype'], int(g['permlevel'])) for g in profile['grants']}
    targets = []
    for row in request.get('added') or []:
        if row.get('role') != role_name or int(row.get('if_owner') or 0) != 0:
            raise IdentityError('rollback_scope', 'Only rows of the managed role can be removed')
        if (row.get('doctype'), int(row.get('permlevel') or 0)) not in allowed:
            raise IdentityError('rollback_scope', 'Receipt row is not part of this profile', doctype=row.get('doctype'))
        targets.append((row['doctype'], int(row.get('permlevel') or 0)))
    doctypes = sorted({d for d, _ in targets})
    before = _snapshot(api, doctypes)
    removed = []
    try:
        for doctype, permlevel in targets:
            if _managed_row(before[doctype], role_name, permlevel) is not None and before[doctype]['source'] == 'custom':
                api.remove_custom_permission(doctype, role_name, permlevel)
                removed.append({'doctype': doctype, 'permlevel': permlevel})
        after = _snapshot(api, doctypes)
        problems = preservation_problems(before, after, role_name)
        if problems:
            raise IdentityError('preservation_failed', 'Rollback changed other roles', problems=problems)
    except Exception:
        api.rollback()
        raise
    api.commit()
    return {'removed': removed}


OPERATIONS = {'inspect': inspect, 'provision': provision, 'rollback': rollback}


def handle(request, api):
    """Run one operation and return a JSON-safe result; errors are returned, not raised."""
    secrets = []
    credential = request.get('credential') or {}
    for value in (credential.get('authorization'), request.get('authorization')):
        if value:
            secrets.append(value)
            match = AUTHORIZATION_RE.match(value)
            if match:
                secrets.append(match.group(2))
    try:
        operation = OPERATIONS[request.get('op')]
    except KeyError:
        return {'ok': False, 'error': 'operation_unknown'}
    try:
        return dict(operation(api, request), ok=True, op=request['op'])
    except IdentityError as exc:
        return json.loads(redact(json.dumps({'ok': False, 'error': exc.code, 'detail': exc.detail,
                                             'facts': exc.facts}, sort_keys=True, default=str), secrets))
    except Exception as exc:  # report the Frappe failure without values it may carry
        return {'ok': False, 'error': 'frappe_exception', 'exception': type(exc).__name__,
                'detail': redact(exc, secrets)[:500]}


def main(request):
    """Entry point inside the bench Python: cwd is the bench ``sites`` directory."""
    result_fd = os.dup(1)
    os.dup2(2, 1)  # anything Frappe prints goes to stderr; the result line stays parseable
    sys.stdout = sys.stderr
    result = None
    try:
        import frappe
        frappe.init(site=request['site'], sites_path='.')
        frappe.connect()
        frappe.set_user('Administrator')
        try:
            result = handle(request, FrappeAPI(frappe))
            result.setdefault('site', str(frappe.local.site))
        finally:
            frappe.destroy()
    except Exception as exc:
        result = {'ok': False, 'error': 'frappe_unavailable', 'exception': type(exc).__name__,
                  'detail': redact(exc)[:300]}
    os.write(result_fd, (RESULT_MARK + json.dumps(result, sort_keys=True, default=str) + '\n').encode())
    os.close(result_fd)
    return 0
