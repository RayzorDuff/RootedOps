"""Tests for scripts/provision_erpnext_integration_user.py and its Frappe-side module.

The fake backend runs the real Frappe-side logic (``erpnext_identity_frappe.handle``)
against an in-memory model of Frappe's User, Role, DocPerm and Custom DocPerm
semantics, round-tripping every request and result through JSON as the stdin/stdout
pipe does.
"""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from unittest import mock
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import erpnext_identity_frappe as frappe_side  # noqa: E402
import provision_erpnext_integration_user as tool  # noqa: E402

FLAGS = frappe_side.PERM_FLAGS
DESK_ROLES = {'System Manager', 'Sales Manager', 'Sales User', 'Sales Master Manager', 'Item Manager',
              'Stock Manager', 'Stock User', 'Purchase User', 'Accounts User', 'Accounts Manager'}


def perm(role, *on, permlevel=0, if_owner=0):
    row = {'role': role, 'permlevel': permlevel, 'if_owner': if_owner}
    row.update({f: int(f in on) for f in FLAGS})
    return row


FULL = ('read', 'write', 'create', 'delete', 'report', 'export', 'print', 'email', 'share')
STANDARD = {
    'Item Group': [perm('Item Manager', *FULL), perm('Stock Manager', 'read', 'report'),
                   perm('Stock User', 'read'), perm('Sales User', 'read'), perm('Purchase User', 'read'),
                   perm('Accounts User', 'read'), perm('System Manager', *FULL)],
    'Item': [perm('Item Manager', *FULL), perm('Stock User', 'read'), perm('Sales User', 'read')],
    'Item Price': [perm('Sales Master Manager', *FULL), perm('Sales User', 'read')],
    'Price List': [perm('Sales Master Manager', *FULL), perm('Sales User', 'read')],
    'Commercial Product Content': [perm('System Manager', *FULL), perm('Sales Manager', 'read', 'write', 'create',
                                                                        'export'), perm('Sales User', 'read')],
    'Commerce Channel Mapping': [perm('System Manager', *FULL), perm('Sales Manager', 'read', 'write', 'create',
                                                                      'export'), perm('Sales User', 'read')],
    'Commerce External Receipt': [perm('System Manager', 'read', 'write', 'create'),
                                  perm('Accounts Manager', 'read', 'write', 'create')],
    'Sales Order': [perm('Sales Manager', *FULL), perm('Sales User', 'read', 'write', 'create')],
    'Sales Invoice': [perm('Accounts User', *FULL), perm('Accounts Manager', *FULL)],
    'Payment Entry': [perm('Accounts User', *FULL), perm('Accounts Manager', *FULL)],
    'Bank Account': [perm('Accounts User', *FULL), perm('Accounts Manager', *FULL)],
    'Journal Entry': [perm('Accounts User', *FULL), perm('Accounts Manager', *FULL)],
    'Customer': [perm('Sales User', 'read', 'write', 'create'), perm('Sales Manager', 'read', 'report'),
                 perm('Sales Master Manager', *FULL)],
    'Commerce Order State': [perm('Sales Manager', 'read', 'write', 'create'), perm('Accounts Manager', 'read', 'write', 'create')],
    'Commerce Financial Link': [perm('Accounts Manager', 'read', 'create')],
    'Address': [perm('Sales User', *FULL)],
    'Commerce Customer Link': [perm('Sales Manager', 'read', 'write', 'create')],
    'Company': [perm('Accounts User', 'read'), perm('Accounts Manager', *FULL)],
    'Account': [perm('Accounts User', 'read'), perm('Accounts Manager', *FULL)],
    'Stock Entry': [perm('Stock User', *FULL)],
    'Delivery Note': [perm('Stock User', *FULL)],
    'User': [perm('System Manager', *FULL), perm('Desk User', 'select')],
}


class Crash(BaseException):
    """Simulates the process dying at a chosen point."""


