from frappe.model.document import Document

import frappe

from rootedops_commerce.item_guard import same_item_description

class CommercialProductContent(Document):
    def validate(self):
        seen = set()
        for row in self.channel_overrides:
            key = (row.provider.strip().lower(), row.site_key.strip())
            if key in seen:
                frappe.throw("Duplicate provider/site override")
            seen.add(key)
            row.provider, row.site_key = key

    def on_update(self):
        """Keep native Item display fields in sync when canonical content is edited.

        No reverse sync from Item, and no Woo publish side effects. Refuse to
        overwrite independently edited Item values instead of guessing priority.
        """
        previous = self.get_doc_before_save()
        if previous is None:
            return
        title_changed = self.public_title != previous.public_title
        description_changed = (self.full_description or "") != (previous.full_description or "")
        if not (title_changed or description_changed):
            return
        item = frappe.get_doc("Item", self.item)
        item.check_permission("write")
        stored_title = item.item_name or ""
        if title_changed and stored_title not in (previous.public_title or "", self.public_title or ""):
            frappe.throw("Native Item title drift: reconcile before editing commercial title")
        # Compare the description in ERPNext's stored form (see item_guard): the
        # Item keeps a cleaned copy, or its title when the description is empty.
        if not (same_item_description(item.description, stored_title,
                                      previous.full_description, previous.public_title)
                or same_item_description(item.description, stored_title,
                                         self.full_description, self.public_title)):
            frappe.throw("Native Item description drift: reconcile before editing commercial content")
        # Project both fields together so an empty description follows a title change.
        item.item_name = self.public_title
        item.description = self.full_description or ""
        item.save()
