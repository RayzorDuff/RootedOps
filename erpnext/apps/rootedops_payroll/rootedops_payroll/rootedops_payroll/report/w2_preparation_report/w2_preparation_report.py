"""Form W-2 box amounts by employee. Reads submitted salary slips; changes and files nothing."""
from __future__ import annotations

from datetime import date

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from rootedops_payroll.services import payroll_engine, tax_context, w2_boxes
from rootedops_payroll.services.co_famli_wage_export import _ssn
from rootedops_payroll.services.co_ui_wage_export import _get_ssn

LABELS = (
    ("box_1", "1 Wages"),
    ("box_2", "2 Federal Income Tax"),
    ("box_3", "3 Social Security Wages"),
    ("box_4", "4 Social Security Tax"),
    ("box_5", "5 Medicare Wages"),
    ("box_6", "6 Medicare Tax"),
    ("box_16", "16 State Wages (CO)"),
    ("box_17", "17 State Income Tax (CO)"),
    ("famli_withheld", "FAMLI Withheld"),
    ("famli_not_withheld", "Employee FAMLI Not Withheld"),
)


def execute(filters=None):
    filters = frappe._dict(filters or {})
    if not filters.company:
        frappe.throw(_("Company is required."))
    frappe.has_permission("Company", "read", filters.company, throw=True)
    year = cint(filters.year)
    if year < 1900 or year > 9999:
        frappe.throw(_("Enter a valid four-digit year."))
    rows = get_rows(filters.company, year, cint(filters.household_employer))
    total = {"employee_name": _("TOTAL (Form W-3)")}
    for fieldname, _label in LABELS:
        total[fieldname] = flt(sum(flt(row[fieldname]) for row in rows), 2)
    review = sum(1 for row in rows if row["review"])
    summary = [
        {"label": _("Employees"), "value": len(rows), "datatype": "Int", "indicator": "Blue"},
        {"label": _("Employees to Review"), "value": review, "datatype": "Int",
         "indicator": "Red" if review else "Green"},
    ]
    return _columns(), rows + ([total] if rows else []), _message(filters.company), None, summary


def get_rows(company, year, household=False):
    first, last = date(year, 1, 1), date(year, 12, 31)
    rules = tax_context.rules_for(last)
    people = {}

    def person(employee):
        return people.setdefault(employee, {"slips": [], "undated": 0, "unclear": [], "drafts": []})

    for slip in tax_context.slips_paid_between(company, first, last):
        entry = person(slip.employee)
        if not slip.get(tax_context.PAYMENT_DATE) and flt(slip.gross_pay):
            entry["undated"] += 1
        slip.company = company
        entry["slips"].append(slip)
    for slip in _slips_with_unclear_year(company, year):
        person(slip.employee)["unclear"].append(slip.name)
    for slip in tax_context.slips_paid_between(company, first, last, (0,)):
        if flt(slip.gross_pay):
            person(slip.employee)["drafts"].append(slip.name)

    details = _details([slip.name for entry in people.values() for slip in entry["slips"]])
    names = {row.name: row for row in frappe.get_all(
        "Employee", filters={"name": ["in", list(people)]},
        fields=["name", "employee_name", "first_name", "last_name", "current_address", "permanent_address"],
    )} if people else {}
    numbers = {employee: _social_security_number(employee) for employee in people}

    participates = _took_part_in_famli(company, details)

    rows = []
    for employee, entry in sorted(people.items()):
        not_withheld = _famli_not_withheld(rules, entry["slips"], details, participates)
        boxes, problems = w2_boxes.employee_boxes(rules, [
            {
                "gross_pay": slip.gross_pay,
                "earnings": details[slip.name]["earnings"],
                "deductions": details[slip.name]["deductions"],
                "paid_on": slip.paid_on,
                "famli_not_withheld": not_withheld[slip.name],
            }
            for slip in entry["slips"] if flt(slip.gross_pay) or any(details[slip.name].values())
        ], household)
        if not (any(boxes.values()) or entry["unclear"] or entry["drafts"]):
            continue  # Paid nothing this year.
        if entry["unclear"]:
            problems.append(_("Record when these were paid; they may belong to another year: {0}.").format(
                ", ".join(sorted(entry["unclear"]))))
        if entry["drafts"]:
            problems.append(_("Draft salary slips are not included: {0}.").format(", ".join(sorted(entry["drafts"]))))
        problems += _overtime(employee, entry["slips"])
        problems += _identity(employee, names.get(employee) or frappe._dict(), numbers)
        rows.append({
            "employee": employee,
            "employee_name": (names.get(employee) or {}).get("employee_name"),
            **{name: None if value is None else float(value) for name, value in boxes.items()},
            "salary_slips": len(entry["slips"]),
            "undated_slips": entry["undated"],
            "review": " ".join(problems),
        })
    return rows


