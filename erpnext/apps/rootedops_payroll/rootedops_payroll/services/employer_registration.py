"""The employer's Colorado UI registration, and the legacy Company tax fields.

The registration (account number) lives on the Company. Dated employer tax
settings saved by an earlier version kept their own copy; that copy is retained,
never edited, and compared here. Account numbers are never returned or logged.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

ACCOUNT = "rootedops_colorado_ui_employer_account"
SETTING = "RootedOps Employer Tax Setting"
# Company fields describing 2026 and earlier. Slips without a calculation record
# are still recalculated from them, so changing one restates those reports.
HISTORICAL_FIELDS = {
    "rootedops_colorado_ui_enabled": cint,
    "rootedops_colorado_ui_rate": flt,
    "rootedops_colorado_ui_wage_base": flt,
    "rootedops_colorado_ui_effective_date": "date",
    "rootedops_colorado_famli_enabled": cint,
    "rootedops_colorado_famli_employee_rate": flt,
    "rootedops_colorado_famli_employer_rate": flt,
    "rootedops_colorado_famli_wage_base": flt,
    "rootedops_colorado_famli_employer_pays_employee": cint,
    "rootedops_colorado_famli_effective_date": "date",
}


def _clean(value):
    """Compared as text: leading zeros are part of the number."""
    return str(value or "").strip()


def ui_registration(company):
    return _clean(frappe.db.get_value("Company", company, ACCOUNT)) or None


def _copies(company=None):
    if not frappe.db.exists("DocType", SETTING):
        return []
    filters = {"ui_employer_account": ["is", "set"]}
    if company:
        filters["company"] = company
    rows = frappe.get_all(
        SETTING, filters=filters, order_by="company asc, effective_from asc",
        fields=["name", "company", "ui_employer_account", "ui_account_reviewed"],
    )
    return [row for row in rows if _clean(row.ui_employer_account)]


def compare_copies(company=None):
    """Each retained copy against its Company, without any account number."""
    result = []
    for row in _copies(company):
        canonical = ui_registration(row.company)
        if not canonical:
            status = "company_missing"
        elif canonical == _clean(row.ui_employer_account):
            status = "matches"
        else:
            status = "differs_reviewed" if cint(row.ui_account_reviewed) else "differs"
        result.append({"company": row.company, "setting": row.name, "status": status})
    return result


def adopt_missing_registrations():
    """Fill a blank Company registration when every retained copy agrees on one value.

    A value already on a Company is never replaced. Safe to repeat.
    """
    by_company = {}
    for row in _copies():
        by_company.setdefault(row.company, set()).add(_clean(row.ui_employer_account))
    adopted = []
    for company, values in by_company.items():
        if len(values) == 1 and not ui_registration(company):
            frappe.db.set_value("Company", company, ACCOUNT, values.pop(), update_modified=False)
            frappe.get_doc("Company", company).add_comment(
                "Info", "Colorado UI registration copied from the employer tax setting; the Company had none.")
            adopted.append(company)
    return adopted


@frappe.whitelist()
def ui_registration_preflight(company=None):
    """Read-only: whether the retained copies agree with the Company registration."""
    frappe.only_for(("System Manager", "Accounts Manager"))
    rows = compare_copies(company)
    return {"copies": rows, "needs_attention": [row for row in rows if row["status"] in ("differs", "company_missing")]}


@frappe.whitelist()
def confirm_ui_registration(company, apply=0):
    """After checking the Company value is right, stop warning about differing old copies."""
    frappe.only_for(("System Manager", "Accounts Manager"))
    if not ui_registration(company):
        frappe.throw(_("Enter the Colorado UI Employer Account on {0} first.").format(company))
    names = [row["setting"] for row in compare_copies(company) if row["status"] == "differs"]
    if cint(apply):
        for name in names:
            frappe.db.set_value(SETTING, name, "ui_account_reviewed", 1, update_modified=False)
            frappe.get_doc(SETTING, name).add_comment(
                "Info", "Company UI registration confirmed; this record's retained copy differs and is not used.")
    return {"company": company, "settings": names, "applied": bool(cint(apply) and names)}


def protect_historical_tax_fields(doc, method=None):
    """Company validate: the 2026 fields cannot change once payroll depends on them."""
    if doc.is_new():
        return
    stored = frappe.db.get_value("Company", doc.name, list(HISTORICAL_FIELDS), as_dict=True) or {}

    def normal(kind, value):
        if kind == "date":
            return str(getdate(value)) if value else ""
        return kind(value or 0)

    changed = [
        field for field, kind in HISTORICAL_FIELDS.items()
        if normal(kind, doc.get(field)) != normal(kind, stored.get(field))
    ]
    if changed and frappe.db.exists(
            "Salary Slip", {"company": doc.name, "docstatus": 1, "end_date": ["<=", "2026-12-31"]}):
        labels = ", ".join(doc.meta.get_label(field) for field in changed)
        frappe.throw(
            _("{0} describe payroll already calculated through 2026 and cannot be changed. "
              "Add a {1} record for the dates that need different settings.").format(labels, SETTING))
