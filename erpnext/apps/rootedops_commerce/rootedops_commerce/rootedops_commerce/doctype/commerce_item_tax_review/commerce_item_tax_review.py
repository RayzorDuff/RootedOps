from frappe.model.document import Document
import frappe


class CommerceItemTaxReview(Document):
    def validate(self):
        if not self.is_new():
            frappe.throw('Commerce Item tax reviews are immutable')

    def on_trash(self):
        frappe.throw('Commerce Item tax reviews are retained for paid orders')