class FakeFrappe:
    """In-memory model of the FrappeAPI adapter with transactional semantics."""

    def __init__(self):
        self.state = {'standard': deepcopy(STANDARD), 'custom': {}, 'users': {},
                      'roles': {r: {'desk_access': 1, 'disabled': 0} for r in DESK_ROLES}}
        self.saved = None
        self.writes = []
        self.fail_after = None
        self.tamper = False

    # transactions
    def _write(self, name):
        if self.saved is None:
            self.saved = deepcopy(self.state)
        self.writes.append(name)
        if self.fail_after == name:
            raise RuntimeError('simulated Frappe failure')

    def commit(self):
        self.saved = None
        self.writes.append('commit')

    def rollback(self):
        if self.saved is not None:
            self.state = self.saved
        self.saved = None

    # reads
    def versions(self):
        return {'frappe': '16.14.0', 'erpnext': '16.0.0'}

    def site(self):
        return 'erp.example.test'

    def doctype_exists(self, doctype):
        return doctype in STANDARD

    def _user_type(self, roles):
        return 'System User' if any(self.state['roles'].get(r, {}).get('desk_access') for r in roles) \
            else 'Website User'

    def user(self, name):
        u = self.state['users'].get(name)
        if not u:
            return None
        return {'name': name, 'enabled': u['enabled'], 'user_type': self._user_type(u['roles']),
                'full_name': u['full_name'], 'roles': sorted(set(u['roles'])), 'api_key_present': bool(u['api_key'])}

    def secret_present(self, name):
        return bool(self.state['users'][name]['api_secret'])

    def credential_matches(self, name, key, secret):
        u = self.state['users'].get(name) or {}
        return bool(u.get('api_key')) and u.get('api_key') == key and u.get('api_secret') == secret

    def role(self, name):
        r = self.state['roles'].get(name)
        return None if r is None else dict(r, name=name)

    def effective_roles(self, user):
        roles = set(self.state['users'][user]['roles']) | {'All', 'Guest'}
        if self._user_type(roles) == 'System User':
            roles.add('Desk User')
        return sorted(roles)

    def _rows(self, doctype):
        if self.state['custom'].get(doctype):
            return 'custom', self.state['custom'][doctype]
        return 'standard', self.state['standard'][doctype]

    def perm_rows(self, doctype):
        source, rows = self._rows(doctype)
        return source, sorted(deepcopy(rows), key=lambda r: (r['role'], r['permlevel'], r['if_owner']))

    def role_grant_doctypes(self, role):
        found = set()
        for table in ('custom', 'standard'):
            for doctype, rows in self.state[table].items():
                found |= {(doctype, r['permlevel']) for r in rows if r['role'] == role}
        return sorted(found)

    def has_permission(self, doctype, ptype, user):
        roles = set(self.effective_roles(user))
        return any(r['role'] in roles and r['permlevel'] == 0 and r[ptype] for r in self._rows(doctype)[1])

    # writes
    def insert_user(self, name, full_name, roles):
        self._write('insert_user')
        self.state['users'][name] = {'full_name': full_name, 'roles': list(roles), 'enabled': 1,
                                     'api_key': '', 'api_secret': ''}

    def add_user_roles(self, name, roles):
        self._write('add_user_roles')
        self.state['users'][name]['roles'] += list(roles)

    def remove_user_roles(self, name, roles):
        self._write('remove_user_roles')
        self.state['users'][name]['roles'] = [r for r in self.state['users'][name]['roles'] if r not in roles]

    def set_credential(self, name, key, secret):
        self._write('set_credential')
        self.state['users'][name].update(api_key=key, api_secret=secret)

    def insert_role(self, name, desk_access):
        self._write('insert_role')
        self.state['roles'][name] = {'desk_access': desk_access, 'disabled': 0}

    def set_role_desk_access(self, name, desk_access):
        self._write('set_role_desk_access')
        self.state['roles'][name]['desk_access'] = desk_access

    def _setup_custom(self, doctype):
        if not self.state['custom'].get(doctype):
            self.state['custom'][doctype] = deepcopy(self.state['standard'][doctype])

    def add_permission(self, doctype, role, permlevel):
        self._write('add_permission')
        self._setup_custom(doctype)
        rows = self.state['custom'][doctype]
        if any((r['role'], r['permlevel'], r['if_owner']) == (role, permlevel, 0) for r in rows):
            return
        row = perm(role, 'read', 'export', permlevel=permlevel)  # Custom DocPerm defaults: read 1, export 1
        rows.append(row)
        if self.tamper:
            rows[0]['write'] = 1 - rows[0]['write']

    def update_permission_property(self, doctype, role, permlevel, ptype, value):
        self._write('update_permission_property')
        self._setup_custom(doctype)
        for row in self.state['custom'][doctype]:
            if (row['role'], row['permlevel'], row['if_owner']) == (role, permlevel, 0):
                row[ptype] = value

    def remove_custom_permission(self, doctype, role, permlevel):
        self._write('remove_custom_permission')
        self.state['custom'][doctype] = [r for r in self.state['custom'][doctype]
                                         if (r['role'], r['permlevel'], r['if_owner']) != (role, permlevel, 0)]


class Harness(unittest.TestCase):
    profile = 'catalog-metadata'
    user = 'catalog-metadata@erp.example.test'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.dotenv = self.dir / '.env'
        self.original = b'# private\nFOO=bar\n  ERP_AUTHORIZATION=token shared:unchanged\nLAST=1'
        self.dotenv.write_bytes(self.original)
        os.chmod(self.dotenv, 0o600)
        (self.dir / 'run').mkdir()
        self.fake = FakeFrappe()
        self.requests = []
        self.crash_op = None

    def tearDown(self):
        self.tmp.cleanup()

    def backend(self, request):
        wire = json.loads(json.dumps(request))
        self.requests.append(wire)
        if self.crash_op == wire['op']:
            self.crash_op = None
            raise Crash()
        return json.loads(json.dumps(frappe_side.handle(wire, self.fake)))

    def cli(self, command, *extra, profile=None, user=None, http_call=None, dotenv=True):
        argv = [command, '--profile', profile or self.profile, '--user', user or self.user,
                '--site', 'erp.example.test', '--bench-user', 'frappe', '--bench-root', '/home/frappe/frappe-bench',
                '--runtime-dir', str(self.dir / 'run')]
        if dotenv:
            argv += ['--dotenv', str(self.dotenv)]
        out = io.StringIO()
        with redirect_stdout(out):
            code = tool.main(argv + list(extra), backend=self.backend, http_call=http_call)
        self.outputs = getattr(self, 'outputs', []) + [out.getvalue()]
        return code, json.loads(out.getvalue())

    def secret(self):
        value = tool.dotenv_value(self.dotenv.read_bytes(), tool.load_profile(self.profile)[0]['dotenv_key'])
        return value, value.split(':', 1)[1] if value else None


