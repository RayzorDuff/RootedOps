"""Prevent native Item edits from silently diverging from commercial authority.

New/unmanaged Items are unaffected. Reviewed commerce records own the public
name and description; edit them in Commercial Product Content or its Item dialog.

ERPNext rewrites Item.description during its own validation: an empty
description becomes the item name, and Stock Settings "Clean Description HTML"
(on by default) strips attributes, links and unsupported tags. The canonical
Text Editor value therefore cannot be compared byte-for-byte with the stored
Item description. Both sides are compared after the same normalization, so the
authorized projection is accepted while a different direct Item edit is still
refused.
"""
import frappe


def canonical_item_description(description, title):
    """Return the form ERPNext stores for ``description`` on an Item named ``title``."""
    from frappe.utils import strip_html
    from frappe.utils.html_utils import clean_html

    text = description or ""
    if not strip_html(text).strip():
        text = title or ""
    return clean_html(text).strip()


def same_item_description(item_description, item_title, content_description, content_title):
    return canonical_item_description(item_description, item_title) == canonical_item_description(
        content_description, content_title
    )


def enforce_canonical_item_display(doc, method=None):
    if not doc.name:
        return
    linked = frappe.db.get_value(
        "Commercial Product Content",
        {"item": doc.name},
        ["public_title", "full_description"],
        as_dict=True,
    )
    if not linked:
        return
    if (doc.item_name or "") != (linked.public_title or ""):
        frappe.throw(
            "This Item's public title is managed by Commercial Product Content. "
            "Use the Commerce Content editor on Item."
        )
    if not same_item_description(doc.description, doc.item_name, linked.full_description, linked.public_title):
        frappe.throw(
            "This Item's description is managed by Commercial Product Content. "
            "Use the Commerce Content editor on Item."
        )
