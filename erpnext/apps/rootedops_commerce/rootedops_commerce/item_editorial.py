"""Permission-checked editorial access from the native ERPNext Item form.

Commercial Product Content stays authoritative. This endpoint does not publish
WooCommerce, change stock, prices, tax or source identity.
"""
import frappe

from rootedops_commerce.item_guard import same_item_description

EDITORIAL_FIELDS = (
    "public_title", "short_description", "full_description",
    "seo_title", "seo_description",
)
# Optional: the ERPNext editorial status. Setting Published here records that
# the content is approved; it does not publish or unhide a WooCommerce product
# (that is a separate reviewed request from Inventory & Commerce Mapping).
PUBLICATION_STATUSES = ("Draft", "Published", "Retired")


@frappe.whitelist(methods=["GET"])
def get_item_editorial(item):
    erp = frappe.get_doc("Item", item)
    erp.check_permission("read")
    doc = frappe.get_doc("Commercial Product Content", item)
    doc.check_permission("read")
    fields = {name: doc.get(name) or "" for name in EDITORIAL_FIELDS}
    gallery = [
        {"image": row.image, "alt_text": row.alt_text, "source_url": row.source_url}
        for row in doc.get("gallery", [])
    ]
    overrides = [
        {"provider": row.provider, "site_key": row.site_key,
         "title": row.title, "short_description": row.short_description,
         "full_description": row.full_description}
        for row in doc.get("channel_overrides", [])
    ]
    return {
        "item": doc.item,
        "source_key": doc.source_key,
        "modified": str(doc.modified),
        "publication_status": doc.publication_status,
        "fields": fields,
        "gallery": gallery,
        "operational_availability": frappe.get_list(
            "Commerce Operational Availability", filters={"item": item},
            fields=["mushroomprocess_ecommerce_id", "available_quantity", "source_observed_at"],
            order_by="mushroomprocess_ecommerce_id asc"
        ),
        "channel_overrides": overrides,
        "can_write": bool(
            doc.has_permission("write") and erp.has_permission("write")
        ),
    }


@frappe.whitelist(methods=["POST"])
def save_item_editorial(item, expected_modified, values):
    erp = frappe.get_doc("Item", item)
    erp.check_permission("write")
    doc = frappe.get_doc("Commercial Product Content", item)
    doc.check_permission("write")
    if doc.item != erp.name:
        frappe.throw("Item/content identity mismatch")
    if str(doc.modified) != str(expected_modified):
        frappe.throw("Editorial record changed since it was opened. Reload before editing.")
    values = frappe.parse_json(values)
    if not isinstance(values, dict) or set(values) - {"publication_status"} != set(EDITORIAL_FIELDS):
        frappe.throw("Only reviewed editorial fields are editable here")
    if not all(isinstance(v, str) for v in values.values()):
        frappe.throw("Editorial fields must contain strings")
    status = values.pop("publication_status", None)
    if status is not None and status not in PUBLICATION_STATUSES:
        frappe.throw("Publication status must be Draft, Published or Retired")
    if not values["public_title"].strip():
        frappe.throw("Public title is required")
    # Fail closed if the native Item was edited independently. The DocType's
    # on_update hook performs the same check for direct Commerce form edits.
    if (erp.item_name or "") != (doc.public_title or ""):
        frappe.throw("Item name differs from authoritative title")
    if not same_item_description(erp.description, erp.item_name, doc.full_description, doc.public_title):
        frappe.throw("Item description differs from authoritative content")
    for name in EDITORIAL_FIELDS:
        doc.set(name, values[name])
    if status is not None:
        doc.publication_status = status
    doc.save()
    return {"item": doc.item, "modified": str(doc.modified),
            "publication_status": doc.publication_status,
            "woo_synchronized": False}