class ProvisionTest(Harness):
    def test_fresh_provision_revokes_default_export_and_preserves_seven_permissions(self):
        before = deepcopy(STANDARD['Item Group'])
        code, out = self.cli('provision', '--receipt-dir', str(self.dir / 'receipts'))
        self.assertEqual(code, 0, out)
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(out['credential_action'], 'issued')
        rows = self.fake.state['custom']['Item Group']
        managed = [r for r in rows if r['role'] == 'RootedOps Catalog Metadata']
        self.assertEqual(len(managed), 1)
        self.assertEqual(managed[0]['export'], 0)
        self.assertEqual(managed[0]['read'], 1)
        self.assertEqual(sum(managed[0][f] for f in FLAGS), 1)
        self.assertIn({'change': 'grant_flag_set', 'doctype': 'Item Group', 'permlevel': 0, 'flag': 'export',
                       'value': 0}, out['changes'])
        others = sorted((r for r in rows if r['role'] != 'RootedOps Catalog Metadata'), key=lambda r: r['role'])
        self.assertEqual(others, sorted(before, key=lambda r: r['role']))
        self.assertEqual(len(others), 7)
        self.assertEqual(out['custom_permissions_initialized'], ['Item Group'])
        self.assertEqual(out['user']['user_type'], 'Website User')
        self.assertNotIn('Desk User', out['effective_roles'])
        # dotenv: only the one key appended, everything else byte-for-byte
        raw = self.dotenv.read_bytes()
        self.assertTrue(raw.startswith(self.original + b'\nCOMMERCE_CATALOG_ERP_READ_AUTHORIZATION=token '))
        self.assertEqual(stat.S_IMODE(self.dotenv.stat().st_mode), 0o600)
        self.assertFalse(Path(str(self.dotenv) + '.COMMERCE_CATALOG_ERP_READ_AUTHORIZATION.pending').exists())
        value, secret = self.secret()
        self.assertTrue(self.fake.credential_matches(self.user, value.split()[1].split(':')[0], secret))
        receipt = json.loads(Path(out['receipt']).read_text())
        self.assertEqual(receipt['added'], [{'doctype': 'Item Group', 'role': 'RootedOps Catalog Metadata',
                                             'permlevel': 0, 'if_owner': 0}])
        self.assertNotIn(secret, Path(out['receipt']).read_text())
        self.assertEqual(stat.S_IMODE(Path(out['receipt']).stat().st_mode), 0o600)

    def test_second_provision_is_idempotent(self):
        self.assertEqual(self.cli('provision')[0], 0)
        raw = self.dotenv.read_bytes()
        state = deepcopy(self.fake.state)
        writes = len(self.fake.writes)
        code, out = self.cli('provision')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['changes'], [])
        self.assertEqual(out['credential_action'], 'reused')
        self.assertEqual(self.dotenv.read_bytes(), raw)
        self.assertEqual(self.fake.state, state)
        self.assertEqual(self.fake.writes[writes:], ['commit'])

    def test_existing_identity_is_reused_not_recreated(self):
        # Production-like: role, grant and user created earlier by hand, credential already in the dotenv.
        fake = self.fake
        fake.state['roles']['RootedOps Catalog Metadata'] = {'desk_access': 0, 'disabled': 0}
        fake.state['custom']['Item Group'] = deepcopy(STANDARD['Item Group']) + [
            perm('RootedOps Catalog Metadata', 'read')]
        fake.state['users'][self.user] = {'full_name': 'Existing', 'roles': ['RootedOps Catalog Metadata'],
                                          'enabled': 1, 'api_key': 'existingkey0001', 'api_secret': 'existingsecret'}
        self.dotenv.write_bytes(self.original + b'\nCOMMERCE_CATALOG_ERP_READ_AUTHORIZATION='
                                b'"token existingkey0001:existingsecret"\n')
        raw = self.dotenv.read_bytes()
        state = deepcopy(fake.state)
        code, out = self.cli('provision')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['credential_action'], 'reused')
        self.assertEqual(out['changes'], [])
        self.assertEqual(fake.state, state)
        self.assertEqual(self.dotenv.read_bytes(), raw)
        self.assertNotIn('insert_user', fake.writes)
        self.assertNotIn('set_credential', fake.writes)
        self.assertNotIn('existingsecret', ''.join(self.outputs))

    def test_credential_mismatch_never_rotates_automatically(self):
        self.assertEqual(self.cli('provision')[0], 0)
        good = self.dotenv.read_bytes()
        stale = tool.replace_dotenv_value(good, 'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION', 'token stalekey:stale0secret')
        self.dotenv.write_bytes(stale)
        state = deepcopy(self.fake.state)
        for command in ('provision', 'verify', 'reconcile'):
            code, out = self.cli(command)
            self.assertEqual(code, 3, (command, out))
            self.assertIn('rotate', ' '.join(out['next_steps']))
            self.assertIn('--confirm-rotate ' + self.user, ' '.join(out['next_steps']))
        self.assertEqual(self.fake.state, state)
        self.assertEqual(self.dotenv.read_bytes(), stale)
        self.assertNotIn('stale0secret', ''.join(self.outputs))

    def test_rotation_requires_exact_confirmation_and_replaces_only_the_key(self):
        self.assertEqual(self.cli('provision')[0], 0)
        old_value, old_secret = self.secret()
        code, out = self.cli('rotate', '--confirm-rotate', 'someone@erp.example.test')
        self.assertEqual(code, 2)
        self.assertEqual(self.secret()[0], old_value)
        code, out = self.cli('rotate', '--confirm-rotate', self.user)
        self.assertEqual(code, 0, out)
        new_value, new_secret = self.secret()
        self.assertNotEqual(new_value, old_value)
        self.assertTrue(self.dotenv.read_bytes().startswith(self.original))
        self.assertNotIn('insert_user', self.fake.writes[self.fake.writes.index('commit') + 1:])
        joined = ''.join(self.outputs)
        self.assertNotIn(old_secret, joined)
        self.assertNotIn(new_secret, joined)

    def test_forbidden_role_on_existing_user_refuses_without_changes(self):
        self.fake.state['users'][self.user] = {'full_name': 'x', 'roles': ['System Manager'], 'enabled': 1,
                                               'api_key': '', 'api_secret': ''}
        state = deepcopy(self.fake.state)
        code, out = self.cli('provision')
        self.assertEqual(code, 1)
        self.assertEqual(out['error'], 'forbidden_role_present')
        self.assertEqual(self.fake.state, state)
        self.assertEqual(self.dotenv.read_bytes(), self.original)
        self.assertFalse(list(self.dir.glob('.env.*.pending')))  # refused before storing: discarded

    def test_frappe_failure_rolls_back_every_change(self):
        self.fake.fail_after = 'insert_user'
        state = deepcopy(self.fake.state)
        code, out = self.cli('provision')
        self.assertEqual(code, 1)
        self.assertEqual(out['error'], 'frappe_exception')
        self.assertEqual(self.fake.state, state)
        self.assertEqual(self.dotenv.read_bytes(), self.original)

    def test_preservation_failure_rolls_back(self):
        self.fake.tamper = True
        state = deepcopy(self.fake.state)
        code, out = self.cli('provision')
        self.assertEqual(code, 1)
        self.assertEqual(out['error'], 'preservation_failed')
        self.assertEqual(out['facts']['problems'][0]['doctype'], 'Item Group')
        self.assertEqual(self.fake.state, state)

    def test_rollback_removes_only_added_rows(self):
        code, out = self.cli('provision', '--receipt-dir', str(self.dir / 'receipts'))
        self.assertEqual(code, 0)
        receipt = out['receipt']
        code, out = self.cli('rollback', '--receipt', receipt, '--confirm-rollback', 'other@erp.example.test')
        self.assertEqual(code, 2)
        code, out = self.cli('rollback', '--receipt', receipt, '--confirm-rollback', self.user)
        self.assertEqual(code, 0, out)
        self.assertEqual(out['removed'], [{'doctype': 'Item Group', 'permlevel': 0}])
        rows = self.fake.state['custom']['Item Group']
        self.assertEqual(sorted(rows, key=lambda r: r['role']), sorted(STANDARD['Item Group'], key=lambda r: r['role']))
        self.assertIn(self.user, self.fake.state['users'])  # user and credential stay

    def test_rollback_refuses_rows_of_other_roles(self):
        receipt = self.dir / 'forged.json'
        receipt.write_text(json.dumps({'profile': self.profile, 'user': self.user, 'added': [
            {'doctype': 'Item Group', 'role': 'Item Manager', 'permlevel': 0, 'if_owner': 0}]}))
        os.chmod(receipt, 0o600)
        code, out = self.cli('rollback', '--receipt', str(receipt), '--confirm-rollback', self.user)
        self.assertEqual(code, 1)
        self.assertEqual(out['error'], 'rollback_scope')

    def test_catalog_requests_profile_least_privilege(self):
        user = 'catalog-requests@erp.example.test'
        code, out = self.cli('provision', profile='catalog-requests', user=user)
        self.assertEqual(code, 0, out)
        self.assertEqual(out['user']['user_type'], 'Website User')
        self.assertNotIn('Sales Manager', out['effective_roles'])
        for doctype in ('Item', 'Item Price', 'Price List', 'Commerce External Receipt',
                        'Commercial Product Content', 'Commerce Channel Mapping'):
            row = [r for r in self.fake.state['custom'][doctype] if r['role'] == 'RootedOps Catalog Requests'][0]
            self.assertEqual(row['export'], 0, doctype)
            self.assertEqual(row['delete'], 0, doctype)
        self.assertIn('COMMERCE_CATALOG_ERP_AUTHORIZATION=token ', self.dotenv.read_text())
        self.assertIn('ERP_AUTHORIZATION=token shared:unchanged', self.dotenv.read_text())


    def test_catalog_requests_retires_sales_manager_from_an_earlier_profile(self):
        user = 'catalog-requests@erp.example.test'
        self.fake.state['roles']['RootedOps Catalog Requests'] = {'desk_access': 0, 'disabled': 0}
        self.fake.state['users'][user] = {'full_name': 'RootedOps Catalog Requests', 'enabled': 1, 'api_key': '',
                                          'api_secret': '',
                                          'roles': ['RootedOps Catalog Requests', 'Sales Manager', 'Blogger']}
        code, out = self.cli('plan', profile='catalog-requests', user=user)
        self.assertEqual(code, 0, out)
        self.assertIn({'code': 'retired_role_present', 'role': 'Sales Manager', 'direct': True}, out['findings'])
        code, out = self.cli('provision', profile='catalog-requests', user=user)
        self.assertEqual(code, 0, out)
        roles = self.fake.state['users'][user]['roles']
        self.assertNotIn('Sales Manager', roles)
        self.assertIn('Blogger', roles)  # roles the profile does not name are left alone
        self.assertEqual(out['user']['user_type'], 'Website User')

    def test_reconcile_removes_retired_roles_when_nothing_else_differs(self):
        user = 'order-worker@erp.example.test'
        code, out = self.cli('provision', profile='order-worker', user=user)
        self.assertEqual(code, 0, out)
        secret = self.fake.state['users'][user]['api_secret']
        self.fake.state['users'][user]['roles'] += ['Sales User', 'Accounts Manager']
        code, out = self.cli('verify', profile='order-worker', user=user)
        self.assertEqual(code, 1)
        code, out = self.cli('reconcile', profile='order-worker', user=user)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.state['users'][user]['roles'], ['RootedOps Order Worker'])
        self.assertEqual(self.fake.state['users'][user]['api_secret'], secret)

    def test_order_worker_profile_least_privilege(self):
        user = 'order-worker@erp.example.test'
        code, out = self.cli('provision', profile='order-worker', user=user)
        self.assertEqual(code, 0, out)
        self.assertEqual(out['user']['user_type'], 'Website User')
        self.assertIn('COMMERCE_ORDER_ERP_AUTHORIZATION=token ', self.dotenv.read_text())
        self.assertIn('  ERP_AUTHORIZATION=token shared:unchanged', self.dotenv.read_text())
        for grant in json.loads((ROOT / 'config/erpnext-integration-identities/order-worker.json').read_text())['grants']:
            for flag in ('delete', 'cancel', 'amend', 'export'):
                self.assertEqual(grant[flag], 0, (grant['doctype'], flag))
            if grant['submit']:  # Frappe refuses to submit a document without write
                self.assertEqual(grant['write'], 1, grant['doctype'])

    def test_existing_identity_with_a_differently_named_role_is_reconciled_explicitly(self):
        prior = 'Item Group Reader'
        self.cli('provision')
        account = self.fake.state['users'][self.user]
        key = (account['api_key'], account['api_secret'])
        account['roles'].append(prior)
        self.fake.state['roles'][prior] = {'desk_access': 0, 'disabled': 0}
        dotenv = self.dotenv.read_bytes()
        code, out = self.cli('verify')
        self.assertEqual((code, out['unreviewed_roles']), (0, [prior]))
        code, out = self.cli('reconcile')
        self.assertIn(prior, account['roles'])  # never guessed
        code, out = self.cli('plan', '--retire-role', prior)
        self.assertIn('retired_role_present', [f['code'] for f in out['findings']])
        self.assertIn(prior, account['roles'])
        code, out = self.cli('reconcile', '--retire-role', prior)
        self.assertEqual((code, out['unreviewed_roles']), (0, []), out)
        self.assertEqual(self.fake.state['users'][self.user]['roles'], ['RootedOps Catalog Metadata'])
        self.assertIn(prior, self.fake.state['roles'])
        account = self.fake.state['users'][self.user]
        self.assertEqual((account['api_key'], account['api_secret']), key)
        self.assertEqual(self.dotenv.read_bytes(), dotenv)

    def test_a_reviewed_or_forbidden_role_cannot_be_named_for_retirement(self):
        for role in ('RootedOps Catalog Metadata', 'System Manager'):
            code, out = self.cli('reconcile', '--retire-role', role)
            self.assertEqual(code, 2, out)

    def test_retired_role_cannot_also_be_assigned_or_mandatory(self):
        import provision_erpnext_integration_user as tool
        profile = json.loads((ROOT / 'config/erpnext-integration-identities/catalog-requests.json').read_text())
        for retired in (['RootedOps Catalog Requests'], ['System Manager'], 'Sales Manager'):
            bad = dict(profile, retired_roles=retired)
            self.assertTrue(tool.validate_profile(bad), retired)


