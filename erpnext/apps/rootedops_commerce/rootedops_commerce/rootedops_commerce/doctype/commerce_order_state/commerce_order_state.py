import frappe
from frappe.model.document import Document

from rootedops_commerce.order_service import ORDER_WORKER_ROLE

# People link finance documents as Accounts Manager; the order worker links only the ones it just posted.
FINANCIAL_LINK_ROLES = {'Accounts Manager', 'System Manager', ORDER_WORKER_ROLE}


class CommerceOrderState(Document):
    def validate(self):
        old=self.get_doc_before_save()
        if any(self.get(f) and (not old or self.get(f)!=old.get(f)) for f in ('sales_invoice','payment_entry')):
            if not FINANCIAL_LINK_ROLES & set(frappe.get_roles()):
                frappe.throw('Accounts Manager required for financial links',frappe.PermissionError)
        if not old:return
        for field in ('source_key','provider','site_key','external_order_id','draft_hash'):
            if self.get(field)!=old.get(field):frappe.throw('Source identity and reviewed draft are immutable')
        for field in ('sales_order','sales_invoice','payment_entry'):
            if old.get(field) and self.get(field)!=old.get(field):frappe.throw('Document identity cannot be replaced')
        if any(self.get(f)!=old.get(f) for f in ('sales_invoice','payment_entry')):
            if not FINANCIAL_LINK_ROLES & set(frappe.get_roles()):
                frappe.throw('Accounts Manager required for financial links',frappe.PermissionError)
