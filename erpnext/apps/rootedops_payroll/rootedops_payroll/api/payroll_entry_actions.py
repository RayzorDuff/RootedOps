import functools
import hashlib
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import getdate, now_datetime

from rootedops_payroll.services.payroll_engine import (
    build_consolidated_payroll_cash_flow_preview,
    build_consolidated_payroll_journal_entry_preview,
    create_consolidated_payroll_journal_entry_draft,
    create_consolidated_tax_reserve_transfer_journal_entry_draft,
    assert_salary_slip_consistent,
    finalize_custom_salary_slip,
    get_employee_payroll_context,
    get_employees_with_attendance_in_period,
    run_batched_hourly_payroll,
    submit_custom_salary_slip,
    summarize_consolidated_payroll_liabilities,
)
from rootedops_payroll.services import tax_context

from rootedops_payroll.services.employee_payments import (
    create_employee_payroll_payment_drafts,
    get_employee_payroll_payment_statuses,
    summarize_employee_payment_statuses,
)

PAYROLL_ENTRY_FIELD_CONSOLIDATED_JE = "rootedops_consolidated_journal_entry"
PAYROLL_ENTRY_FIELD_EMPLOYEE_PAYMENT_JE = "rootedops_employee_payment_journal_entry"
PAYROLL_ENTRY_FIELD_TAX_RESERVE_TRANSFER_JE = "rootedops_tax_reserve_transfer_journal_entry"
PAYROLL_LOCK_WAIT_SECONDS = 20


@contextmanager
def payroll_company_lock(company: str):
    """Serialize payroll changes for one company across requests and workers."""
    key = hashlib.sha1(f"{frappe.conf.db_name}:{company}".encode()).hexdigest()
    name = f"rootedops_payroll:{key}"
    if frappe.db.sql("select get_lock(%s, %s)", (name, PAYROLL_LOCK_WAIT_SECONDS))[0][0] != 1:
        frappe.throw(
            _("Another payroll operation is running for {0}. Wait for it to finish, reload, and retry.").format(
                company
            )
        )
    try:
        # Start a new snapshot so that work committed by the previous holder is visible.
        frappe.db.commit()
        try:
            yield
        except Exception:
            frappe.db.rollback()
            raise
        frappe.db.commit()
    finally:
        frappe.db.sql("select release_lock(%s)", (name,))


def _locked_payroll_operation(function):
    @functools.wraps(function)
    def wrapper(payroll_entry_name: str):
        company = frappe.db.get_value("Payroll Entry", payroll_entry_name, "company")
        if not company:
            return function(payroll_entry_name)
        frappe.has_permission("Payroll Entry", "write", payroll_entry_name, throw=True)
        with payroll_company_lock(company):
            return function(payroll_entry_name)

    return wrapper


@frappe.whitelist()
def preview_nacha_payroll(payroll_entry_name: str, profile_name: str, effective_entry_date: str):
    """Return a read-only, non-sensitive Phase D ACH export plan."""
    from rootedops_payroll.services.nacha_payroll import resolve_nacha_payroll_export_plan

    return resolve_nacha_payroll_export_plan(
        payroll_entry_name=payroll_entry_name,
        profile_name=profile_name,
        effective_entry_date=effective_entry_date,
    )


def _get_payroll_entry_context(payroll_entry_name: str):
    if not frappe.db.exists("Payroll Entry", payroll_entry_name):
        frappe.throw(_("Payroll Entry {0} not found.").format(payroll_entry_name))

    pe = frappe.get_doc("Payroll Entry", payroll_entry_name)

    if not pe.company:
        frappe.throw(_("Payroll Entry must have a Company."))

    if not pe.start_date or not pe.end_date:
        frappe.throw(_("Payroll Entry must have Start Date and End Date."))

    return pe, {
        "company": pe.company,
        "start_date": getdate(pe.start_date),
        "end_date": getdate(pe.end_date),
        "payment_date": getdate(pe.get(tax_context.PAYMENT_DATE)) if pe.get(tax_context.PAYMENT_DATE) else None,
    }


def _require_payment_date(ctx):
    if not ctx.get("payment_date"):
        frappe.throw(
            _("Enter the Payment Date on the Payroll Entry and save it. It is the date employees are paid, "
              "and it selects the tax year and rules.")
        )
    return ctx["payment_date"]