class PendingRecoveryTest(Harness):
    def pending(self):
        return list(self.dir.glob('.env.*.pending'))

    def test_crash_before_frappe_commit_completes_issue_on_reconcile(self):
        self.crash_op = 'provision'
        with self.assertRaises(Crash):
            self.cli('provision')
        self.assertEqual(len(self.pending()), 1)
        self.assertEqual(stat.S_IMODE(self.pending()[0].stat().st_mode), 0o600)
        self.assertEqual(self.dotenv.read_bytes(), self.original)
        pending_value = json.loads(self.pending()[0].read_text())['authorization']
        code, out = self.cli('verify')
        self.assertEqual(code, 3)
        self.assertIn('pending_credential', [f['code'] for f in out['findings']])
        self.assertEqual(len(self.pending()), 1)  # verify never writes
        code, out = self.cli('reconcile')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['recovered']['pending'], 'completed')
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.secret()[0], pending_value)
        self.assertNotIn(pending_value.split(':')[1], ''.join(self.outputs))

    def test_crash_after_frappe_commit_completes_dotenv_without_rotation(self):
        with mock.patch.object(tool.Context, 'dotenv_store', side_effect=Crash()):
            with self.assertRaises(Crash):
                self.cli('provision')
        pending_value = json.loads(self.pending()[0].read_text())['authorization']
        self.assertEqual(self.dotenv.read_bytes(), self.original)
        stored = self.fake.state['users'][self.user]['api_secret']
        code, out = self.cli('provision')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['recovered'], {'pending': 'completed', 'committed_in_frappe': True,
                                            'dotenv_updated': True})
        self.assertEqual(out['credential_action'], 'reused')
        self.assertEqual(self.fake.state['users'][self.user]['api_secret'], stored)
        self.assertEqual(self.secret()[0], pending_value)

    def test_uncommitted_rotation_is_not_completed_automatically(self):
        self.assertEqual(self.cli('provision')[0], 0)
        current = self.secret()[0]
        self.crash_op = 'provision'
        with self.assertRaises(Crash):
            self.cli('rotate', '--confirm-rotate', self.user)
        self.assertEqual(len(self.pending()), 1)
        code, out = self.cli('reconcile')
        self.assertEqual(code, 3)
        self.assertEqual(out['error'], 'pending_credential_uncommitted')
        self.assertEqual(self.secret()[0], current)
        code, out = self.cli('provision')
        self.assertEqual(code, 3)
        code, out = self.cli('reconcile', '--discard-pending')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['recovered']['pending'], 'discarded')
        self.assertEqual(self.secret()[0], current)
        self.assertEqual(self.pending(), [])

    def test_interrupted_rotation_resumes_only_through_rotate(self):
        self.assertEqual(self.cli('provision')[0], 0)
        self.crash_op = 'provision'
        with self.assertRaises(Crash):
            self.cli('rotate', '--confirm-rotate', self.user)
        pending_value = json.loads(self.pending()[0].read_text())['authorization']
        code, out = self.cli('rotate', '--confirm-rotate', self.user)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.secret()[0], pending_value)
        self.assertEqual(self.pending(), [])

    def test_pending_for_other_identity_is_a_conflict(self):
        path = self.dir / '.env.COMMERCE_CATALOG_ERP_READ_AUTHORIZATION.pending'
        path.write_text(json.dumps({'profile': 'catalog-metadata', 'user': 'catalog-metadata@other.example.test',
                                    'dotenv_key': 'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION', 'mode': 'issue',
                                    'authorization': 'token abc:def'}))
        os.chmod(path, 0o600)
        code, out = self.cli('reconcile')
        self.assertEqual(code, 3)
        self.assertEqual(out['error'], 'pending_conflict')
        self.assertTrue(path.exists())


