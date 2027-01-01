"""Payment dates, employer tax settings, year-to-date wages and provenance.

Taxes follow the date wages are paid, not the work period or the posting date.
Every calculation records the rules, settings and prior wages it used on the
Salary Slip, and reports read that record instead of recalculating it from
settings that have since changed.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.utils import cint, flt, getdate

from rootedops_payroll.tax import calc, rules as tax_rules

PAYMENT_DATE = "rootedops_payment_date"
PROVENANCE = "rootedops_tax_provenance"
# The only year calculated before per-year employer settings existed; it may
# still be read from the original Company fields.
COMPANY_FIELD_TAX_YEAR = 2026
SETTING = "RootedOps Employer Tax Setting"

CUSTOM_FIELDS = {
    "Payroll Entry": [
        {"fieldname": PAYMENT_DATE, "label": "Payment Date (wages paid)", "fieldtype": "Date",
         "insert_after": "posting_date", "no_copy": 1,
         "description": "The date employees receive the pay. It selects the tax year and rules."},
    ],
    "Salary Slip": [
        {"fieldname": PAYMENT_DATE, "label": "Payment Date (wages paid)", "fieldtype": "Date",
         "insert_after": "posting_date", "read_only": 1, "no_copy": 1},
        {"fieldname": PROVENANCE, "label": "Tax Calculation Record", "fieldtype": "Long Text",
         "insert_after": PAYMENT_DATE, "read_only": 1, "no_copy": 1, "print_hide": 1},
    ],
}


def money(value):
    """Cents, rounded the way the accounting system rounds."""
    return flt(value, 2)


def ensure_custom_fields():
    create_custom_fields(CUSTOM_FIELDS, update=True)


def rules_for(payment_date):
    try:
        return tax_rules.rules_for(payment_date)
    except tax_rules.RulesError as exc:
        frappe.throw(str(exc))


# ------------------------------------------------------------ employer settings

def _find_setting(company, payment_date):
    if not frappe.db.exists("DocType", SETTING):
        return None
    names = frappe.get_all(
        SETTING,
        filters={"company": company, "effective_from": ["<=", payment_date], "effective_to": [">=", payment_date]},
        pluck="name",
    )
    if len(names) > 1:
        frappe.throw(_("Overlapping payroll tax settings for {0} on {1}: {2}").format(company, payment_date, ", ".join(names)))
    return frappe.get_doc(SETTING, names[0]) if names else None


def employer_settings(company, payment_date):
    """UI and FAMLI settings in force for wages ``company`` pays on ``payment_date``."""
    from rootedops_payroll.services import payroll_engine as engine

    from rootedops_payroll.services.employer_registration import ui_registration

    payment_date = getdate(payment_date)
    rules = rules_for(payment_date)
    setting = _find_setting(company, payment_date)

    if not setting:
        if payment_date.year != COMPANY_FIELD_TAX_YEAR:
            frappe.throw(
                _("{0} has no payroll tax settings for wages paid on {1}. Add a {2} record first.").format(
                    company, payment_date, SETTING
                )
            )
        return {
            "source": "company_fields",
            "ui": engine.company_field_ui_profile(company, payment_date),
            "famli": engine.get_company_colorado_famli_settings(company),
        }

    problems = setting.problems(rules)
    if problems:
        frappe.throw(_("Payroll tax setting {0} is not usable: {1}").format(setting.name, "; ".join(problems)))

    participating = setting.famli_participation == "Participating"
    liable = setting.ui_status == "Liable"
    return {
        "source": setting.name,
        "ui": {
            "enabled": int(liable),
            "employer_account": ui_registration(company),
            "rate_percent": flt(setting.ui_rate, 4) if liable else 0.0,
            "wage_base": flt(rules["colorado_ui"]["wage_base"], 2),
            "effective_date": str(setting.effective_from),
            "rate_classification": setting.ui_rate_classification,
            "components": {name: flt(setting.get(name), 4) for name in calc.UI_RATE_COMPONENTS} if liable else {},
        },
        "famli": {
            "enabled": int(participating),
            "employee_rate": flt(setting.famli_employee_rate, 6) if participating else 0.0,
            "employer_rate": flt(setting.famli_employer_rate, 6) if participating else 0.0,
            "wage_base": flt(rules["colorado_famli"]["wage_base"], 2),
            "employer_pays_employee_share": cint(setting.famli_employer_pays_employee_share),
            "effective_date": str(setting.effective_from),
        },
    }


# ------------------------------------------------------------ year-to-date

def _submitted_slips(employee, exclude_slip_name):
    fields = ["name", "gross_pay", "net_pay", "start_date", "end_date", PAYMENT_DATE]
    rows = frappe.get_all("Salary Slip", filters={"employee": employee, "docstatus": 1}, fields=fields)
    return [row for row in rows if row.name != exclude_slip_name]


def is_zero_wage_slip(slip):
    """No wages at all: nothing earned, deducted or paid, and no payment voucher.

    A slip with gross pay and zero net pay is not one of these.
    """
    if isinstance(slip, str):
        slip = frappe.get_doc("Salary Slip", slip)
    totals = ("gross_pay", "base_gross_pay", "net_pay", "base_net_pay", "rounded_total", "total_deduction",
              "total_loan_repayment")
    if any(flt(slip.get(field)) for field in totals):
        return False
    rows = list(slip.get("earnings") or []) + list(slip.get("deductions") or [])
    if any(flt(row.amount) for row in rows if not cint(row.get("statistical_component"))):
        return False
    return not frappe.db.exists(
        "Journal Entry", {"rootedops_payroll_payment_salary_slip": slip.name, "docstatus": ["in", [0, 1]]})


def slips_paid_earlier_in_year(employee, payment_date, exclude_slip_name=None):
    """Submitted slips paid in the same calendar year, on or before ``payment_date``.

    Returns ``(rows, assumed)``. A slip from before payment dates were recorded
    is counted in the year its period ended and listed in ``assumed``, except a
    December period near this payment year, where the period does not show which
    year the money was paid: that one must be recorded first. A slip with no
    wages needs no date.
    """
    payment_date = getdate(payment_date)
    rows, assumed, ambiguous = [], [], []
    for row in _submitted_slips(employee, exclude_slip_name):
        paid = row.get(PAYMENT_DATE)
        if not paid:
            if not flt(row.gross_pay) and is_zero_wage_slip(row.name):
                continue  # Nothing was paid, so no date is needed and no wages count.
            end = getdate(row.end_date)
            if end.month == 12 and end.year in (payment_date.year - 1, payment_date.year):
                ambiguous.append(row.name)
                continue
            paid = end
            if paid.year == payment_date.year and paid <= payment_date:
                assumed.append(row.name)
        paid = getdate(paid)
        if paid.year == payment_date.year and paid <= payment_date:
            row["paid_on"] = paid
            rows.append(row)
    if ambiguous:
        frappe.throw(
            _("Record the date these salary slips were actually paid before calculating further payroll: {0}").format(
                ", ".join(sorted(ambiguous))
            )
        )
    return rows, sorted(assumed)


def ytd_gross_paid(employee, payment_date, exclude_slip_name=None):
    rows, _assumed = slips_paid_earlier_in_year(employee, payment_date, exclude_slip_name)
    return money(sum(flt(row.gross_pay) for row in rows))


def legacy_slips_before_period(employee, start_date, end_date=None, exclude_slip_name=None):
    """The selection used by slips calculated before payment dates existed (2026 and earlier)."""
    start_date = getdate(start_date)
    year_start = getdate(end_date or start_date).replace(month=1, day=1)
    return [
        row for row in _submitted_slips(employee, exclude_slip_name)
        if year_start <= getdate(row.end_date) < start_date
    ]


# ------------------------------------------------------------ employer amounts

def employer_amounts(company, gross, ytd_before, payment_date):
    """Employer contributions and the employee FAMLI share for one payment."""
    from rootedops_payroll.services import payroll_engine as engine

    rules = rules_for(payment_date)
    settings = employer_settings(company, payment_date)
    ui = settings["ui"]
    return {
        "social_security": calc.social_security(rules, gross, ytd_before, money),
        "medicare": calc.medicare_employer(rules, gross, money),
        "futa_informational": calc.futa(rules, gross, ytd_before, money),
        "colorado_ui": engine.colorado_ui_amount(
            gross, ytd_before, ui["rate_percent"] if ui["enabled"] else 0.0, ui["wage_base"]
        ),
        "colorado_famli": engine.colorado_famli_premium(settings["famli"], gross, ytd_before, payment_date),
        "ui_profile": ui,
        "settings_source": settings["source"],
    }


def provenance_of(slip):
    value = slip.get(PROVENANCE)
    return json.loads(value) if value else None


def slip_employer_amounts(slip, legacy_date=None, legacy_ui_date=None):
    """Recorded amounts of a slip; slips without a record are recalculated as before."""
    record = provenance_of(slip)
    if record:
        return record["employer"]
    legacy_date = getdate(legacy_date or slip.get("end_date"))
    ytd = money(sum(flt(row.gross_pay) for row in legacy_slips_before_period(
        slip.get("employee"), slip.get("start_date"), None, slip.get("name"))))
    amounts = employer_amounts(slip.get("company"), flt(slip.get("gross_pay")), ytd, legacy_date)
    if legacy_ui_date:
        ui = employer_settings(slip.get("company"), legacy_ui_date)["ui"]
        from rootedops_payroll.services import payroll_engine as engine

        amounts["colorado_ui"] = engine.colorado_ui_amount(
            flt(slip.get("gross_pay")), ytd, ui["rate_percent"] if ui["enabled"] else 0.0, ui["wage_base"]
        )
        amounts["ui_profile"] = ui
    return amounts


# ------------------------------------------------------------ guards

def require_current_calculation(slip):
    """Refuse to submit a calculation whose rules or prior wages have changed since."""
    record = provenance_of(slip)
    if not record:
        return
    if str(slip.get(PAYMENT_DATE)) != record["payment_date"]:
        frappe.throw(_("Salary Slip {0}: the payment date changed. Refresh the draft slips.").format(slip.name))
    rules = rules_for(record["payment_date"])
    if rules["sha256"] != record["rules_sha256"]:
        frappe.throw(_("Salary Slip {0}: the tax rules changed since it was calculated. Refresh the draft slips.").format(slip.name))
    ytd = ytd_gross_paid(slip.employee, record["payment_date"], slip.name)
    if abs(ytd - flt(record["ytd_gross_before"])) >= 0.005:
        frappe.throw(
            _("Salary Slip {0}: wages paid earlier this year changed since it was calculated. Refresh the draft slips.").format(slip.name)
        )


def block_payment_in_another_tax_year(doc, method=None):
    """Journal Entry before_submit: an employee payment dated outside its slip's tax year."""
    slip_name = doc.get("rootedops_payroll_payment_salary_slip")
    if not slip_name:
        return
    paid = frappe.db.get_value("Salary Slip", slip_name, PAYMENT_DATE)
    if paid and getdate(doc.posting_date).year != getdate(paid).year:
        frappe.throw(
            _("Salary Slip {0} was taxed for wages paid on {1}, but this payment is dated {2}. "
              "Cancel and amend the slip with the actual payment date before paying it.").format(
                slip_name, paid, doc.posting_date
            )
        )