def _require_payroll_entry_columns(*fieldnames):
    missing = [
        fieldname
        for fieldname in fieldnames
        if not frappe.db.has_column("Payroll Entry", fieldname)
    ]
    if missing:
        frappe.throw(
            _(
                "Payroll Entry is missing required custom fields: {0}. "
                "Run the Payroll Entry custom field setup before using downstream JE actions."
            ).format(", ".join(missing))
        )

def _get_employees_for_payroll_entry(pe, ctx):
    selected_employees = []

    for row in (pe.get("employees") or []):
        employee = row.get("employee") if isinstance(row, dict) else getattr(row, "employee", None)
        if employee:
            selected_employees.append(employee)

    selected_employees = list(dict.fromkeys(selected_employees))

    if selected_employees:
        return selected_employees

    employees = get_employees_with_attendance_in_period(
        start_date=ctx["start_date"],
        end_date=ctx["end_date"],
        company=ctx["company"],
    )

    if not employees:
        frappe.throw(
            _("No employees were selected on Payroll Entry, and no employees with attendance were found for {0} to {1} in {2}.").format(
                ctx["start_date"], ctx["end_date"], ctx["company"]
            )
        )

    return employees

def _build_summary_text(result):
    liability = result.get("consolidated_liability_summary") or {}
    je_preview = result.get("consolidated_journal_entry_preview") or {}

    lines = [
        f"Employees: {result.get('employee_count', 0)}",
        f"Gross Wages: {liability.get('gross_wages', 0)}",
        f"Net Pay: {liability.get('net_pay', 0)}",
        f"Employee Taxes: {liability.get('employee_tax_total', 0)}",
        f"Employer Taxes: {liability.get('employer_tax_total', 0)}",
        f"Total Payroll Expense: {liability.get('total_payroll_expense', 0)}",
        f"JE Balanced: {'Yes' if je_preview.get('is_balanced') else 'No'}",
        f"Salary Slips: {len(result.get('salary_slip_names', []))}",
    ]
    return "\n".join(lines)


def _write_payroll_entry_summary(pe, result, journal_entry_name=None):
    updates = {
        "rootedops_salary_slip_count": len(result.get("salary_slip_names", [])),
        "rootedops_payroll_summary": _build_summary_text(result),
        "rootedops_last_processed_on": now_datetime(),
    }

    if journal_entry_name:
        updates["rootedops_consolidated_journal_entry"] = journal_entry_name

    pe.db_set(updates, update_modified=True)


def _get_existing_link(pe, fieldname, label):
    existing = pe.get(fieldname)
    if existing:
        frappe.throw(_("This Payroll Entry already has a {0}: {1}").format(label, existing))


def _write_payroll_entry_links(pe, **updates):
    filtered = {k: v for k, v in updates.items() if v}
    if filtered:
        pe.db_set(filtered, update_modified=True)


def _extract_journal_entry_name(result):
    if isinstance(result, dict):
        return result.get("journal_entry_name") or result.get("journal_entry") or result.get("name")
    return getattr(result, "name", None)


def _salary_component_amount(slip, component_name: str) -> float:
    total = 0.0
    for row in list(slip.earnings) + list(slip.deductions):
        if (row.salary_component or "") == component_name:
            total += float(row.amount or 0)
    return round(total, 2)