class RestoreIsolationTest(Harness):
    def tree(self):
        return {str(p): (p.read_bytes(), p.stat().st_mode) for p in sorted(self.dir.rglob('*')) if p.is_file()}

    def test_verify_after_restore_writes_nothing(self):
        self.assertEqual(self.cli('provision')[0], 0)
        tree = self.tree()
        writes = list(self.fake.writes)
        code, out = self.cli('verify', '--after-restore')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['writes'], [])
        self.assertTrue(out['after_restore'])
        code, out = self.cli('plan')
        self.assertEqual(code, 0)
        self.assertEqual(self.tree(), tree)
        self.assertEqual(self.fake.writes, writes)
        self.assertEqual([r['op'] for r in self.requests[-2:]], ['inspect', 'inspect'])

    def test_after_restore_reports_runtime_authorization(self):
        self.assertEqual(self.cli('provision')[0], 0)
        (self.dir / 'run' / 'catalog-metadata-authorized').write_text('catalog-metadata:abc')
        code, out = self.cli('verify', '--after-restore')
        self.assertEqual(code, 1)
        self.assertIn({'code': 'runtime_authorization_present', 'markers': ['catalog-metadata-authorized']},
                      out['findings'])

    def test_restored_identity_with_missing_dotenv_value_is_not_reissued(self):
        self.assertEqual(self.cli('provision')[0], 0)
        self.dotenv.write_bytes(self.original)
        os.chmod(self.dotenv, 0o600)
        state = deepcopy(self.fake.state)
        code, out = self.cli('verify', '--after-restore')
        self.assertEqual(code, 3)
        self.assertIn('dotenv_credential_missing', [f['code'] for f in out['findings']])
        code, out = self.cli('provision')
        self.assertEqual(code, 3)
        self.assertEqual(out['error'], 'dotenv_credential_missing')
        self.assertEqual(self.fake.state, state)
        self.assertEqual(self.dotenv.read_bytes(), self.original)