# ------------------------------------------------------------ operator tools

@frappe.whitelist()
def payroll_tax_readiness(company, payment_date):
    """Read-only: what would stop or qualify a payroll paid on ``payment_date``."""
    frappe.only_for(("System Manager", "HR Manager", "Accounts Manager"))
    payment_date = getdate(payment_date)
    blockers, warnings, rules, settings = [], [], None, None
    try:
        rules = tax_rules.rules_for(payment_date)
    except tax_rules.RulesError as exc:
        blockers.append(str(exc))
    if not frappe.db.exists("Fiscal Year", {"year_start_date": ["<=", payment_date], "year_end_date": [">=", payment_date]}):
        blockers.append(f"No Fiscal Year covers {payment_date}.")
    if rules:
        try:
            settings = employer_settings(company, payment_date)
        except Exception as exc:
            frappe.clear_last_message()
            blockers.append(str(exc))

    employees = frappe.get_all(
        "Employee", filters={"company": company, "status": "Active"},
        fields=["name", "rootedops_federal_filing_status", "rootedops_federal_exempt", "rootedops_colorado_exempt"],
    )
    for person in employees:
        if not person.rootedops_federal_filing_status:
            warnings.append(f"{person.name}: no W-4 filing status recorded; it is treated as Single.")
        if person.rootedops_federal_exempt or person.rootedops_colorado_exempt:
            warnings.append(f"{person.name}: claims exemption. A W-4 exemption lapses on February 16 unless renewed.")
        try:
            slips_paid_earlier_in_year(person.name, payment_date)
        except Exception as exc:
            frappe.clear_last_message()
            blockers.append(f"{person.name}: {exc}")

    if settings and settings["ui"]["enabled"] and not rules["colorado_ui"].get("wage_base_verified", True):
        setting = _find_setting(company, payment_date)
        if not (setting and setting.ui_wage_base_confirmed):
            warnings.append(
                f"The {rules['tax_year']} UI wage base of {rules['colorado_ui']['wage_base']} has not been "
                "confirmed against a CDLE publication."
            )

    from rootedops_payroll.services.employer_registration import compare_copies

    for row in compare_copies(company):
        if row["status"] == "differs":
            warnings.append(
                f"The UI account retained on {row['setting']} differs from the Company. The Company value is used; "
                "check it and then run confirm_ui_registration.")

    return {
        "company": company,
        "payment_date": str(payment_date),
        "ready": not blockers,
        "rules": tax_rules.rule_id(rules) if rules else None,
        "settings_source": settings["source"] if settings else None,
        "employees_checked": len(employees),
        "blockers": blockers,
        "warnings": warnings,
    }