def _build_payroll_result_from_existing_slip(slip_name: str):
    slip = frappe.get_doc("Salary Slip", slip_name)
    payroll_ctx = get_employee_payroll_context(slip.employee, company=slip.company)

    gross = float(slip.gross_pay or 0)
    total_deduction = float(slip.total_deduction or 0)
    net_pay = float(slip.net_pay or 0)

    ss_employee = _salary_component_amount(slip, "Social Security")
    medicare_employee = _salary_component_amount(slip, "Medicare")
    federal_withholding = _salary_component_amount(slip, "Federal Withholding")
    colorado_withholding = _salary_component_amount(slip, "Colorado Withholding")
    colorado_famli_employee = _salary_component_amount(slip, "Colorado FAMLI")

    # The recorded calculation; slips from before it existed are recalculated as before.
    employer = tax_context.slip_employer_amounts(slip, legacy_date=slip.end_date)
    ss_employer = employer["social_security"]
    medicare_employer = employer["medicare"]
    colorado_famli = employer["colorado_famli"]

    hourly_wage = _salary_component_amount(slip, "Hourly Wage")
    overnight_shift_pay = _salary_component_amount(slip, "Overnight Shift Pay")

    default_flat = float(
        frappe.db.get_value("Employee", slip.employee, "rootedops_overnight_flat_amount") or 100.0
    )
    overnight_shift_count = 0
    if default_flat and overnight_shift_pay:
        overnight_shift_count = int(round(overnight_shift_pay / default_flat))

    employee_tax_total = round(
        ss_employee + medicare_employee + federal_withholding + colorado_withholding
        + colorado_famli_employee, 2
    )
    colorado_ui_profile = employer["ui_profile"]
    colorado_ui_detail = employer["colorado_ui"]
    colorado_ui_employer = colorado_ui_detail["amount"]
    employer_tax_total = round(
        ss_employer + medicare_employer + colorado_ui_employer
        + colorado_famli["employer_expense"], 2
    )

    return {
        "employee": slip.employee,
        "employee_name": slip.employee_name,
        "slip_name": slip.name,
        "company": slip.company,
        "currency": slip.currency,
        "payment_days": float(slip.payment_days or 0),
        "total_working_days": float(slip.total_working_days or 0),
        "hours": float(getattr(slip, "total_working_hours", 0) or 0),
        "hourly_hours": float(getattr(slip, "total_working_hours", 0) or 0),
        "hourly_gross": round(hourly_wage, 2),
        "overnight_flat_pay": round(overnight_shift_pay, 2),
        "overnight_shift_count": overnight_shift_count,
        "gross": round(gross, 2),
        "gross_pay_field": round(gross, 2),
        "total_deduction_field": round(total_deduction, 2),
        "net_pay": round(net_pay, 2),
        "ss_employee": round(ss_employee, 2),
        "medicare_employee": round(medicare_employee, 2),
        "federal_withholding": round(federal_withholding, 2),
        "colorado_withholding": round(colorado_withholding, 2),
        "colorado_famli_employee": round(colorado_famli_employee, 2),
        "employee_tax_total": round(employee_tax_total, 2),
        "ss_employer": round(ss_employer, 2),
        "medicare_employer": round(medicare_employer, 2),
        "colorado_ui_employer": round(colorado_ui_employer, 2),
        "colorado_ui_taxable_wages": colorado_ui_detail["taxable_wages"],
        "colorado_ui_excess_wages": colorado_ui_detail["excess_wages"],
        "colorado_ui_profile": colorado_ui_profile,
        "colorado_famli_employer": colorado_famli["employer_expense"],
        "colorado_famli_statutory_employer": colorado_famli["statutory_employer_premium"],
        "colorado_famli_employee_premium": colorado_famli["employee_premium"],
        "colorado_famli_gross_wages": colorado_famli["gross_wages"],
        "colorado_famli_taxable_wages": colorado_famli["taxable_wages"],
        "colorado_famli_excess_wages": colorado_famli["excess_wages"],
        "employer_tax_total": round(employer_tax_total, 2),
        "total_payroll_expense": round(gross + employer_tax_total, 2),
        "payroll_payable_account": payroll_ctx.get("payroll_payable_account"),
        "cost_center": payroll_ctx.get("cost_center"),
    }


def _build_result_from_existing_salary_slips(pe, ctx, employees, submitted_only=False):
    slips = _get_salary_slips_for_payroll_entry(employees, ctx)
    if submitted_only:
        slips = [row for row in slips if row.get("docstatus") == 1]

    if not slips:
        return None

    payroll_results = [
        _build_payroll_result_from_existing_slip(row["name"])
        for row in slips
    ]

    return {
        "employee_count": len(payroll_results),
        "salary_slip_names": [row["slip_name"] for row in payroll_results],
        "payroll_results": payroll_results,
        "consolidated_liability_summary": summarize_consolidated_payroll_liabilities(payroll_results),
        "consolidated_journal_entry_preview": build_consolidated_payroll_journal_entry_preview(
            payroll_results=payroll_results,
            posting_date=ctx["end_date"],
            company=ctx["company"],
        ),
    }


def _get_existing_link(pe, fieldname, label):
    existing = pe.get(fieldname)
    if existing and not frappe.db.exists("Journal Entry", existing):
        pe.db_set(fieldname, None, update_modified=False)
        pe.reload()
        existing = None

    if existing:
        frappe.throw(_("This Payroll Entry already has a {0}: {1}").format(label, existing))