class PlanAndDriftTest(Harness):
    def test_plan_reports_drift_and_key_presence_without_value(self):
        code, out = self.cli('plan')
        self.assertEqual(code, 0)
        self.assertEqual(out['status'], 'drift')
        codes = {f['code'] for f in out['findings']}
        self.assertTrue({'user_missing', 'role_missing', 'grant_missing'} <= codes)
        self.assertEqual(out['dotenv'], {'checked': True, 'key': 'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION',
                                         'present': False})
        self.assertEqual(out['versions']['frappe'], '16.14.0')
        self.assertEqual(self.fake.writes, [])

    def test_reconcile_repairs_grant_drift_without_credential_change(self):
        self.assertEqual(self.cli('provision')[0], 0)
        value = self.secret()[0]
        mark = len(self.fake.writes)
        for row in self.fake.state['custom']['Item Group']:
            if row['role'] == 'RootedOps Catalog Metadata':
                row['export'] = 1
        code, out = self.cli('verify')
        self.assertEqual(code, 1)
        self.assertIn('grant_flags_differ', [f['code'] for f in out['findings']])
        code, out = self.cli('reconcile')
        self.assertEqual(code, 0, out)
        self.assertEqual(out['changes'], [{'change': 'grant_flag_set', 'doctype': 'Item Group', 'permlevel': 0,
                                           'flag': 'export', 'value': 0}])
        self.assertEqual(self.secret()[0], value)
        self.assertEqual(self.fake.writes[mark:], ['update_permission_property', 'commit'])

    def test_extra_grant_and_effective_inherited_roles_are_checked(self):
        self.assertEqual(self.cli('provision')[0], 0)
        self.fake.state['custom']['Item'] = deepcopy(STANDARD['Item']) + [perm('RootedOps Catalog Metadata', 'read')]
        self.fake.state['users'][self.user]['roles'].append('Sales User')
        code, out = self.cli('verify')
        self.assertEqual(code, 1)
        codes = [f['code'] for f in out['findings']]
        self.assertIn('extra_grant', codes)
        self.assertIn('forbidden_role', codes)
        self.assertIn('user_type_mismatch', codes)
        self.assertIn({'code': 'permission_probe_failed', 'doctype': 'Item', 'ptype': 'read',
                       'expected': 'denied'}, out['findings'])


def http_error(code, body=b'', headers=None):
    from email.message import Message
    message = Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return HTTPError('https://erp.example.test/x', code, 'x', message, io.BytesIO(body))


FRAPPE_403 = json.dumps({'exc_type': 'PermissionError', '_server_messages': '[]'}).encode()
FRAPPE_401 = json.dumps({'exc_type': 'AuthenticationError'}).encode()
EDGE_403 = b'<!DOCTYPE html><title>Attention Required! | Cloudflare</title>'


TAX_OPTIONS = '/api/method/rootedops_commerce.item_tax_review.tax_classification_options'


class HttpAcceptanceTest(Harness):
    def test_classification(self):
        cf = {'Server': 'cloudflare', 'CF-RAY': '1-ABC'}
        self.assertEqual(tool.classify_http_error(403, cf, FRAPPE_403), 'frappe_denied')
        self.assertEqual(tool.classify_http_error(403, cf, EDGE_403), 'edge_denied')
        self.assertEqual(tool.classify_http_error(403, {}, b''), 'edge_denied')
        self.assertEqual(tool.classify_http_error(401, cf, FRAPPE_401), 'authentication_failed')
        self.assertEqual(tool.classify_http_error(401, cf, b'<html>'), 'edge_denied')
        self.assertEqual(tool.classify_http_error(302, {}, b''), 'redirect_refused')
        self.assertEqual(tool.classify_http_error(404, {}, b'{"exc_type":"DoesNotExistError"}'), 'not_found')

    def call_for(self, allowed_paths, denied=FRAPPE_403, headers=None):
        calls = []

        def call(origin, authorization, path, *, ca_file=None):
            calls.append((origin, path, ca_file, authorization.startswith('token ')))
            if path in allowed_paths:
                return {'data': []}
            raise http_error(403, denied, headers or {'Server': 'cloudflare', 'CF-RAY': '1'})
        return call, calls

    def test_https_probes_use_existing_client_and_expect_frappe_denial(self):
        self.assertEqual(self.cli('provision')[0], 0)
        call, calls = self.call_for({'/api/resource/Item%20Group?limit_page_length=1', TAX_OPTIONS})
        code, out = self.cli('verify', '--origin', 'https://erp.example.test', '--ca-file', '/etc/ssl/ca.pem',
                             http_call=call)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out['http']['allowed']), 2)
        self.assertEqual({r['outcome'] for r in out['http']['denied']}, {'frappe_denied'})
        self.assertEqual(len(calls), 8)
        self.assertTrue(all(c[0] == 'https://erp.example.test' and c[2] == '/etc/ssl/ca.pem' and c[3]
                            for c in calls))

    def test_edge_denial_is_distinguished(self):
        self.assertEqual(self.cli('provision')[0], 0)
        call, _ = self.call_for(set(), denied=EDGE_403)
        code, out = self.cli('verify', '--origin', 'https://erp.example.test', http_call=call)
        self.assertEqual(code, 1)
        self.assertEqual(out['http']['allowed'][0]['outcome'], 'edge_denied')
        self.assertEqual(out['http']['allowed'][0]['edge'], 'cloudflare')
        self.assertEqual({r['outcome'] for r in out['http']['denied']}, {'edge_denied'})
        self.assertIn('http_probe_failed', [f['code'] for f in out['findings']])

    def test_origin_must_be_https(self):
        self.assertEqual(self.cli('provision')[0], 0)
        code, out = self.cli('verify', '--origin', 'http://erp.example.test', http_call=lambda *a, **k: {})
        self.assertEqual(code, 2)

    def test_default_client_is_the_commerce_client(self):
        import commerce_catalog_tax
        self.assertIs(tool.default_http_call(), commerce_catalog_tax.request)


class RedactionTest(Harness):
    def test_no_secret_in_any_output(self):
        self.cli('plan')
        self.cli('provision', '--receipt-dir', str(self.dir / 'r'))
        value, secret = self.secret()
        call = lambda origin, auth, path, ca_file=None: (_ for _ in ()).throw(  # noqa: E731
            http_error(403, FRAPPE_403 + auth.encode()))
        self.cli('verify', '--origin', 'https://erp.example.test', http_call=call)
        self.cli('verify', '--after-restore')
        self.cli('reconcile')
        self.cli('rotate', '--confirm-rotate', self.user)
        new_value, new_secret = self.secret()
        self.cli('plan')
        joined = ''.join(self.outputs)
        for item in (value, secret, new_value, new_secret):
            self.assertNotIn(item, joined)
        for request in self.requests:
            self.assertNotIn('source', request)

    def test_redact_helper(self):
        text = 'failed for token abc123:supersecret and Bearer xyzxyzxyz'
        self.assertNotIn('supersecret', frappe_side.redact(text))
        self.assertNotIn('xyzxyzxyz', frappe_side.redact(text))
        self.assertEqual(frappe_side.redact('value s3cr3t here', ['s3cr3t']), 'value [REDACTED] here')

    def test_frappe_exception_text_is_redacted(self):
        seen = []

        class Leaky(FakeFrappe):
            def set_credential(self, name, key, secret):
                seen.append(secret)
                raise RuntimeError(f'duplicate entry {key}:{secret}')
        self.fake = Leaky()
        code, out = self.cli('provision')
        self.assertEqual(code, 1)
        self.assertEqual(out['error'], 'frappe_exception')
        self.assertIn('[REDACTED]', out['detail'])
        self.assertNotIn(seen[0], ''.join(self.outputs))
        self.assertFalse(list(self.dir.glob('.env.*.pending')))


