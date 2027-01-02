"""Reviewed integration identities on a real site: exactly their grants, nothing for anyone else (RootedOps #302)."""
import json

import frappe
from frappe.permissions import get_role_permissions
from frappe.tests import IntegrationTestCase

from rootedops_commerce.tests.order_worker import IDENTITY, load_provisioning

BASELINE = 'identity-baseline@example.com'


def rights(user):
    """Every right this user has on every document type, from all of its roles."""
    found = set()
    for doctype in frappe.get_all('DocType', filters={'istable': 0}, pluck='name'):
        allowed = {name for name, value in get_role_permissions(frappe.get_meta(doctype), user=user).items()
                   if value and isinstance(value, int)}
        found |= {(doctype, name) for name in allowed}
    return found


class TestIntegrationIdentities(IntegrationTestCase):
    def test_each_identity_adds_only_its_reviewed_grants(self):
        provisioning = load_provisioning()
        api = provisioning.FrappeAPI(frappe)
        if not frappe.db.exists('User', BASELINE):
            api.insert_user(BASELINE, 'Identity baseline', [])
        for path in sorted((IDENTITY / 'profiles').glob('*.json')):
            profile = json.loads(path.read_text())
            request = dict(op='provision', profile=profile, user=f'{path.stem}+native@example.com')
            with self.subTest(profile=path.stem):
                first = provisioning.handle(request, api)
                self.assertTrue(first['ok'], first)
                self.assertEqual(provisioning.handle(request, api)['changes'], [])
                frappe.clear_cache()
                granted = {(grant['doctype'], flag) for grant in profile['grants']
                           for flag in provisioning.PERM_FLAGS if grant[flag]}
                # Frappe derives select from read.
                added = {right for right in rights(request['user']) - rights(BASELINE)
                         if not (right[1] == 'select' and (right[0], 'read') in granted)}
                self.assertEqual(added, granted - rights(BASELINE))
                facts = provisioning.handle(dict(request, op='inspect'), api)
                self.assertEqual([p for p in facts['probes']['allowed'] if not p['result']], [])
                self.assertEqual([p for p in facts['probes']['denied'] if p['result']], [])
                self.assertEqual(facts['role_grants_elsewhere'], [])
                self.assertEqual(facts['credential'], {'api_key_present': False, 'secret_present': False, 'matches': None})
