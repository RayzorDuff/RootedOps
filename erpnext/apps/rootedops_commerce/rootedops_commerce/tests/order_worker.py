"""Run commerce RPCs as the reviewed order-worker identity, with exactly the grants of its profile."""
from functools import wraps
import importlib.util
import json
from pathlib import Path

import frappe

# scripts/commerce_frappe_ci.sh mounts the provisioning module and the profiles that production uses.
IDENTITY = Path('/opt/identity')
USER = 'order-worker@example.com'


def provision():
    spec = importlib.util.spec_from_file_location('erpnext_identity_frappe', IDENTITY / 'erpnext_identity_frappe.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    profile = json.loads((IDENTITY / 'profiles/order-worker.json').read_text())
    api, request = module.FrappeAPI(frappe), dict(profile=profile, user=USER)
    module.provision(api, request)
    frappe.clear_cache()
    probes = module.inspect(api, request)['probes']
    wrong = [p for p in probes['allowed'] if not p['result']] + [p for p in probes['denied'] if p['result']]
    if wrong:
        raise AssertionError(f'Order worker permissions differ from the profile: {wrong}')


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
