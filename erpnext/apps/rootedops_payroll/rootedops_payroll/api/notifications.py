"""Operator entry points for salary slip notifications. None of them changes payroll."""

import frappe
from frappe import _
from frappe.utils import cint

from rootedops_payroll.services import notifications

ROLES = ("System Manager", "HR Manager")


@frappe.whitelist()
def preview_missed_notifications(from_date: str, to_date: str, company: str | None = None):
    """Read-only list of submitted salary slips that were never notified."""
    frappe.only_for(ROLES)
    rows = notifications.missed_notifications(from_date, to_date, company)
    return {"dry_run": True, "count": len(rows), "salary_slips": rows}


@frappe.whitelist(methods=["POST"])
def backfill_notifications(from_date: str, to_date: str, salary_slips, company: str | None = None, dry_run: int = 1):
    """Request notifications for slips the operator selected from the preview."""
    frappe.only_for(ROLES)
    selected = frappe.parse_json(salary_slips) if isinstance(salary_slips, str) else list(salary_slips or [])
    eligible = {row.salary_slip for row in notifications.missed_notifications(from_date, to_date, company)}
    refused = sorted(set(selected) - eligible)
    if refused:
        frappe.throw(_("Not eligible for backfill: {0}. Run the preview again.").format(", ".join(refused)))
    if not cint(dry_run):
        for name in selected:
            notifications.request_salary_slip_notification(frappe.get_doc("Salary Slip", name), operator=True)
    return {"dry_run": bool(cint(dry_run)), "count": len(selected), "salary_slips": selected}


@frappe.whitelist(methods=["POST"])
def retry_notification(salary_slip: str, allow_duplicate: int = 0):
    frappe.only_for(ROLES)
    return notifications.retry_notification(salary_slip, allow_duplicate=bool(cint(allow_duplicate)))


@frappe.whitelist()
def get_notification_statuses(salary_slips):
    frappe.only_for(ROLES)
    names = frappe.parse_json(salary_slips) if isinstance(salary_slips, str) else salary_slips
    return notifications.notification_statuses(names)