def _slips_with_unclear_year(company, year):
    """Submitted slips with wages but no payment date that could belong to either of two years."""
    rows = frappe.get_all(
        "Salary Slip",
        filters={"company": company, "docstatus": 1, tax_context.PAYMENT_DATE: ["is", "not set"],
                 "end_date": ["between", [date(year - 1, 12, 1), date(year + 1, 1, 31)]]},
        fields=["name", "employee", "gross_pay", "end_date", "posting_date"],
    )
    return [
        row for row in rows
        if flt(row.gross_pay) and (
            getdate(row.end_date).month == 12
            or (getdate(row.end_date).year != getdate(row.posting_date).year
                and year in (getdate(row.end_date).year, getdate(row.posting_date).year)))
    ]


def _details(slip_names):
    found = {name: {"earnings": [], "deductions": []} for name in slip_names}
    if slip_names:
        for row in frappe.get_all(
            "Salary Detail",
            filters={"parenttype": "Salary Slip", "parent": ["in", slip_names],
                     "parentfield": ["in", ["earnings", "deductions"]], "statistical_component": 0},
            fields=["parent", "parentfield", "salary_component", "amount"],
        ):
            found[row.parent][row.parentfield].append((row.salary_component, row.amount))
    return found


def _took_part_in_famli(company, details):
    return bool(cint(frappe.db.get_value("Company", company, "rootedops_colorado_famli_enabled"))) or any(
        name == "Colorado FAMLI" and flt(amount) for rows in details.values() for name, amount in rows["deductions"])


def _famli_not_withheld(rules, slips, details, participates):
    """The employee's premium that each slip did not withhold.

    A slip with a calculation record says what the employer paid. Older slips
    were made under Company settings that may have changed during the year, so
    for them the slip itself decides: no FAMLI deduction means none was withheld.
    """
    result = {}
    for slip, due in zip(slips, w2_boxes.famli_premiums_due(rules, [slip.gross_pay for slip in slips])):
        record = tax_context.provenance_of(slip)
        withheld = any(name == "Colorado FAMLI" and flt(amount) for name, amount in details[slip.name]["deductions"])
        if record:
            result[slip.name] = record["employer"]["colorado_famli"]["employer_paid_employee_share"]
        else:
            result[slip.name] = due if participates and not withheld else 0
    return result


def _overtime(employee, slips):
    weeks = set()
    for start, end in {(getdate(slip.start_date), getdate(slip.end_date)) for slip in slips}:
        weeks |= {text for text in payroll_engine.overtime_warnings(employee, start, end) if "in the week of" in text}
    if not weeks:
        return []
    return [_("More than 40 hours were recorded in {0} week(s) and no overtime premium was paid. Settle whether any "
              "is owed first.").format(len(weeks))]


def _social_security_number(employee):
    """The number, or None. Used only to check that it is usable and unique; it is never returned."""
    try:
        return _ssn(_get_ssn(employee))
    except frappe.ValidationError:
        frappe.clear_last_message()
        return None


def _identity(employee, record, numbers):
    problems = []
    if not (record.first_name and record.last_name):
        problems.append(_("First or last name is missing."))
    if not (record.current_address or record.permanent_address):
        problems.append(_("No address on the Employee."))
    if not numbers[employee]:
        problems.append(_("No valid Social Security number on the Employee."))
    else:
        same = sorted(other for other, number in numbers.items() if other != employee and number == numbers[employee])
        if same:
            problems.append(_("Same Social Security number as {0}: one person gets one W-2.").format(", ".join(same)))
    return problems


def _message(company):
    text = _("Nothing is filed. Settle every entry under To Review, then compare the totals with the year's filed "
             "payroll tax returns.")
    digits = "".join(c for c in str(frappe.db.get_value("Company", company, "tax_id") or "") if c.isdigit())
    if len(digits) != 9:
        text += " " + _("The Company has no valid employer identification number (Tax ID).")
    return text


def _columns():
    return [
        {"fieldname": "employee", "label": _("Employee"), "fieldtype": "Link", "options": "Employee", "width": 125},
        {"fieldname": "employee_name", "label": _("Employee Name"), "fieldtype": "Data", "width": 160},
        {"fieldname": "review", "label": _("To Review"), "fieldtype": "Small Text", "width": 420},
        *({"fieldname": name, "label": _(label), "fieldtype": "Currency", "width": 150} for name, label in LABELS),
        {"fieldname": "salary_slips", "label": _("Salary Slips"), "fieldtype": "Int", "width": 100},
        {"fieldname": "undated_slips", "label": _("Without Payment Date"), "fieldtype": "Int", "width": 150},
    ]
