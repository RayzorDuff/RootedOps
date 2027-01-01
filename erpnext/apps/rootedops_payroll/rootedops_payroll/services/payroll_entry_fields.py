"""Payroll Entry fields used by the RootedOps lifecycle."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def _field(fieldname, label, fieldtype, insert_after, **extra):
    return dict(
        fieldname=fieldname,
        label=label,
        fieldtype=fieldtype,
        insert_after=insert_after,
        read_only=1,
        no_copy=1,
        allow_on_submit=1,
        **extra,
    )


FIELDS = [
    _field("rootedops_salary_slip_count", "RootedOps Salary Slip Count", "Int", "employees"),
    _field("rootedops_last_processed_on", "RootedOps Last Processed On", "Datetime", "rootedops_salary_slip_count"),
    _field("rootedops_consolidated_journal_entry", "Consolidated Payroll Journal Entry", "Link",
           "rootedops_last_processed_on", options="Journal Entry"),
    _field("rootedops_employee_payment_journal_entry", "Legacy Employee Payment Journal Entry", "Link",
           "rootedops_consolidated_journal_entry", options="Journal Entry"),
    _field("rootedops_tax_reserve_transfer_journal_entry", "Tax Reserve Transfer Journal Entry", "Link",
           "rootedops_employee_payment_journal_entry", options="Journal Entry"),
    _field("rootedops_payroll_summary", "RootedOps Payroll Summary", "Small Text",
           "rootedops_tax_reserve_transfer_journal_entry"),
]


def ensure_payroll_entry_custom_fields():
    """Create only missing fields: existing installations defined some by hand."""
    missing = [
        field
        for field in FIELDS
        if not frappe.db.exists("Custom Field", {"dt": "Payroll Entry", "fieldname": field["fieldname"]})
    ]
    if missing:
        create_custom_fields({"Payroll Entry": missing})
