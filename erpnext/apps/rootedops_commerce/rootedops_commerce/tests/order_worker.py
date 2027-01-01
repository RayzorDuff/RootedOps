"""Run commerce RPCs as the reviewed order-worker identity, with exactly the grants of its profile."""
from contextlib import contextmanager
from functools import wraps
import importlib.util
import json
from pathlib import Path

import frappe

# scripts/commerce_frappe_ci.sh mounts the provisioning module and the profiles that production uses.
IDENTITY = Path('/opt/identity')
USER = 'order-worker@example.com'


def load_provisioning():
    spec = importlib.util.spec_from_file_location('erpnext_identity_frappe', IDENTITY / 'erpnext_identity_frappe.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _identity():
    module = load_provisioning()
    profile = json.loads((IDENTITY / 'profiles/order-worker.json').read_text())
    return module, module.FrappeAPI(frappe), profile


def provision():
    module, api, profile = _identity()
    request = dict(profile=profile, user=USER)
    module.provision(api, request)
    frappe.clear_cache()
    probes = module.inspect(api, request)['probes']
    wrong = [p for p in probes['allowed'] if not p['result']] + [p for p in probes['denied'] if p['result']]
    if wrong:
        raise AssertionError(f'Order worker permissions differ from the profile: {wrong}')


@contextmanager
def lacking(doctype, flag):
    """An installed identity that lost one reviewed grant. Afterwards it is reconciled as the provisioning tool does."""
    module, api, profile = _identity()
    grants = sorted({grant['doctype'] for grant in profile['grants']})
    api.update_permission_property(doctype, profile['role']['name'], 0, flag, 0)
    try:
        yield
    finally:
        module._apply_structure(api, profile, api.user(USER), USER, module._snapshot(api, grants), [])


def as_order_worker(function):
    @wraps(function)
    def call(*args, **kwargs):
        previous = frappe.session.user
        frappe.set_user(USER)
        try:
            return function(*args, **kwargs)
        finally:
            frappe.set_user(previous)

    return call