def _assert_no_active_legacy_employee_payment_link(pe):
    """Block Phase-3 employee payments only when the legacy consolidated JE is active.

    A cancelled legacy consolidated payment JE no longer clears Payroll Payable and
    therefore does not prevent prospective employee-specific settlement. The link is
    retained for audit/history rather than being silently cleared.
    """
    existing = pe.get(PAYROLL_ENTRY_FIELD_EMPLOYEE_PAYMENT_JE)
    if not existing:
        return None

    if not frappe.db.exists("Journal Entry", existing):
        pe.db_set(PAYROLL_ENTRY_FIELD_EMPLOYEE_PAYMENT_JE, None, update_modified=False)
        pe.reload()
        return None

    docstatus = frappe.db.get_value("Journal Entry", existing, "docstatus")
    if int(docstatus or 0) != 2:
        frappe.throw(
            _("This Payroll Entry already has an active legacy consolidated employee payment Journal Entry: {0}").format(
                existing
            )
        )
    return existing


def _finalize_salary_slips_in_result(result):
    slip_names = list(dict.fromkeys(result.get("salary_slip_names", []) or []))
    finalized = []

    for slip_name in slip_names:
        finalize_custom_salary_slip(slip_name)
        finalized.append(slip_name)

    result["salary_slip_names"] = finalized
    return finalized


def _get_salary_slips_for_payroll_entry(employees, ctx):
    if not employees:
        return []

    return frappe.get_all(
        "Salary Slip",
        filters={
            "employee": ["in", employees],
            "start_date": ctx["start_date"],
            "end_date": ctx["end_date"],
            "docstatus": ["!=", 2],
        },
        fields=["name", "employee", "docstatus"],
        order_by="creation asc",
    )


def _run_payroll_for_entry(pe, ctx, finalize_slips=True):
    employees = _get_employees_for_payroll_entry(pe, ctx)
    result = run_batched_hourly_payroll(
        employees=employees,
        start_date=ctx["start_date"],
        end_date=ctx["end_date"],
        company=ctx["company"],
        payment_date=_require_payment_date(ctx),
    )

    if finalize_slips:
        _finalize_salary_slips_in_result(result)

    return employees, result


@frappe.whitelist()
@_locked_payroll_operation
def preview_attendance_payroll(payroll_entry_name: str):
    pe, ctx = _get_payroll_entry_context(payroll_entry_name)
    employees, result = _run_payroll_for_entry(pe, ctx)

    _write_payroll_entry_summary(pe, result)

    return {
        "payroll_entry": pe.name,
        "employees": employees,
        "summary": {
            "employee_count": result.get("employee_count", 0),
            "salary_slip_names": result.get("salary_slip_names", []),
            "consolidated_liability_summary": result.get("consolidated_liability_summary"),
            "consolidated_register": result.get("consolidated_register"),
            "consolidated_journal_entry_preview": result.get("consolidated_journal_entry_preview"),
            "auto_attendance_result": result.get("auto_attendance_result"),
            "payroll_results": result.get("payroll_results", []),
        },
    }




@frappe.whitelist()
@_locked_payroll_operation
def preview_payroll_cash_flow(payroll_entry_name: str):
    pe, ctx = _get_payroll_entry_context(payroll_entry_name)
    employees, result = _run_payroll_for_entry(pe, ctx)

    cash_flow_preview = build_consolidated_payroll_cash_flow_preview(
        payroll_results=result.get("payroll_results", []),
        company=ctx["company"],
        posting_date=ctx["end_date"],
    )

    _write_payroll_entry_summary(pe, result)

    return {
        "payroll_entry": pe.name,
        "employees": employees,
        "summary": {
            "employee_count": result.get("employee_count", 0),
            "salary_slip_names": result.get("salary_slip_names", []),
            "consolidated_liability_summary": result.get("consolidated_liability_summary"),
            "consolidated_journal_entry_preview": result.get("consolidated_journal_entry_preview"),
            "consolidated_cash_flow_preview": cash_flow_preview,
            "payroll_results": result.get("payroll_results", []),
        },
    }


def _assign_payment_dates(slips, ctx):
    """Every draft must be calculated for the Payroll Entry's Payment Date.

    A draft calculated before payment dates existed used the 2026 rules, so it
    may only be submitted as a payment made in 2026.
    """
    drafts = [row["name"] for row in slips if row.get("docstatus") == 0]
    if not drafts:
        return
    payment_date = _require_payment_date(ctx)
    for name in drafts:
        recorded = frappe.db.get_value("Salary Slip", name, tax_context.PAYMENT_DATE)
        if recorded and getdate(recorded) != payment_date:
            frappe.throw(
                _("Salary Slip {0} was calculated for payment on {1}. Use Create / Refresh Draft Salary Slips.").format(
                    name, recorded
                )
            )
        if not recorded:
            if payment_date.year != tax_context.COMPANY_FIELD_TAX_YEAR:
                frappe.throw(
                    _("Salary Slip {0} was calculated with 2026 rules and cannot be paid in {1}. "
                      "Delete the draft and create it again.").format(name, payment_date.year)
                )
            frappe.db.set_value("Salary Slip", name, tax_context.PAYMENT_DATE, payment_date, update_modified=False)