@frappe.whitelist()
def record_historical_payment_date(salary_slip, payment_date, evidence, apply=0):
    """Record when an already submitted slip was paid. Preview unless ``apply`` is set.

    Only the empty payment date is filled in; no amount or voucher changes.
    """
    frappe.only_for(("System Manager", "Accounts Manager"))
    slip = frappe.get_doc("Salary Slip", salary_slip)
    payment_date = getdate(payment_date)
    if slip.docstatus != 1:
        frappe.throw(_("Only a submitted Salary Slip has a historical payment date."))
    if slip.get(PAYMENT_DATE):
        frappe.throw(_("Salary Slip {0} already records payment on {1}.").format(slip.name, slip.get(PAYMENT_DATE)))
    if not (evidence or "").strip():
        frappe.throw(_("Name the evidence for the date, such as the bank or payment record."))
    if payment_date < getdate(slip.start_date) or payment_date > getdate():
        frappe.throw(_("The payment date must be between the period start and today."))
    result = {"salary_slip": slip.name, "period": [str(slip.start_date), str(slip.end_date)],
              "payment_date": str(payment_date), "applied": bool(cint(apply))}
    if cint(apply):
        frappe.db.set_value("Salary Slip", slip.name, PAYMENT_DATE, payment_date, update_modified=False)
        slip.add_comment("Info", f"Payment date {payment_date} recorded. Evidence: {frappe.utils.escape_html(evidence)}")
    return result


