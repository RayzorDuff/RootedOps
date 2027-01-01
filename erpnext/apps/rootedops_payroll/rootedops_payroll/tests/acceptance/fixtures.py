"""Synthetic payroll fixtures for disposable acceptance sites. Never use on a real site."""

from contextlib import contextmanager
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import frappe

SITE_SUFFIX = ".localhost"
WEEK = ("2026-11-02", "2026-11-08")
HOURLY_RATE = 20.0
HOURS = 2.75

PAYROLL_ENTRY_FIELDS = (
    ("rootedops_salary_slip_count", "Int", None),
    ("rootedops_last_processed_on", "Datetime", None),
    ("rootedops_consolidated_journal_entry", "Link", "Journal Entry"),
    ("rootedops_employee_payment_journal_entry", "Link", "Journal Entry"),
    ("rootedops_tax_reserve_transfer_journal_entry", "Link", "Journal Entry"),
    ("rootedops_payroll_summary", "Small Text", None),
)


def require_disposable_site():
    if not frappe.local.site.endswith(SITE_SUFFIX) or not frappe.conf.get("payroll_acceptance"):
        raise RuntimeError("Payroll acceptance runs only on a marked disposable site.")


@contextmanager
def site_clock(zone, local_time):
    """Run as if it were ``local_time`` in a site whose time zone is ``zone``. This process only."""
    from freezegun import freeze_time

    require_disposable_site()
    previous = frappe.db.get_single_value("System Settings", "time_zone")

    def use(value):
        frappe.db.set_single_value("System Settings", "time_zone", value)
        frappe.db.commit()
        frappe.clear_cache()

    use(zone)
    try:
        instant = datetime.fromisoformat(local_time).replace(tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)
        with freeze_time(instant.replace(tzinfo=None), tick=True):
            yield
    finally:
        use(previous)


def make(doctype, **values):
    doc = frappe.get_doc(dict(doctype=doctype, **values))
    doc.insert(ignore_permissions=True, ignore_if_duplicate=True)
    return doc


def _named(doctype, name, **values):
    if not frappe.db.exists(doctype, name):
        autoname = frappe.get_meta(doctype).autoname or ""
        fields = dict(values)
        if autoname.startswith("field:"):
            fields[autoname.split(":", 1)[1]] = name
        else:
            fields["name"] = name
        make(doctype, **fields)


FIRST_YEAR = 2025


def last_year():
    """The last year fixtures must cover: the scenarios reach 2027, and new documents are dated today."""
    return max(2027, frappe.utils.getdate(frappe.utils.today()).year + 1)


def ensure_global():
    """Records a setup wizard would normally have created."""
    require_disposable_site()
    for year in range(FIRST_YEAR, last_year() + 1):
        if not frappe.db.exists("Fiscal Year", {"year_start_date": f"{year}-01-01"}):
            make("Fiscal Year", year=str(year), year_start_date=f"{year}-01-01", year_end_date=f"{year}-12-31")
    _named("Warehouse Type", "Transit")
    _named("Gender", "Female")
    if not frappe.db.exists("Currency", "USD"):
        make("Currency", currency_name="USD", enabled=1)
    frappe.db.set_value("Currency", "USD", "enabled", 1)
    # An installation upgraded from a release without these fields had them created by hand.
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    missing = [
        dict(fieldname=name, label=name, fieldtype=kind, options=options, insert_after="employees",
             read_only=1, allow_on_submit=1)
        for name, kind, options in PAYROLL_ENTRY_FIELDS
        if not frappe.db.exists("Custom Field", {"dt": "Payroll Entry", "fieldname": name})
    ]
    if missing:
        create_custom_fields({"Payroll Entry": missing})
    for component, abbr, kind in (
        ("Hourly Wage", "HOUR", "Earning"),
        ("Overnight Shift Pay", "ONFLT", "Earning"),
        ("Social Security", "SS", "Deduction"),
        ("Medicare", "MED", "Deduction"),
        ("Federal Withholding", "FEDWH", "Deduction"),
        ("Colorado Withholding", "COWH", "Deduction"),
        ("Colorado FAMLI", "COFAMLI", "Deduction"),
    ):
        if not frappe.db.exists("Salary Component", component):
            make("Salary Component", salary_component=component, salary_component_abbr=abbr, type=kind)
    frappe.db.commit()


def _account(company, label, root_type, account_type=None):
    parent = frappe.db.get_value(
        "Account", {"company": company, "root_type": root_type, "is_group": 1, "parent_account": ["in", ["", None]]}
    )
    return make("Account", account_name=label, parent_account=parent, company=company,
                account_type=account_type, account_currency="USD").name


