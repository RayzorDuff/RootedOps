"""Show why ERPNext refuses to post a cash order, without posting it.

The order is posted as the order worker's own user in one transaction that is always rolled back. Nothing is committed,
queued, mailed or sent. The answer names document types, permissions and code locations; never a customer, an amount
or a credential. This file needs nothing else from this release, so it also runs against an installed earlier one:

    docker exec -i -w /home/frappe/frappe-bench/sites BACKEND ../env/bin/python - SITE ORDER < posting_trial.py
"""
from datetime import datetime, timezone
import hmac
import json
import re
import sys
from traceback import walk_tb
from types import SimpleNamespace
import uuid

import frappe

ROLE = 'RootedOps Order Worker'
POSTED = ('Commerce Order State', 'Sales Order', 'Sales Invoice', 'Payment Entry', 'Commerce External Receipt', 'Commerce Financial Link')


def explain(error):
    """Where a call was refused, and which permission on which document type. Reads no other values."""
    frames, found, step = [], {}, None
    for frame, line in walk_tb(error.__traceback__):
        module, values = frame.f_globals.get('__name__') or '', frame.f_locals
        place = f'{module}.{frame.f_code.co_name}:{line}'
        frames.append(place)
        if module.startswith('rootedops_commerce.'):
            step = place
        if module != 'frappe' and not module.startswith('frappe.'):
            continue
        doctype = values.get('doctype')
        doctype = doctype if isinstance(doctype, str) else getattr(doctype or values.get('self'), 'doctype', None)
        permission = next((values[n] for n in ('perm_type', 'permtype', 'ptype') if isinstance(values.get(n), str)), None)
        if permission is None and module in ('frappe.model.db_query', 'frappe.model.qb_query'):
            permission = 'read'
        if isinstance(doctype, str) and re.fullmatch(r'[A-Za-z][A-Za-z ]{1,60}', doctype) and permission and re.fullmatch('[a-z]{4,8}', permission):
            found = dict(document_type=doctype, permission=permission)
    if found and isinstance(error, frappe.PermissionError):
        # The role may lack the permission, or hold it while a rule about this one document refuses.
        found['level'] = 'document' if frappe.has_permission(found['document_type'], found['permission']) else 'role'
    return dict(found, step=step, frames=frames[-12:])


def restricted_by():
    """Document types to which User Permissions limit the current user. A role check does not see them."""
    from frappe.core.doctype.user_permission.user_permission import get_user_permissions
    return sorted(get_user_permissions(frappe.session.user) or {})


def site_rules():
    """Rules of this site that can refuse a document although the role allows it. Names of document types only."""
    rules = {}
    for doctype, field, filters in (('Server Script', 'reference_doctype', dict(disabled=0)), ('Workflow', 'document_type', dict(is_active=1))):
        rules[doctype] = sorted({n for n in frappe.get_all(doctype, filters=filters, pluck=field) if n in POSTED})
    hooks = frappe.get_hooks('has_permission') or {}
    rules['permission_hooks'] = {name: hooks[name] for name in POSTED if name in hooks}
    return rules


def receipt_for(order_id, site_key):
    """A signed receipt of the staged order, as MushroomProcess would send it. The receipt ID is not a real one."""
    from rootedops_commerce.contract import mapping_key
    from rootedops_commerce.external_receipt import canonical
    from rootedops_commerce.routine_order import policy_for
    state = frappe.get_doc('Commerce Order State', mapping_key('woocommerce', site_key, order_id))
    if not state.sales_order:
        raise ValueError('This order is not staged in ERPNext')
    order = frappe.db.get_value('Sales Order', state.sales_order, ['grand_total', 'currency'], as_dict=True)
    data = dict(provider='woocommerce', site_key=site_key, external_order_id=order_id, processor='cash', state='received',
                verification='mp_operator_receipt', receipt_id=str(uuid.uuid4()), amount=f'{order.grand_total:.2f}', currency=order.currency,
                received_at=datetime.now(timezone.utc).isoformat(), operator='posting-trial', sales_order=state.sales_order,
                source_revision=state.revision, routine_policy_id=policy_for(site_key)['policy_id'])
    secret = (frappe.conf.get('commerce_cash_accounting') or {}).get('evidence_hmac')
    if not isinstance(secret, str):
        raise ValueError('ERP cash evidence key is unavailable')
    return data, hmac.digest(secret.encode(), canonical(data), 'sha256').hex()