@frappe.whitelist()
def configure_employer_tax_setting(values, apply=0):
    """Create or correct one employer setting. Preview unless ``apply`` is set.

    Repeating an applied change reports nothing to do. The UI account is not a
    setting; it is kept on the Company.
    """
    frappe.only_for(("System Manager", "Accounts Manager"))
    values = frappe.parse_json(values)
    fields = frappe.get_meta(SETTING)
    retired = sorted({"ui_employer_account", "ui_account_reviewed"} & set(values))
    if retired:
        frappe.throw(_("The UI employer account is kept on the Company; remove {0}.").format(", ".join(retired)))
    unknown = [name for name in values if not fields.get_field(name)]
    if unknown:
        frappe.throw(_("Unknown setting fields: {0}").format(", ".join(sorted(unknown))))
    key = {"company": values.get("company"), "effective_from": values.get("effective_from")}
    if not all(key.values()):
        frappe.throw(_("company and effective_from are required."))
    name = frappe.db.get_value(SETTING, key)
    doc = frappe.get_doc(SETTING, name) if name else frappe.new_doc(SETTING)

    def normal(field, value):
        kind = fields.get_field(field).fieldtype
        if kind in ("Percent", "Float"):
            return flt(value, 4)
        if kind == "Check":
            return cint(value)
        if kind == "Date":
            return str(getdate(value)) if value else ""
        return "" if value is None else str(value)

    changes = {}
    for field, value in values.items():
        before, after = normal(field, doc.get(field)), normal(field, value)
        if before != after:
            changes[field] = [before, after]
    doc.update(values)
    doc.validate()
    action = "unchanged" if name and not changes else ("update" if name else "create")
    if cint(apply) and action != "unchanged":
        doc.save() if name else doc.insert()
    return {"setting": name or f"{key['company']}-{key['effective_from']}", "action": action,
            "changes": changes, "applied": bool(cint(apply)) and action != "unchanged"}