def company(tag=None):
    """One isolated company with its accounts and weekly salary structure."""
    ensure_global()
    tag = (tag or frappe.generate_hash(length=5)).upper()
    name = f"Synthetic Payroll {tag}"
    holidays = f"Synthetic Holidays {tag}"
    make("Holiday List", holiday_list_name=holidays, from_date=f"{FIRST_YEAR}-01-01",
         to_date=f"{last_year()}-12-31")
    make("Company", company_name=name, abbr=tag, default_currency="USD", country="United States",
         chart_of_accounts="Standard")
    if frappe.db.exists("DocType", "Holiday List Assignment"):
        make("Holiday List Assignment", applicable_for="Company", assigned_to=name, holiday_list=holidays,
             from_date="2025-01-01").submit()
    wages = _account(name, "Wages", "Expense")
    _account(name, "Payroll Tax Expense", "Expense")
    payable = _account(name, "RO Payroll Payable", "Liability")
    tax_payable = _account(name, "Payroll Tax Payable", "Liability")
    checking = _account(name, "Synthetic Checking", "Asset", "Bank")
    reserve = _account(name, "Synthetic Withholding Savings", "Asset", "Bank")
    cost_center = frappe.db.get_value("Cost Center", {"company": name, "is_group": 0})
    frappe.db.set_value("Company", name, {
        "default_payroll_payable_account": payable,
        "default_holiday_list": holidays,
        "cost_center": cost_center,
        "rootedops_colorado_ui_enabled": 0,
        "rootedops_colorado_famli_enabled": 0,
    })
    structure = make("Salary Structure", __newname=f"Synthetic Weekly {tag}", company=name, currency="USD",
                     payroll_frequency="Weekly", is_active="Yes",
                     earnings=[dict(salary_component="Hourly Wage", abbr="HOUR", amount=0)])
    structure.submit()
    # Absent when these fixtures seed the earlier release before an upgrade.
    if frappe.db.exists("DocType", "RootedOps Employer Tax Setting"):
        employer_setting(name)
    frappe.db.commit()
    return frappe._dict(name=name, tag=tag, payable=payable, tax_payable=tax_payable, wages=wages,
                        checking=checking, reserve=reserve, cost_center=cost_center,
                        structure=structure.name, holidays=holidays)


def employer_setting(company, year=2027, **values):
    """A synthetic employer's settings for one payment year; not participating unless stated."""
    name = frappe.db.get_value(
        "RootedOps Employer Tax Setting", {"company": company, "effective_from": f"{year}-01-01"})
    fields = dict(company=company, effective_from=f"{year}-01-01", effective_to=f"{year}-12-31",
                  famli_participation="Not participating", ui_status="Not liable",
                  verified_by="Synthetic", verified_on="2026-12-31", evidence="Synthetic fixture")
    fields.update(values)
    if name:
        doc = frappe.get_doc("RootedOps Employer Tax Setting", name)
        doc.update(fields)
        doc.save(ignore_permissions=True)
    else:
        doc = make("RootedOps Employer Tax Setting", **fields)
    return doc


def employee(firm, label, pay_model="standard_hourly", rate=HOURLY_RATE):
    person = make(
        "Employee",
        first_name=f"Synthetic {label} {frappe.generate_hash(length=4)}",
        gender="Female",
        date_of_birth="1990-01-01",
        date_of_joining="2025-01-01",
        company=firm.name,
        status="Active",
        holiday_list=firm.holidays,
        payroll_cost_center=firm.cost_center,
        personal_email=f"synthetic-{frappe.generate_hash(length=8)}@example.com",
        prefered_contact_email="Personal Email",
        salary_currency="USD",
        rootedops_hourly_rate=rate,
        rootedops_pay_model=pay_model,
        rootedops_federal_filing_status="Single",
        rootedops_colorado_filing_status="Single",
        rootedops_payroll_payment_method="Venmo",
        rootedops_payroll_payment_active=1,
    )
    make("Salary Structure Assignment", employee=person.name, salary_structure=firm.structure,
         company=firm.name, currency="USD", from_date="2025-01-01", base=0,
         payroll_payable_account=firm.payable).submit()
    frappe.db.commit()
    return person.name


def work(person, day, start="09:00:00", end="11:45:00", end_day=None):
    for log_type, when in (("IN", f"{day} {start}"), ("OUT", f"{end_day or day} {end}")):
        make("Employee Checkin", employee=person, time=when, log_type=log_type)
    frappe.db.commit()


def payroll_entry(firm, employees, period=WEEK, payment_date=None):
    entry = make(
        "Payroll Entry",
        company=firm.name,
        posting_date=period[1],
        rootedops_payment_date=payment_date or period[1],
        start_date=period[0],
        end_date=period[1],
        payroll_frequency="Weekly",
        currency="USD",
        exchange_rate=1,
        cost_center=firm.cost_center,
        payroll_payable_account=firm.payable,
        payment_account=firm.checking,
        employees=[dict(employee=person) for person in employees],
    )
    frappe.db.commit()
    return entry.name


def email_setup(enabled, encrypt=False):
    frappe.db.set_single_value("Payroll Settings", "email_salary_slip_to_employee", int(enabled))
    frappe.db.set_single_value("Payroll Settings", "encrypt_salary_slips_in_emails", int(encrypt))
    frappe.db.set_single_value("Payroll Settings", "password_policy", "SYN-{date_of_birth.year}" if encrypt else "")
    frappe.db.commit()