@frappe.whitelist()
@_locked_payroll_operation
def submit_draft_salary_slips(payroll_entry_name: str):
    pe, ctx = _get_payroll_entry_context(payroll_entry_name)
    employees = _get_employees_for_payroll_entry(pe, ctx)

    slips = _get_salary_slips_for_payroll_entry(employees, ctx)
    if not slips:
        frappe.throw(_("No Salary Slips were found for this Payroll Entry period."))

    employees_with_slips = [row["employee"] for row in slips]
    duplicated = sorted({name for name in employees_with_slips if employees_with_slips.count(name) > 1})
    if duplicated:
        frappe.throw(
            _("More than one active Salary Slip exists for this period for: {0}.").format(", ".join(duplicated))
        )
    missing = [name for name in employees if name not in employees_with_slips]
    if missing:
        frappe.throw(
            _("No Salary Slip exists for: {0}. Use Create / Refresh Draft Salary Slips or remove the employee.").format(
                ", ".join(missing)
            )
        )

    submitted = []
    already_submitted = []
    _assign_payment_dates(slips, ctx)

    # Verify what an earlier run left behind before changing anything.
    for row in slips:
        slip = frappe.get_doc("Salary Slip", row["name"])
        if slip.company != ctx["company"]:
            frappe.throw(_("Salary Slip {0} belongs to {1}, not {2}.").format(slip.name, slip.company, ctx["company"]))
        if slip.docstatus == 1:
            assert_salary_slip_consistent(slip)
            already_submitted.append(slip.name)

    for row in slips:
        if row.get("docstatus") == 1:
            continue
        slip = submit_custom_salary_slip(row["name"])
        # Each completed slip is a durable stage that a later retry keeps.
        frappe.db.commit()
        submitted.append(slip.name)

    # Do not rerun payroll here. Once slips are submitted, the payroll rebuild path
    # will correctly block on existing submitted slips.
    pe.db_set(
        {"rootedops_last_processed_on": now_datetime()},
        update_modified=True,
    )

    return {
        "payroll_entry": pe.name,
        "employees": employees,
        "submitted_salary_slip_names": submitted,
        "already_submitted_salary_slip_names": already_submitted,
        "salary_slip_names": [row["name"] for row in slips],
        "employee_count": len(employees),
    }


@frappe.whitelist()
@_locked_payroll_operation
def create_or_refresh_draft_salary_slips(payroll_entry_name: str):
    pe, ctx = _get_payroll_entry_context(payroll_entry_name)
    employees, result = _run_payroll_for_entry(pe, ctx, finalize_slips=True)

    _write_payroll_entry_summary(pe, result)

    return {
        "payroll_entry": pe.name,
        "employees": employees,
        "employee_count": result.get("employee_count", 0),
        "salary_slip_names": result.get("salary_slip_names", []),
        "payroll_results": result.get("payroll_results", []),
        "consolidated_liability_summary": result.get("consolidated_liability_summary"),
        "finalized": True,
    }


def _journal_lines(rows):
    return sorted(
        (
            row.get("account"),
            round(float(row.get("debit_in_account_currency") or 0), 2),
            round(float(row.get("credit_in_account_currency") or 0), 2),
        )
        for row in rows
    )


