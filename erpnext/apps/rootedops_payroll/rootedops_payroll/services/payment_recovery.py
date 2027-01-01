"""Record when historical salary slips were paid, from submitted payment vouchers.

Only the empty Payment Date on a Salary Slip is filled in, with a comment naming
the evidence. No voucher is created, submitted, cancelled or amended, and no
payment is made.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, cint, flt, getdate, today

from rootedops_payroll.services import tax_context
from rootedops_payroll.services.tax_context import PAYMENT_DATE

# How long after a period ends an unlinked voucher is still worth showing.
CANDIDATE_WINDOW_DAYS = 45


def _cents(value):
    return round(flt(value) * 100)


def _payable_accounts(slip):
    """The payable accounts a payment for this slip would have been built against."""
    from rootedops_payroll.services.payroll_engine import get_payroll_account_map

    accounts = {get_payroll_account_map(
        slip.company, payroll_payable_account=slip.get("payroll_payable_account")).get("payroll_payable_account")}
    if slip.get("payroll_entry"):
        accounts.add(frappe.db.get_value("Payroll Entry", slip.payroll_entry, "payroll_payable_account"))
    return accounts - {None, ""}


def _problems(entry, slip):
    """Why a voucher cannot be evidence that this slip's net pay was paid."""
    found = []
    net = _cents(slip.net_pay)
    if entry.company != slip.company:
        found.append("the voucher belongs to another company")
    if entry.get("rootedops_payroll_payment_employee") != slip.employee:
        found.append("the voucher does not name this slip's employee")
    if any(row.party_type == "Employee" and row.party != slip.employee for row in entry.accounts):
        found.append("a voucher line names another employee")
    debit = sum(_cents(row.debit_in_account_currency) for row in entry.accounts)
    credit = sum(_cents(row.credit_in_account_currency) for row in entry.accounts)
    if net <= 0:
        found.append("the slip has no net pay to settle")
    elif debit != net or credit != net:
        found.append("the voucher is not a balanced entry for the net pay")
    payable = sum(_cents(row.debit_in_account_currency) for row in entry.accounts
                  if row.account in _payable_accounts(slip))
    if payable != net:
        found.append("the voucher does not clear payroll payable by the net pay")
    if frappe.db.exists("Journal Entry", {"reversal_of": entry.name, "docstatus": 1}):
        found.append("the voucher has been reversed")
    if getdate(entry.posting_date) > getdate(today()):
        found.append("the voucher is dated in the future")
    return found


def _quarter(value):
    value = getdate(value)
    return f"{value.year}-Q{(value.month - 1) // 3 + 1}"


def _doubts(entry, slip):
    """Why the posting date may not be the day the money was paid."""
    posted = getdate(entry.posting_date)
    found = []
    if posted < getdate(slip.start_date):
        found.append("the voucher is dated before the work period")
    if posted.year != getdate(slip.end_date).year:
        found.append("the voucher is dated in a different calendar year from the work period")
    if entry.cheque_date and getdate(entry.cheque_date) != posted:
        found.append(f"the voucher's reference date is {entry.cheque_date}")
    if entry.clearance_date and getdate(entry.clearance_date).year != posted.year:
        found.append(f"the bank cleared it on {entry.clearance_date}, in another year")
    # Reports used the posting date of a slip without a payment date.
    if _quarter(posted) != _quarter(slip.posting_date):
        found.append(f"it would move the slip from the {_quarter(slip.posting_date)} to the "
                     f"{_quarter(posted)} reports")
    return found


def _unlinked_candidates(slip):
    """Submitted vouchers without a slip link that could be this payment. Never applied."""
    rows = frappe.get_all(
        "Journal Entry",
        filters={
            "company": slip.company, "docstatus": 1,
            "rootedops_payroll_payment_salary_slip": ["is", "not set"],
            "posting_date": ["between", [slip.start_date, add_days(slip.end_date, CANDIDATE_WINDOW_DAYS)]],
            "total_debit": flt(slip.net_pay, 2),
        },
        pluck="name", order_by="posting_date asc, name asc",
    )
    words = [word.lower() for word in (slip.name, slip.employee, slip.employee_name) if word]
    found = []
    for name in rows:
        entry = frappe.get_doc("Journal Entry", name)
        named = entry.get("rootedops_payroll_payment_employee")
        if named and named != slip.employee:
            continue
        text = " ".join(
            filter(None, [entry.user_remark, entry.title, *(row.user_remark for row in entry.accounts)])).lower()
        if (named == slip.employee
                or any(row.party == slip.employee for row in entry.accounts)
                or any(word in text for word in words)):
            found.append({"journal_entry": entry.name, "posting_date": str(entry.posting_date)})
    return found


