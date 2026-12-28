"""Name the ERPNext permission that an integration user lacks, before or after a refusal."""
import frappe

from rootedops_commerce.diagnostics import commerce_rpc

# What posting one paid order needs. config/erpnext-integration-identities/order-worker.json grants exactly these.
POSTING = (
    ('Commerce Order State', 'read'), ('Commerce Order State', 'write'),
    ('Sales Order', 'read'), ('Sales Order', 'write'), ('Sales Order', 'submit'),
    ('Account', 'read'), ('Company', 'select'), ('Customer', 'read'), ('Item', 'read'),
    ('Price List', 'read'), ('Address', 'read'),
    ('Commerce External Receipt', 'read'), ('Commerce External Receipt', 'create'), ('Commerce External Receipt', 'write'),
    ('Sales Invoice', 'read'), ('Sales Invoice', 'create'), ('Sales Invoice', 'write'), ('Sales Invoice', 'submit'),
    ('Payment Entry', 'read'), ('Payment Entry', 'create'), ('Payment Entry', 'write'), ('Payment Entry', 'submit'),
    ('Commerce Financial Link', 'read'), ('Commerce Financial Link', 'create'),
)


def missing():
    """The posting permissions that the current user does not hold, as 'Sales Invoice:submit'."""
    return [f'{doctype}:{ptype}' for doctype, ptype in POSTING if not frappe.has_permission(doctype, ptype)]


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def check():
    """Read only, and only about the caller. It changes nothing and returns no document.
    User Permissions limit the documents of a role that is otherwise complete. The reviewed identity has none."""
    from rootedops_commerce.posting_trial import restricted_by
    from rootedops_commerce.order_service import ORDER_WORKER_ROLE

    lacking, limits = missing(), restricted_by()
    return dict(ready=not lacking and not limits, missing=lacking, user_permissions_on=limits,
                dedicated_role=ORDER_WORKER_ROLE in frappe.get_roles())