def _refresh_draft_consolidated_journal_entry(journal_entry_name, preview):
    """Refresh a linked consolidated payroll JE only while it remains Draft.

    A submitted voucher that already records exactly this payroll is kept, so a
    repeated finalization succeeds without changing accounting.
    """
    je = frappe.get_doc("Journal Entry", journal_entry_name)
    docstatus = int(je.docstatus or 0)
    already_recorded = bool(
        docstatus == 1
        and preview.get("accounts")
        and je.company == preview.get("company")
        and _journal_lines(getattr(je, "accounts", None) or []) == _journal_lines(preview["accounts"])
    )

    if docstatus != 0 and not already_recorded:
        frappe.throw(
            _("The linked consolidated Journal Entry {0} is already submitted or cancelled and cannot be refreshed.").format(
                journal_entry_name
            )
        )

    if je.company != preview.get("company"):
        frappe.throw(
            _("The linked consolidated Journal Entry {0} belongs to {1}, not {2}.").format(
                journal_entry_name,
                je.company,
                preview.get("company"),
            )
        )

    if je.voucher_type != preview.get("voucher_type"):
        frappe.throw(
            _("The linked Journal Entry {0} is not a Journal Entry voucher and cannot be refreshed.").format(
                journal_entry_name
            )
        )

    if not already_recorded:
        je.posting_date = preview["posting_date"]
        je.user_remark = preview["user_remark"]
        je.set("accounts", preview["accounts"])
        je.save(ignore_permissions=True)

    return {
        "journal_entry_name": je.name,
        "posting_date": je.posting_date,
        "company": je.company,
        "total_debit": preview.get("total_debit"),
        "total_credit": preview.get("total_credit"),
        "is_balanced": preview.get("is_balanced"),
        "refreshed": not already_recorded,
    }


@frappe.whitelist()
@_locked_payroll_operation
def create_consolidated_draft_journal_entry(payroll_entry_name: str):
    pe, ctx = _get_payroll_entry_context(payroll_entry_name)
    employees = _get_employees_for_payroll_entry(pe, ctx)

    existing_journal_entry = pe.get(PAYROLL_ENTRY_FIELD_CONSOLIDATED_JE)
    if existing_journal_entry and not frappe.db.exists("Journal Entry", existing_journal_entry):
        pe.db_set(PAYROLL_ENTRY_FIELD_CONSOLIDATED_JE, None, update_modified=False)
        pe.reload()
        existing_journal_entry = None

    # Prefer submitted slips if they already exist for this period.
    result = _build_result_from_existing_salary_slips(pe, ctx, employees, submitted_only=True)
    if result is None:
        result = run_batched_hourly_payroll(
            employees=employees,
            start_date=ctx["start_date"],
            end_date=ctx["end_date"],
            company=ctx["company"],
            payment_date=_require_payment_date(ctx),
        )

    payroll_results = result.get("payroll_results", [])
    if not payroll_results:
        frappe.throw(_("No payroll results were generated for this Payroll Entry."))

    je_preview = result.get("consolidated_journal_entry_preview") or {}

    # A payroll period with no payable wages or taxes is valid. Preserve the
    # submitted Salary Slips and Payroll Entry summary, but do not create an
    # empty Journal Entry.
    total_debit = float(je_preview.get("total_debit") or 0)
    total_credit = float(je_preview.get("total_credit") or 0)
    if (
        not je_preview.get("accounts")
        and total_debit == 0
        and total_credit == 0
        and not je_preview.get("missing_accounts")
    ):
        _write_payroll_entry_summary(pe, result)
        return {
            "payroll_entry": pe.name,
            "employees": employees,
            "journal_entry": None,
            "journal_entry_skipped": True,
            "skip_reason": _("No wages, deductions, or employer taxes were due for this payroll period."),
            "salary_slip_names": result.get("salary_slip_names", []),
        }

    if not je_preview or not je_preview.get("is_ready_to_create"):
        frappe.throw(_("Consolidated Journal Entry preview is not ready to create."))

    if existing_journal_entry:
        je = _refresh_draft_consolidated_journal_entry(
            existing_journal_entry,
            je_preview,
        )
    else:
        je = create_consolidated_payroll_journal_entry_draft(
            payroll_results=payroll_results,
            posting_date=ctx["end_date"],
            company=ctx["company"],
        )

    journal_entry_name = _extract_journal_entry_name(je)

    _write_payroll_entry_summary(pe, result, journal_entry_name=journal_entry_name)

    return {
        "payroll_entry": pe.name,
        "employees": employees,
        "journal_entry": journal_entry_name,
        "salary_slip_names": result.get("salary_slip_names", []),
        "journal_entry_refreshed": bool(existing_journal_entry),
    }


def _employee_payment_date(payroll_results, ctx):
    """The recorded Payment Date of these slips; the period end for older slips."""
    # A slip submitted before payment dates existed records none.
    dates = {
        str(frappe.db.get_value("Salary Slip", result["slip_name"], tax_context.PAYMENT_DATE) or "")
        for result in payroll_results
    } - {""}
    if len(dates) > 1:
        frappe.throw(_("The Salary Slips of this Payroll Entry record different Payment Dates."))
    return getdate(dates.pop() if dates else ctx["end_date"])