@frappe.whitelist()
def ui_premium_reconciliation(company, year, quarter):
    """Read-only UI premium check for one quarter, by rate and component."""
    frappe.only_for(("System Manager", "HR Manager", "Accounts Manager"))
    first_month = 3 * (cint(str(quarter).lstrip("Q")) - 1) + 1
    if first_month not in (1, 4, 7, 10):
        frappe.throw(_("Quarter must be 1 to 4."))
    first = getdate(f"{cint(year)}-{first_month:02d}-01")
    last = frappe.utils.get_last_day(frappe.utils.add_months(first, 2))
    groups, unrecorded = {}, []
    for slip in slips_paid_between(company, first, last):
        record = provenance_of(slip)
        if not record:
            unrecorded.append(slip.name)
            continue
        employer = record["employer"]
        profile, ui = employer["ui_profile"], employer["colorado_ui"]
        components = profile.get("components") or {}
        rate = profile["rate_percent"] if profile["enabled"] else 0.0
        group = groups.setdefault((rate, tuple(sorted(components.items()))), [0.0, 0.0])
        group[0] += flt(ui["taxable_wages"])
        group[1] += flt(ui["amount"])
    return {
        "company": company, "year": cint(year), "quarter": str(quarter),
        "rates": [calc.ui_premium_reconciliation(rate, dict(components), taxable, paid, money)
                  for (rate, components), (taxable, paid) in sorted(groups.items())],
        "slips_without_record": unrecorded,
    }


@frappe.whitelist()
def next_year_setting(company, year):
    """Read-only: the starting values for ``year``, carried from the year before.

    Elections are carried for review and statewide rates come from that year's
    rules. The UI assessment and the verification are left blank: they come from
    the new rate notice.
    """
    frappe.only_for(("System Manager", "Accounts Manager"))
    year = cint(year)
    start, end = getdate(f"{year}-01-01"), getdate(f"{year}-12-31")
    existing = _find_setting(company, start)
    if existing:
        return {"existing": existing.name}
    rules = rules_for(start)
    values = {"company": company, "effective_from": str(start), "effective_to": str(end)}
    previous = frappe.get_all(
        SETTING, filters={"company": company, "effective_to": ["between", [f"{year - 1}-01-01", f"{year - 1}-12-31"]]},
        pluck="name", order_by="effective_to desc", limit=1)
    if previous:
        old = frappe.get_doc(SETTING, previous[0])
        for field in ("famli_participation", "famli_employer_size", "famli_employer_pays_employee_share", "ui_status"):
            values[field] = old.get(field)
        if old.famli_participation == "Participating":
            famli = rules["colorado_famli"]
            small = old.famli_employer_size == "Fewer than 10 employees"
            values["famli_employee_rate"] = flt(famli["employee_rate_percent"], 4)
            values["famli_employer_rate"] = (
                0.0 if small and not flt(old.famli_employer_rate) else flt(famli["employer_rate_percent"], 4))
    return {"values": values, "carried_from": previous[0] if previous else None}


# ------------------------------------------------------------ reporting

def slips_paid_between(company, first, last, docstatuses=(1,), fields=()):
    """A company's slips by the date wages were paid.

    A slip from before payment dates were recorded keeps its posting date, which
    is how those quarters were reported.
    """
    first, last = getdate(first), getdate(last)
    wanted = list(dict.fromkeys(
        ["name", "employee", "posting_date", "start_date", "end_date", "gross_pay", PAYMENT_DATE, PROVENANCE, *fields]))
    base = {"company": company, "docstatus": ["in", list(docstatuses)]}
    rows = frappe.get_all("Salary Slip", filters={**base, PAYMENT_DATE: ["between", [first, last]]}, fields=wanted)
    rows += frappe.get_all(
        "Salary Slip",
        filters={**base, PAYMENT_DATE: ["is", "not set"], "posting_date": ["between", [first, last]]},
        fields=wanted,
    )
    for row in rows:
        row["paid_on"] = getdate(row.get(PAYMENT_DATE) or row.posting_date)
    return sorted(rows, key=lambda row: (row["paid_on"], row.employee, row.name))
