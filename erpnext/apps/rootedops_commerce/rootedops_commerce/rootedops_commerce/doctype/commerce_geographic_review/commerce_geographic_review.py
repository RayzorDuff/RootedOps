import frappe
from frappe.model.document import Document


class CommerceGeographicReview(Document):
    def validate(self):
        if not self.is_new():
            frappe.throw('Commerce geographic reviews are immutable')

    def on_trash(self):
        frappe.throw('Commerce geographic reviews are retained for order evidence')