class DotenvTest(unittest.TestCase):
    def test_replace_preserves_other_bytes_and_quote_style(self):
        raw = b'A=1\r\nexport KEY_AUTHORIZATION="token old:old"\r\n# KEY_AUTHORIZATION=comment\nB=2'
        new = tool.replace_dotenv_value(raw, 'KEY_AUTHORIZATION', 'token new:secret')
        self.assertEqual(new, b'A=1\r\nexport KEY_AUTHORIZATION="token new:secret"\r\n'
                              b'# KEY_AUTHORIZATION=comment\nB=2')
        self.assertEqual(tool.dotenv_value(new, 'KEY_AUTHORIZATION'), 'token new:secret')

    def test_duplicate_key_refused(self):
        with self.assertRaises(tool.CommandError):
            tool.dotenv_value(b'K_AUTHORIZATION=a\nK_AUTHORIZATION=b\n', 'K_AUTHORIZATION')

    def test_private_file_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text('A=1\n')
            os.chmod(path, 0o644)
            with self.assertRaises(tool.CommandError):
                tool.read_private(path)
            os.chmod(path, 0o600)
            link = Path(directory) / 'link'
            link.symlink_to(path)
            with self.assertRaises(tool.CommandError):
                tool.read_private(link)
            self.assertEqual(tool.read_private(path)[0], b'A=1\n')

    def test_malformed_value_refused(self):
        with self.assertRaises(tool.CommandError):
            tool.replace_dotenv_value(b'', 'K_AUTHORIZATION', 'token a:b\nINJECT=1')


class ProfileTest(unittest.TestCase):
    def shipped(self, name):
        return json.loads((tool.PROFILE_DIR / f'{name}.json').read_text())

    def test_shipped_profiles_are_valid(self):
        for path in sorted(tool.PROFILE_DIR.glob('*.json')):
            self.assertEqual(tool.validate_profile(json.loads(path.read_text()), path.stem), [], path.name)
        self.assertEqual({p.stem for p in tool.PROFILE_DIR.glob('*.json')} >= {'catalog-metadata', 'catalog-requests', 'order-worker'},
                         True)

    def test_metadata_profile_matches_accepted_identity(self):
        p = self.shipped('catalog-metadata')
        self.assertEqual(p['user']['user_type'], 'Website User')
        self.assertEqual(p['dotenv_key'], 'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION')
        self.assertEqual([(g['doctype'], [f for f in FLAGS if g[f]]) for g in p['grants']], [('Item Group', ['read'])])
        denied = {pr['path'] for pr in p['http_probes']['denied']}
        for doctype in ('Item', 'Item%20Price', 'Sales%20Order', 'Sales%20Invoice', 'Payment%20Entry', 'Customer'):
            self.assertIn(f'/api/resource/{doctype}?limit_page_length=1', denied)

    def test_rejections(self):
        base = self.shipped('catalog-metadata')
        cases = {
            'export': lambda p: p['grants'][0].update(export=1),
            'missing flag': lambda p: p['grants'][0].pop('select'),
            'unanchored': lambda p: p['user'].update(pattern='catalog@.*'),
            'system manager allowed': lambda p: p['forbidden_roles'].remove('System Manager'),
            'denied granted': lambda p: p['frappe_probes']['denied'].append({'doctype': 'Item Group', 'ptype': 'read'}),
            'assigned and forbidden': lambda p: p['forbidden_roles'].append('RootedOps Catalog Metadata'),
            'bad key': lambda p: p.update(dotenv_key='lower'),
            'bad path': lambda p: p['http_probes']['allowed'].append({'label': 'x', 'path': 'https://evil/'}),
            'unknown key': lambda p: p.update(extra=1),
            'bool flag': lambda p: p['grants'][0].update(read=True),
        }
        for label, change in cases.items():
            profile = deepcopy(base)
            change(profile)
            self.assertTrue(tool.validate_profile(profile, 'catalog-metadata'), label)

    def test_user_must_match_pattern(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / '.env'
            env.write_text('')
            os.chmod(env, 0o600)
            out = io.StringIO()
            with redirect_stdout(out):
                code = tool.main(['plan', '--profile', 'catalog-metadata', '--user', 'admin@erp.example.test',
                                  '--site', 'erp.example.test', '--bench-root', '/home/frappe/frappe-bench'],
                                 backend=lambda r: {'ok': True})
            self.assertEqual(code, 2)


class LauncherTest(unittest.TestCase):
    def args(self, *argv):
        return tool.parser().parse_args(['plan', '--profile', 'catalog-metadata', '--user', 'u', '--site', 's'] +
                                        list(argv))

    def test_native_bench_runs_as_frappe_in_sites(self):
        argv, cwd = tool.build_launcher(self.args('--bench-user', 'frappe', '--bench-root',
                                                  '/home/frappe/frappe-bench'))
        if tool.current_user() != 'frappe':
            self.assertEqual(argv[:6], ['sudo', '-n', '-u', 'frappe', '-H', '--'])
        self.assertIn('/home/frappe/frappe-bench/env/bin/python', argv)
        self.assertEqual(cwd, '/home/frappe/frappe-bench/sites')
        self.assertEqual(argv[-1], tool.BOOTSTRAP)

    def test_container_bench(self):
        argv, cwd = tool.build_launcher(self.args('--docker-container', 'erp-backend-1'))
        self.assertEqual(argv[:6], ['docker', 'exec', '-i', '-w', '/home/frappe/frappe-bench/sites', 'erp-backend-1'])
        self.assertIsNone(cwd)

    def test_names_are_validated(self):
        for argv in (('--docker-container', 'x;rm -rf /'), ('--bench-root', '/home/../etc'),
                     ('--bench-root', 'relative'), ('--bench-root', '/b', '--bench-user', 'Bad User'),
                     ('--docker-container', 'c', '--docker-user', '$(id)')):
            with self.assertRaises(tool.UsageError, msg=argv):
                tool.build_launcher(self.args(*argv))

    def test_subprocess_backend_sends_secret_only_on_stdin(self):
        script = textwrap.dedent('''
            import json, os, sys
            data = json.loads(sys.stdin.buffer.read())
            print("noise from frappe.init")
            seen = data["credential"]["authorization"] in json.dumps(data)
            result = {"ok": True, "has_source": "def main" in data["source"], "stdin_had_secret": seen,
                      "env_has_secret": any(("SENTI" + "NEL") in v for v in os.environ.values())}
            print("%s" + json.dumps(result))
        ''') % frappe_side.RESULT_MARK
        backend = tool.SubprocessBackend([sys.executable, '-c', script], None)
        secret = 'token abcdef:SENTINELsecret'
        result = backend({'op': 'provision', 'credential': {'authorization': secret}})
        self.assertEqual(result, {'ok': True, 'has_source': True, 'stdin_had_secret': True, 'env_has_secret': False})
        self.assertNotIn('SENTINEL', json.dumps(backend.argv))

    def test_subprocess_failure_output_is_redacted(self):
        script = 'import sys; sys.stdin.read(); sys.stderr.write("boom token abcdef:SENTINELsecret"); sys.exit(1)'
        backend = tool.SubprocessBackend([sys.executable, '-c', script], None)
        with self.assertRaises(tool.CommandError) as caught:
            backend({'op': 'inspect', 'authorization': 'token abcdef:SENTINELsecret'})
        self.assertNotIn('SENTINEL', caught.exception.detail)


FAKE_FRAPPE_PACKAGE = '''
import sys, types
__version__ = "16.14.0"
local = types.SimpleNamespace(site=None)
print("frappe.init chatter on stdout")

def init(site, sites_path):
    assert sites_path == "."
    local.site = site

def connect():
    pass

def set_user(user):
    assert user == "Administrator"

def destroy():
    pass

class _DB:
    def exists(self, doctype, name=None):
        return doctype == "DocType"
    def get_value(self, *a, **k):
        return None
db = _DB()

def get_all(*a, **k):
    return []

def get_roles(user):
    return []

def has_permission(*a, **k):
    return False
'''


class FrappeSideEntryTest(unittest.TestCase):
    def test_bootstrap_and_main_with_fake_frappe_package(self):
        """Exercises BOOTSTRAP, main(), stdout isolation and inspect end to end in a subprocess."""
        with tempfile.TemporaryDirectory() as sites:
            package = Path(sites) / 'frappe'
            package.mkdir()
            (package / '__init__.py').write_text(FAKE_FRAPPE_PACKAGE)
            profile = tool.load_profile('catalog-metadata')[0]
            backend = tool.SubprocessBackend([sys.executable, '-E', '-s', '-c', tool.BOOTSTRAP], sites)
            result = backend({'op': 'inspect', 'site': 'erp.example.test', 'profile': profile,
                              'user': 'catalog-metadata@erp.example.test', 'authorization': None})
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['site'], 'erp.example.test')
        self.assertEqual(result['versions']['frappe'], '16.14.0')
        self.assertIsNone(result['user'])
        codes = {f['code'] for f in tool.assess(profile, result, False)}
        self.assertTrue({'user_missing', 'role_missing', 'grant_missing'} <= codes)