@frappe.whitelist()
@_locked_payroll_operation
def create_employee_payment_draft_journal_entry(payroll_entry_name: str):
    """Create one draft employee-payment JE for each submitted Salary Slip.

    The method name is retained for Appsmith/client compatibility even though
    Phase 2 now returns a batch of employee-specific Journal Entries.
    """
    _require_payroll_entry_columns(
        PAYROLL_ENTRY_FIELD_CONSOLIDATED_JE,
        PAYROLL_ENTRY_FIELD_EMPLOYEE_PAYMENT_JE,
    )

    pe, ctx = _get_payroll_entry_context(payroll_entry_name)

    # A pre-Phase-2 consolidated payment JE blocks employee-specific settlement
    # while active. A cancelled legacy JE is retained as history but no longer
    # clears Payroll Payable, so replacement employee-specific settlement is safe.
    _assert_no_active_legacy_employee_payment_link(pe)

    if not pe.get(PAYROLL_ENTRY_FIELD_CONSOLIDATED_JE):
        frappe.throw(_("Create the consolidated payroll accrual Journal Entry first."))

    employees = _get_employees_for_payroll_entry(pe, ctx)
    result = _build_result_from_existing_salary_slips(pe, ctx, employees, submitted_only=True)
    if result is None:
        frappe.throw(_("No submitted Salary Slips were found for this Payroll Entry period."))

    payroll_results = result.get("payroll_results", [])
    if not payroll_results:
        frappe.throw(_("No payroll results were generated for this Payroll Entry."))

    payment_result = create_employee_payroll_payment_drafts(
        payroll_results,
        payroll_entry=pe.name,
        company=ctx["company"],
        posting_date=_employee_payment_date(payroll_results, ctx),
    )
    payment_statuses = get_employee_payroll_payment_statuses(
        payroll_results,
        payroll_entry=pe.name,
        company=ctx["company"],
    )

    _write_payroll_entry_summary(pe, result)

    return {
        "payroll_entry": pe.name,
        "employees": employees,
        "journal_entries": payment_result.get("journal_entries", []),
        "existing_journal_entries": payment_result.get("existing_payment_journal_entries", []),
        "employee_count": payment_result.get("employee_count", 0),
        "total_net_pay": payment_result.get("total_net_pay", 0),
        "checking_bank_account": payment_result.get("checking_bank_account"),
        "zero_net_pay_salary_slips": payment_result.get("zero_net_pay_salary_slips", []),
        "salary_slip_names": result.get("salary_slip_names", []),
        "payment_statuses": payment_statuses,
        "payment_summary": summarize_employee_payment_statuses(payment_statuses),
    }


@frappe.whitelist()
def get_employee_payment_statuses(payroll_entry_name: str):
    """Return live employee-payment lifecycle state for submitted Salary Slips."""
    _require_payroll_entry_columns(PAYROLL_ENTRY_FIELD_EMPLOYEE_PAYMENT_JE)
    pe, ctx = _get_payroll_entry_context(payroll_entry_name)
    employees = [row.employee for row in (pe.get("employees") or []) if row.employee]
    result = _build_result_from_existing_salary_slips(pe, ctx, employees, submitted_only=True) if employees else None

    payroll_results = (result or {}).get("payroll_results", [])
    statuses = get_employee_payroll_payment_statuses(
        payroll_results,
        payroll_entry=pe.name,
        company=ctx["company"],
    )
    payment_summary = summarize_employee_payment_statuses(statuses)

    legacy_je = pe.get(PAYROLL_ENTRY_FIELD_EMPLOYEE_PAYMENT_JE)
    legacy_docstatus = None
    if legacy_je and frappe.db.exists("Journal Entry", legacy_je):
        legacy_docstatus = frappe.db.get_value("Journal Entry", legacy_je, "docstatus")

    return {
        "payroll_entry": pe.name,
        "employee_count": len(statuses),
        "payment_statuses": statuses,
        "payment_summary": payment_summary,
        "legacy_employee_payment_journal_entry": legacy_je,
        "legacy_employee_payment_docstatus": legacy_docstatus,
    }


