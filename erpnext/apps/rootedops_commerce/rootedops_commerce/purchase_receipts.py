"""Read-only ERPNext adapter and endpoint for purchase_receipt_contract (#1, MushroomProcess #84).

Disabled until mp_purchase_receipt_read_enabled is set in site_config.json. It changes no document and
records no RootedOps Integration Event: that registry is for events that create ERP documents. The
MushroomProcess receipt ledger keeps the durable state, the attempts and the errors of this read.
"""
import frappe

from rootedops_commerce.diagnostics import commerce_rpc
from rootedops_commerce.purchase_receipt_contract import MAX_LINES, build


class ErpnextReceipts:
    def read(self, request):
        receipts = frappe.get_all(
            "Purchase Receipt",
            filters=[["company", "=", request["company"]], ["docstatus", "in", [1, 2]], ["is_return", "=", 0],
                     ["posting_date", "between", [request["posted_from"], request["posted_to"]]]],
            fields=["name", "company", "docstatus", "status", "is_return", "supplier", "supplier_name",
                    "posting_date", "posting_time", "modified"],
            limit_page_length=0)
        lines = receipts and frappe.get_all(
            "Purchase Receipt Item",
            filters=[["parenttype", "=", "Purchase Receipt"], ["parent", "in", [r["name"] for r in receipts]],
                     ["item_code", "in", request["item_codes"]]],
            fields=["name", "parent", "idx", "item_code", "item_name", "description", "qty", "rejected_qty", "uom",
                    "conversion_factor", "stock_qty", "stock_uom", "warehouse", "batch_no",
                    "serial_and_batch_bundle", "purchase_order"],
            limit_page_length=MAX_LINES + 1)
        batches, returned = {}, {}
        bundles = [line["serial_and_batch_bundle"] for line in lines if line["serial_and_batch_bundle"]]
        for entry in bundles and frappe.get_all(
                "Serial and Batch Entry", filters=[["parent", "in", bundles]],
                fields=["parent", "batch_no", "qty"], limit_page_length=0):
            batches.setdefault(entry["parent"], []).append(entry)
        # A return is a separate Purchase Receipt with negative quantities that names the original row.
        for row in lines and frappe.get_all(
                "Purchase Receipt Item",
                filters=[["parenttype", "=", "Purchase Receipt"], ["docstatus", "=", 1], ["qty", "<", 0],
                         ["purchase_receipt_item", "in", [line["name"] for line in lines]]],
                fields=["purchase_receipt_item", "qty"], limit_page_length=0):
            returned[row["purchase_receipt_item"]] = returned.get(row["purchase_receipt_item"], 0) - row["qty"]
        for line in lines:
            line["description"] = frappe.utils.strip_html(line["description"] or "")
        return {"time_zone": frappe.utils.get_system_timezone(), "receipts": receipts, "lines": lines or [],
                "batches": batches, "returned": returned}


@frappe.whitelist(methods=["POST"])
@commerce_rpc
def list_lines(payload):
    if not frappe.conf.get("mp_purchase_receipt_read_enabled"):
        frappe.throw("Purchase receipt reading is disabled")
    frappe.has_permission("Purchase Receipt", "read", throw=True)
    from rootedops_commerce.posting_trial import restricted_by
    if restricted_by():
        # A partial list would look like receipts that no longer exist.
        frappe.throw("User Permissions limit this user; the receipt list would be incomplete",
                     frappe.PermissionError)
    return build(frappe.parse_json(payload), ErpnextReceipts())