class FrappeAPIAdapterTest(unittest.TestCase):
    """Wiring of the real adapter to Frappe's documented APIs."""

    def setUp(self):
        self.frappe = mock.MagicMock()
        self.password = types.ModuleType('frappe.utils.password')
        self.password.get_decrypted_password = mock.MagicMock(return_value='secret')
        self.permissions = types.ModuleType('frappe.permissions')
        self.permissions.add_permission = mock.MagicMock()
        self.permissions.update_permission_property = mock.MagicMock()
        self.modules = mock.patch.dict(sys.modules, {'frappe': self.frappe, 'frappe.utils': mock.MagicMock(),
                                                     'frappe.utils.password': self.password,
                                                     'frappe.permissions': self.permissions})
        self.modules.start()
        self.api = frappe_side.FrappeAPI(self.frappe)

    def tearDown(self):
        self.modules.stop()

    def test_insert_user_without_welcome_mail_or_password(self):
        self.api.insert_user('u@example.test', 'Name', ['R'])
        doc = self.frappe.get_doc.call_args[0][0]
        self.assertEqual(doc['send_welcome_email'], 0)
        self.assertNotIn('new_password', doc)
        self.assertEqual(doc['roles'], [{'role': 'R'}])
        self.frappe.get_doc.return_value.insert.assert_called_once_with(ignore_permissions=True)

    def test_credential_match_uses_password_api(self):
        self.frappe.db.get_value.return_value = 'key'
        self.assertTrue(self.api.credential_matches('u', 'key', 'secret'))
        self.assertFalse(self.api.credential_matches('u', 'key', 'other'))
        self.password.get_decrypted_password.assert_called_with('User', 'u', 'api_secret', raise_exception=False)

    def test_permissions_use_frappe_permission_api(self):
        self.api.add_permission('Item Group', 'R', 0)
        self.permissions.add_permission.assert_called_once_with('Item Group', 'R', 0)
        self.api.update_permission_property('Item Group', 'R', 0, 'export', 0)
        self.permissions.update_permission_property.assert_called_once_with('Item Group', 'R', 0, 'export', 0)

    def test_perm_rows_prefers_custom(self):
        self.frappe.db.exists.return_value = True
        self.frappe.get_all.return_value = [dict(role='R', permlevel=0, if_owner=0, read=1, export=0, name='x')]
        source, rows = self.api.perm_rows('Item Group')
        self.assertEqual(source, 'custom')
        self.frappe.get_all.assert_called_with('Custom DocPerm', filters={'parent': 'Item Group'}, fields=['*'])
        self.assertEqual(rows[0]['read'], 1)
        self.assertNotIn('name', rows[0])

    def test_has_permission_passes_user(self):
        self.api.has_permission('Item', 'read', 'u')
        self.frappe.has_permission.assert_called_once_with('Item', 'read', user='u')


class EndpointCredentialTest(unittest.TestCase):
    def test_catalog_requests_prefers_dedicated_key(self):
        import commerce_order_worker_env
        self.assertIn('COMMERCE_CATALOG_ERP_AUTHORIZATION',
                      commerce_order_worker_env.ROLES['catalog-requests']['optional'])
        source = (ROOT / 'scripts/commerce_catalog_endpoint.py').read_text()
        self.assertIn("env.get('COMMERCE_CATALOG_ERP_AUTHORIZATION')", source)


if __name__ == '__main__':
    unittest.main()