def effects(sales_order):
    return dict(order=frappe.db.get_value('Sales Order', sales_order, 'docstatus'),
                invoices=frappe.db.count('Sales Invoice Item', dict(sales_order=sales_order)),
                payments=frappe.db.count('Payment Entry'), receipts=frappe.db.count('Commerce External Receipt'))


def trial(order_id, site_key=None):
    """Post the staged order as the worker, always roll back, and return what happened."""
    import requests
    from rq import Queue
    from rootedops_commerce.routine_cash import post_receipt

    order_id = str(order_id)
    site_key = site_key or (frappe.conf.get('commerce_routine_order') or {}).get('site_key')
    users = [u for u in frappe.get_all('Has Role', filters=dict(role=ROLE, parenttype='User'), pluck='parent', distinct=True)
             if frappe.db.get_value('User', u, 'enabled')]
    if len(users) != 1:
        raise ValueError(f'Exactly one enabled user with the role {ROLE} is expected, found {len(users)}')
    previous, blocked, database = frappe.session.user, dict(commits=0, jobs=0, requests=0), frappe.local.db

    def refuse_commit(*_, **__):
        blocked['commits'] += 1

    def refuse_job(*_, **__):
        blocked['jobs'] += 1
        return SimpleNamespace(id='posting-trial')

    def refuse_request(*_, **__):
        blocked['requests'] += 1
        raise requests.ConnectionError('The posting trial sends nothing')

    kept = Queue.enqueue_call, requests.Session.request, frappe.flags.mute_emails
    data, signature = receipt_for(order_id, site_key)
    before = effects(data['sales_order'])
    report = dict(order=order_id, sales_order=data['sales_order'], posted=False)
    Queue.enqueue_call, requests.Session.request, frappe.flags.mute_emails = refuse_job, refuse_request, True
    database.commit = refuse_commit
    try:
        frappe.set_user(users[0])
        report['user_permissions_on'] = restricted_by()
        try:
            post_receipt(json.dumps(data), signature)
            report['posted'] = True
        except Exception as error:
            report.update(error=type(error).__name__, http_status=getattr(error, 'http_status_code', None), **explain(error))
            if type(error) is ValueError and (report['frames'] or [''])[-1].startswith('rootedops_commerce.'):
                report['reason'] = str(error)  # a fixed sentence of this app
    finally:
        try:
            database.rollback()
        finally:
            del database.commit
            Queue.enqueue_call, requests.Session.request, frappe.flags.mute_emails = kept
            frappe.set_user(previous)
            frappe.clear_messages()
            for doctype, name in (('Sales Order', data['sales_order']), ('Commerce Order State', state_key(site_key, order_id))):
                frappe.clear_document_cache(doctype, name)
    report.update(site_rules=site_rules(), suppressed=blocked, rolled_back=effects(data['sales_order']) == before)
    return report


def state_key(site_key, order_id):
    from rootedops_commerce.contract import mapping_key
    return mapping_key('woocommerce', site_key, order_id)


def main(arguments):
    if len(arguments) not in (2, 3):
        sys.exit('Usage: python - SITE ORDER [SHOP]')
    frappe.init(site=arguments[0])
    frappe.connect()
    try:
        report = trial(*arguments[1:])
    except ValueError as error:
        sys.exit(f'Stopped: {error}')
    finally:
        frappe.db.rollback()
        frappe.destroy()
    print(json.dumps(report, indent=2, sort_keys=True, default=str))


if __name__ == '__main__':
    main(sys.argv[1:])