@frappe.whitelist()
@_locked_payroll_operation
def create_tax_reserve_transfer_draft_journal_entry(payroll_entry_name: str):
    _require_payroll_entry_columns(
        PAYROLL_ENTRY_FIELD_CONSOLIDATED_JE,
        PAYROLL_ENTRY_FIELD_TAX_RESERVE_TRANSFER_JE,
    )

    pe, ctx = _get_payroll_entry_context(payroll_entry_name)

    existing_journal_entry = pe.get(PAYROLL_ENTRY_FIELD_TAX_RESERVE_TRANSFER_JE)
    if existing_journal_entry and not frappe.db.exists("Journal Entry", existing_journal_entry):
        pe.db_set(PAYROLL_ENTRY_FIELD_TAX_RESERVE_TRANSFER_JE, None, update_modified=False)
        pe.reload()
        existing_journal_entry = None

    if not pe.get(PAYROLL_ENTRY_FIELD_CONSOLIDATED_JE):
        frappe.throw(_("Create the consolidated payroll accrual Journal Entry first."))

    employees = _get_employees_for_payroll_entry(pe, ctx)
    result = _build_result_from_existing_salary_slips(pe, ctx, employees, submitted_only=True)
    if result is None:
        frappe.throw(_("No submitted Salary Slips were found for this Payroll Entry period."))

    payroll_results = result.get("payroll_results", [])
    if not payroll_results:
        frappe.throw(_("No payroll results were generated for this Payroll Entry."))

    cash_flow = build_consolidated_payroll_cash_flow_preview(
        payroll_results=payroll_results,
        company=ctx["company"],
        posting_date=ctx["end_date"],
    )
    je_preview = cash_flow.get("tax_reserve_transfer_preview") or {}
    je_preview["recommended_bank_accounts"] = cash_flow.get("recommended_bank_accounts")
    je_preview["liability_summary"] = cash_flow.get("liability_summary")
    je_preview["salary_slip_names"] = cash_flow.get("salary_slip_names")
    je_preview["employee_count"] = cash_flow.get("employee_count")

    if not je_preview.get("is_balanced"):
        frappe.throw(_("Tax reserve transfer Journal Entry preview is not balanced."))

    if existing_journal_entry:
        je_result = _refresh_draft_consolidated_journal_entry(
            existing_journal_entry,
            je_preview,
        )
    else:
        je_result = create_consolidated_tax_reserve_transfer_journal_entry_draft(
            payroll_results=payroll_results,
            posting_date=ctx["end_date"],
            company=ctx["company"],
        )

    journal_entry_name = _extract_journal_entry_name(je_result)

    _write_payroll_entry_summary(pe, result)
    _write_payroll_entry_links(
        pe,
        **{PAYROLL_ENTRY_FIELD_TAX_RESERVE_TRANSFER_JE: journal_entry_name},
    )

    return {
        "payroll_entry": pe.name,
        "employees": employees,
        "journal_entry": journal_entry_name,
        "salary_slip_names": result.get("salary_slip_names", []),
        "recommended_bank_accounts": je_preview.get("recommended_bank_accounts"),
        "liability_summary": je_preview.get("liability_summary"),
        "journal_entry_refreshed": bool(existing_journal_entry),
    }


@frappe.whitelist()
def get_payroll_lifecycle(payroll_entry_name: str):
    """Report how far the RootedOps payroll stages have durably progressed."""
    from rootedops_payroll.services.notifications import notification_statuses

    frappe.has_permission("Payroll Entry", "read", payroll_entry_name, throw=True)
    pe = frappe.get_doc("Payroll Entry", payroll_entry_name)
    employees = list(dict.fromkeys(row.employee for row in (pe.get("employees") or []) if row.employee))
    slips = []
    if employees and pe.start_date and pe.end_date:
        slips = _get_salary_slips_for_payroll_entry(
            employees, {"start_date": pe.start_date, "end_date": pe.end_date}
        )

    def journal(fieldname):
        name = pe.get(fieldname)
        docstatus = frappe.db.get_value("Journal Entry", name, "docstatus") if name else None
        if docstatus is None:
            return {"journal_entry": None, "state": "Not prepared"}
        return {"journal_entry": name, "state": {0: "Draft prepared", 1: "Submitted", 2: "Cancelled"}[docstatus]}

    return {
        "employee_count": len(employees),
        "draft_salary_slips": sum(1 for row in slips if row.get("docstatus") == 0),
        "submitted_salary_slips": sum(1 for row in slips if row.get("docstatus") == 1),
        "accrual": journal(PAYROLL_ENTRY_FIELD_CONSOLIDATED_JE),
        "tax_reserve": journal(PAYROLL_ENTRY_FIELD_TAX_RESERVE_TRANSFER_JE),
        "notifications": notification_statuses([row["name"] for row in slips if row.get("docstatus") == 1]),
    }