def assess(slip_name):
    """One undated slip: what can be said about when it was paid."""
    slip = frappe.get_doc("Salary Slip", slip_name)
    result = {
        "salary_slip": slip.name, "company": slip.company,
        "period": [str(slip.start_date), str(slip.end_date)],
        "status": None, "payment_date": None, "journal_entry": None, "reasons": [], "candidates": [],
    }
    if tax_context.is_zero_wage_slip(slip):
        result.update(status="zero_wage", reasons=["no wages were due, so no payment date is needed"])
        return result

    linked = frappe.get_all(
        "Journal Entry", filters={"rootedops_payroll_payment_salary_slip": slip.name},
        fields=["name", "docstatus"], order_by="creation asc, name asc")
    active = [row for row in linked if row.docstatus in (0, 1)]
    if len(active) > 1:
        result.update(status="conflict", reasons=["more than one draft or submitted payment voucher is linked: "
                                                   + ", ".join(row.name for row in active)])
        return result
    if active and active[0].docstatus == 1:
        entry = frappe.get_doc("Journal Entry", active[0].name)
        result["journal_entry"] = entry.name
        problems = _problems(entry, slip)
        if problems:
            result.update(status="conflict", reasons=problems)
            return result
        doubts = _doubts(entry, slip)
        result.update(status="needs_confirmation" if doubts else "ready",
                      payment_date=str(entry.posting_date), reasons=doubts,
                      method=entry.get("rootedops_payroll_payment_method"))
        return result

    if active:
        result["reasons"].append("the linked payment voucher is still a draft")
    elif linked:
        result["reasons"].append("every linked payment voucher is cancelled")
    else:
        result["reasons"].append("no payment voucher is linked")
    if flt(slip.net_pay) <= 0:
        result["reasons"].append("wages were earned with no net pay; record the date they were paid")
    elif not active:
        result["candidates"] = _unlinked_candidates(slip)
    result["status"] = "candidate" if result["candidates"] else "unmatched"
    return result


@frappe.whitelist()
def recover_historical_payment_dates(company=None, apply=0):
    """Preview, or with ``apply`` record, payment dates of submitted slips that have none.

    Only ``ready`` results are applied. Record the others individually with
    ``tax_context.record_historical_payment_date`` after checking the evidence.
    Safe to repeat: a slip with a payment date is never looked at again.
    """
    frappe.only_for(("System Manager", "Accounts Manager"))
    filters = {"docstatus": 1, PAYMENT_DATE: ["is", "not set"]}
    if company:
        filters["company"] = company
    names = frappe.get_all("Salary Slip", filters=filters, pluck="name", order_by="end_date asc, name asc")
    results = [assess(name) for name in names]
    applied = []
    if cint(apply):
        for row in results:
            if row["status"] != "ready":
                continue
            # Another session may have recorded it since the assessment.
            if frappe.db.get_value("Salary Slip", row["salary_slip"], PAYMENT_DATE, for_update=True):
                continue
            frappe.db.set_value(
                "Salary Slip", row["salary_slip"], PAYMENT_DATE, row["payment_date"], update_modified=False)
            frappe.get_doc("Salary Slip", row["salary_slip"]).add_comment(
                "Info",
                f"Payment date {row['payment_date']} recorded from submitted Journal Entry "
                f"{row['journal_entry']} (linked to this slip, balanced for its net pay, "
                f"method {row.get('method') or 'not recorded'}), using its posting date.")
            applied.append(row["salary_slip"])
    counts = {}
    for row in results:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {"apply": bool(cint(apply)), "counts": counts, "applied": applied, "slips": results}
