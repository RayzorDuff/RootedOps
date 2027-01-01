"""Payroll lifecycle acceptance against real Frappe, ERPNext and HRMS.

    cd sites && ../env/bin/python -m rootedops_payroll.tests.acceptance.lifecycle SITE [name filter ...]

The module name deliberately does not start with ``test_``: it commits, so it
runs only on a disposable site. ``Regression`` uses only interfaces that exist
before the fix, so CI can show that it fails there.
"""

import email
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe

from rootedops_payroll.api import payroll_entry_actions as actions
from rootedops_payroll.services import payroll_engine as engine
try:
    from rootedops_payroll.services import tax_context
except ImportError:  # the earlier release, run by the regression stage
    tax_context = None
from rootedops_payroll.tests.acceptance import fixtures

FINANCIAL_FIELDS = (
    "docstatus", "company", "employee", "gross_pay", "total_deduction", "net_pay", "total_working_hours",
    "gross_year_to_date", "year_to_date", "month_to_date",
)


def request(function, *args):
    """What a POST request does: commit on success, roll back on failure."""
    try:
        result = function(*args)
    except Exception:
        frappe.db.rollback()
        raise
    frappe.db.commit()
    return result


def prepare(entry):
    return request(actions.create_or_refresh_draft_salary_slips, entry)


def finalize(entry):
    """The same four requests, in the order the Finalize Payroll button sends them."""
    out = {"slips": request(actions.submit_draft_salary_slips, entry)}
    out["accrual"] = request(actions.create_consolidated_draft_journal_entry, entry)
    if not out["accrual"].get("journal_entry_skipped"):
        out["payments"] = request(actions.create_employee_payment_draft_journal_entry, entry)
        out["reserve"] = request(actions.create_tax_reserve_transfer_draft_journal_entry, entry)
    return out


def scenario(hours=(True,), period=fixtures.WEEK, firm=None, prepared=True):
    firm = firm or fixtures.company()
    people = []
    for index, worked in enumerate(hours):
        person = fixtures.employee(firm, f"E{index}")
        if worked:
            fixtures.work(person, period[0])
        people.append(person)
    entry = fixtures.payroll_entry(firm, people, period)
    if prepared:
        prepare(entry)
    return firm, people, entry


def slips(entry):
    doc = frappe.get_doc("Payroll Entry", entry)
    rows = frappe.get_all(
        "Salary Slip",
        filters={"employee": ["in", [row.employee for row in doc.employees]], "start_date": doc.start_date,
                 "end_date": doc.end_date, "docstatus": ["!=", 2]},
        fields=["name", "employee", "docstatus", "modified"],
        order_by="employee asc",
    )
    return rows


def snapshot(name):
    slip = frappe.get_doc("Salary Slip", name)
    money = lambda value: round(float(value), 2) if isinstance(value, float) else value
    return (
        tuple(money(slip.get(field)) for field in FINANCIAL_FIELDS),
        tuple((row.parentfield, row.salary_component, money(row.amount))
              for row in slip.earnings + slip.deductions),
    )


def journals(firm):
    result = {}
    for name in frappe.get_all("Journal Entry", filters={"company": firm.name, "docstatus": ["!=", 2]}, pluck="name"):
        doc = frappe.get_doc("Journal Entry", name)
        remark = doc.user_remark or ""
        kind = (
            "accrual" if remark.startswith("Consolidated payroll accrual")
            else "reserve" if "tax reserve" in remark
            else "payment" if doc.get("rootedops_payroll_payment_salary_slip")
            else "other"
        )
        result.setdefault(kind, []).append(doc)
    return result


def lines(doc):
    return sorted((row.account, round(row.debit_in_account_currency, 2), round(row.credit_in_account_currency, 2))
                  for row in doc.accounts)


def quarter_totals(company, year, quarter):
    from rootedops_payroll.rootedops_payroll.report.quarterly_payroll_tax_report import (
        quarterly_payroll_tax_report as report,
    )

    return report.get_quarter_tax_totals(company, year, quarter)


class PayrollCase(unittest.TestCase):
    def setUp(self):
        frappe.db.rollback()
        frappe.local.message_log = []
        fixtures.ensure_global()
        fixtures.email_setup(False)

    def tearDown(self):
        frappe.db.rollback()

    def assert_positive_week(self, firm, expected_payments=1):
        """2.75 hours at 20.00: gross 55.00, SS 3.41, Medicare 0.80, net 50.79."""
        books = journals(firm)
        self.assertEqual({kind: len(rows) for kind, rows in books.items()},
                         {"accrual": 1, "payment": expected_payments, "reserve": 1})
        tax_expense = frappe.db.get_value("Account", {"company": firm.name, "account_name": "Payroll Tax Expense"})
        self.assertEqual(lines(books["accrual"][0]), sorted([
            (firm.wages, 55.0, 0.0), (tax_expense, 4.21, 0.0),
            (firm.payable, 0.0, 50.79), (firm.tax_payable, 0.0, 8.42),
        ]))
        for payment in books["payment"]:
            self.assertEqual(lines(payment), sorted([(firm.payable, 50.79, 0.0), (firm.checking, 0.0, 50.79)]))
        self.assertEqual(lines(books["reserve"][0]), sorted([(firm.reserve, 8.42, 0.0), (firm.checking, 0.0, 8.42)]))
        for rows in books.values():
            for doc in rows:
                self.assertEqual(doc.docstatus, 0)
                self.assertEqual(round(doc.total_debit, 2), round(doc.total_credit, 2))


class Regression(PayrollCase):
    """The December 2026 incident and the integrity boundaries around it."""

    def test_pay09_pdf_timeout_does_not_stop_finalization(self):
        fixtures.email_setup(True)
        firm, _people, entry = scenario((False, True))
        with patch.object(frappe, "attach_print", side_effect=TimeoutError("synthetic PDF stall")) as render:
            finalize(entry)
        render.assert_not_called()
        self.assertEqual([row.docstatus for row in slips(entry)], [1, 1])
        self.assert_positive_week(firm)

    def test_pay05_interruption_during_submission_leaves_a_draft(self):
        _firm, _people, entry = scenario()
        name = slips(entry)[0].name
        before = snapshot(name)
        with patch.object(engine, "finalize_custom_salary_slip", side_effect=RuntimeError("synthetic kill")):
            with self.assertRaises(RuntimeError):
                request(actions.submit_draft_salary_slips, entry)
        self.assertEqual(snapshot(name), before)

    def test_pay06_interruption_during_normalization_rolls_back(self):
        firm, _people, entry = scenario()
        name = slips(entry)[0].name
        before = snapshot(name)
        original = engine.repair_salary_slip_totals

        def interrupted(value):
            original(value)
            raise RuntimeError("synthetic kill")

        with patch.object(engine, "repair_salary_slip_totals", interrupted):
            with self.assertRaises(RuntimeError):
                request(actions.submit_draft_salary_slips, entry)
        self.assertEqual(snapshot(name), before)
        finalize(entry)
        self.assert_positive_week(firm)

    def test_pay08_interruption_during_accounting_creates_no_orphan(self):
        firm, _people, entry = scenario()
        request(actions.submit_draft_salary_slips, entry)
        for step in (actions.create_consolidated_draft_journal_entry,
                     actions.create_tax_reserve_transfer_draft_journal_entry):
            if step is actions.create_tax_reserve_transfer_draft_journal_entry:
                request(actions.create_consolidated_draft_journal_entry, entry)
                request(actions.create_employee_payment_draft_journal_entry, entry)
            before = len(frappe.get_all("Journal Entry", filters={"company": firm.name}))
            with patch.object(actions, "_write_payroll_entry_summary", side_effect=RuntimeError("synthetic kill")):
                with self.assertRaises(RuntimeError):
                    request(step, entry)
            self.assertEqual(len(frappe.get_all("Journal Entry", filters={"company": firm.name})), before)
        finalize(entry)
        self.assert_positive_week(firm)


class Lifecycle(PayrollCase):
    def test_pay01_positive_payroll(self):
        firm, people, entry = scenario()
        result = finalize(entry)
        slip = frappe.get_doc("Salary Slip", slips(entry)[0].name)
        self.assertEqual((slip.docstatus, slip.company, slip.employee), (1, firm.name, people[0]))
        self.assertEqual((slip.total_working_hours, slip.gross_pay, slip.total_deduction, slip.net_pay),
                         (2.75, 55.0, 4.21, 50.79))
        self.assertEqual((slip.gross_year_to_date, slip.year_to_date, slip.month_to_date), (55.0, 50.79, 50.79))
        self.assertEqual(result["accrual"]["salary_slip_names"], [slip.name])
        self.assertEqual(len(result["payments"]["journal_entries"]), 1)
        self.assert_positive_week(firm)

    def test_pay02_mixed_positive_and_zero_wages(self):
        firm, _people, entry = scenario((False, True))
        result = finalize(entry)
        self.assertEqual(sorted(frappe.db.get_value("Salary Slip", row.name, "net_pay") for row in slips(entry)),
                         [0.0, 50.79])
        self.assertEqual(len(result["payments"]["zero_net_pay_salary_slips"]), 1)
        self.assert_positive_week(firm)

    def test_pay03_entirely_zero_payroll(self):
        firm, _people, entry = scenario((False,))
        result = finalize(entry)
        self.assertTrue(result["accrual"]["journal_entry_skipped"])
        self.assertEqual([row.docstatus for row in slips(entry)], [1])
        self.assertEqual(journals(firm), {})
        finalize(entry)
        self.assertEqual(journals(firm), {})

    def test_pay04_resume_with_a_submitted_slip_and_a_draft(self):
        firm, people, entry = scenario((False, True))
        first = next(row for row in slips(entry) if row.employee == people[0])
        request(engine.submit_custom_salary_slip, first.name)
        before = (snapshot(first.name), frappe.db.get_value("Salary Slip", first.name, "modified"))
        result = finalize(entry)
        self.assertEqual(result["slips"]["already_submitted_salary_slip_names"], [first.name])
        self.assertEqual((snapshot(first.name), frappe.db.get_value("Salary Slip", first.name, "modified")), before)
        self.assertEqual(len(slips(entry)), 2)
        self.assert_positive_week(firm)

    def test_pay06_inconsistent_submitted_slip_is_refused(self):
        firm, _people, entry = scenario()
        name = slips(entry)[0].name
        request(actions.submit_draft_salary_slips, entry)
        frappe.db.set_value("Salary Slip", name, "gross_pay", 1.0, update_modified=False)
        frappe.db.commit()
        with self.assertRaisesRegex(frappe.ValidationError, "inconsistent"):
            request(actions.submit_draft_salary_slips, entry)
        self.assertEqual(frappe.db.get_value("Salary Slip", name, "gross_pay"), 1.0)
        self.assertEqual(journals(firm), {})

    def test_pay07_interruption_after_a_slip_commit(self):
        firm, _people, entry = scenario((False, True))
        original = actions.submit_custom_salary_slip
        calls = []

        def interrupted(name):
            calls.append(name)
            if len(calls) == 2:
                raise RuntimeError("synthetic kill")
            return original(name)

        with patch.object(actions, "submit_custom_salary_slip", interrupted):
            with self.assertRaises(RuntimeError):
                request(actions.submit_draft_salary_slips, entry)
        self.assertEqual(sorted(row.docstatus for row in slips(entry)), [0, 1])
        done = snapshot(calls[0])
        finalize(entry)
        self.assertEqual(snapshot(calls[0]), done)
        self.assert_positive_week(firm)

    def test_pay12_repeated_finalization_also_after_submitting_vouchers(self):
        firm, _people, entry = scenario()
        finalize(entry)
        finalize(entry)
        self.assert_positive_week(firm)
        accrual = journals(firm)["accrual"][0]
        accrual.submit()
        frappe.db.commit()
        finalize(entry)
        books = journals(firm)
        self.assertEqual([doc.name for doc in books["accrual"]], [accrual.name])
        self.assertEqual((len(books["payment"]), len(books["reserve"])), (1, 1))

    def test_pay18_companies_stay_isolated(self):
        first = scenario()
        second = scenario()
        finalize(first[2])
        finalize(second[2])
        for firm, _people, entry in (first, second):
            self.assert_positive_week(firm)
            for rows in journals(firm).values():
                for doc in rows:
                    self.assertEqual({frappe.db.get_value("Account", r.account, "company") for r in doc.accounts},
                                     {firm.name})
            self.assertEqual({frappe.db.get_value("Salary Slip", r.name, "company") for r in slips(entry)}, {firm.name})

    def test_pay20_stale_payroll_entry_is_refused_until_reloaded(self):
        _firm, _people, entry = scenario()
        stale = frappe.get_doc("Payroll Entry", entry)
        finalize(entry)
        with self.assertRaises(frappe.TimestampMismatchError):
            stale.save()
        frappe.db.rollback()
        frappe.get_doc("Payroll Entry", entry).save()

    def test_pay21_installation_provides_the_payroll_entry_fields(self):
        for fieldname, _kind, _options in fixtures.PAYROLL_ENTRY_FIELDS:
            self.assertTrue(frappe.db.has_column("Payroll Entry", fieldname), fieldname)

    def test_pay23_overnight_and_calendar_year_boundary(self):
        firm = fixtures.company()
        person = fixtures.employee(firm, "Overnight", pay_model="hybrid_overnight")
        results = []
        for period, paid in ((("2026-12-21", "2026-12-27"), "2026-12-28"),
                             (("2026-12-28", "2027-01-03"), "2027-01-04"),
                             (("2027-01-04", "2027-01-10"), "2027-01-11")):
            fixtures.work(person, period[0], "21:00:00", "07:00:00",
                          end_day=str(frappe.utils.add_days(period[0], 1)))
            expected = engine.hybrid_overnight_summary(person, period[0], period[1], fixtures.HOURLY_RATE, 100.0)
            entry = fixtures.payroll_entry(firm, [person], period, payment_date=paid)
            prepare(entry)
            request(actions.submit_draft_salary_slips, entry)
            slip = frappe.get_doc("Salary Slip", slips(entry)[0].name)
            self.assertEqual(expected["overnight_shift_count"], 1)
            self.assertEqual(slip.gross_pay, expected["gross"])
            self.assertEqual({row.salary_component for row in slip.earnings}, {"Hourly Wage", "Overnight Shift Pay"})
            results.append(slip)
        december, first, second = results

        def by_component(slip, field):
            return {row.salary_component: round(row.get(field), 2) for row in slip.earnings + slip.deductions}

        # Paid in January: the December slip does not count.
        self.assertEqual(first.gross_year_to_date, first.gross_pay)
        self.assertEqual(first.year_to_date, first.net_pay)
        self.assertEqual(by_component(first, "year_to_date"), by_component(first, "amount"))
        self.assertEqual(second.gross_year_to_date, round(first.gross_pay + second.gross_pay, 2))
        for component, amount in by_component(second, "amount").items():
            self.assertEqual(by_component(second, "year_to_date")[component],
                             round(by_component(first, "amount")[component] + amount, 2))
        self.assertEqual(december.gross_year_to_date, december.gross_pay)
        self.assertEqual(tax_context.ytd_gross_paid(person, "2027-01-04", first.name), 0)
        self.assertEqual(tax_context.ytd_gross_paid(person, "2027-01-11", second.name), first.gross_pay)
        self.assertEqual([tax_context.provenance_of(slip)["rules"] for slip in results],
                         ["US-CO-2026.r1", "US-CO-2027.r1", "US-CO-2027.r1"])


class PaymentYear(PayrollCase):
    """Taxes follow the date wages are paid. Weekly gross 55.00 unless stated."""

    WORKED = ("2026-12-28", "2027-01-03")

    def prepared(self, paid, firm=None, person=None, period=None, hourly=20.0):
        period = period or self.WORKED
        firm = firm or fixtures.company()
        if not person:
            person = fixtures.employee(firm, "Year", rate=hourly)
        fixtures.work(person, period[0])
        entry = fixtures.payroll_entry(firm, [person], period, payment_date=paid)
        prepare(entry)
        return firm, person, entry

    def submitted(self, entry):
        request(actions.submit_draft_salary_slips, entry)
        return frappe.get_doc("Salary Slip", slips(entry)[0].name)

    def amounts(self, slip):
        return {row.salary_component: round(row.amount, 2) for row in slip.deductions}

    def test_tax01_one_week_across_the_year_is_taxed_when_paid(self):
        firm, _person, entry = self.prepared("2027-01-04")
        fixtures.employer_setting(
            firm.name, famli_participation="Participating", famli_employer_size="10 or more employees",
            famli_employee_rate=0.43, famli_employer_rate=0.43)
        frappe.db.commit()
        prepare(entry)
        slip = self.submitted(entry)
        # 55.00: SS 3.41, Medicare 0.80, FAMLI 0.43% = 0.24; income tax is zero at this wage.
        self.assertEqual(self.amounts(slip), {"Social Security": 3.41, "Medicare": 0.80, "Colorado FAMLI": 0.24})
        record = tax_context.provenance_of(slip)
        self.assertEqual((record["rules"], record["payment_date"]), ("US-CO-2027.r1", "2027-01-04"))
        self.assertEqual(record["employer"]["colorado_famli"]["employer_expense"], 0.24)

    def test_tax09_event_cost_report_uses_the_payment_year(self):
        from rootedops_payroll.rootedops_payroll.report.payroll_event_cost_report import (
            payroll_event_cost_report as report,
        )

        firm = fixtures.company()
        person = fixtures.employee(firm, "Event")
        fixtures.work(person, fixtures.WEEK[0])
        _columns, rows, message, _chart, summary = report.execute({
            "company": firm.name, "employee": person, "payment_date": "2027-01-04",
            "window_start": f"{fixtures.WEEK[0]} 00:00:00", "window_end": f"{fixtures.WEEK[1]} 23:59:59"})
        self.assertIn("2027-01-04", message)
        self.assertTrue(rows)
        self.assertEqual(summary[2]["value"], 4.21)

    def test_tax10_ui_rate_is_configured_and_reconciled(self):
        firm, _person, entry = self.prepared("2027-01-04")
        values = {
            "company": firm.name, "effective_from": "2027-01-01", "effective_to": "2027-12-31",
            "ui_status": "Liable", "ui_rate": 2.63,
            "ui_base_rate": 2.13, "ui_employment_support_rate": 0.1, "ui_benefit_recovery_rate": 0.05,
            "ui_program_support_rate": 0.2, "ui_workforce_development_rate": 0.15,
        }
        with self.assertRaises(frappe.ValidationError):  # no registration on the Company yet
            tax_context.configure_employer_tax_setting(values, apply=1)
        frappe.db.rollback()
        frappe.db.set_value("Company", firm.name, ACCOUNT_FIELD, "000SYNTHETIC")
        frappe.db.commit()
        with self.assertRaises(frappe.ValidationError):
            tax_context.configure_employer_tax_setting(dict(values, ui_rate=2.5), apply=1)
        with self.assertRaises(frappe.ValidationError):
            tax_context.configure_employer_tax_setting(dict(values, ui_employer_account="999"), apply=1)
        preview = tax_context.configure_employer_tax_setting(values)
        self.assertEqual((preview["action"], preview["applied"]), ("update", False))
        self.assertNotIn("000SYNTHETIC", str(preview))
        self.assertTrue(tax_context.configure_employer_tax_setting(values, apply=1)["applied"])
        self.assertEqual(tax_context.configure_employer_tax_setting(values, apply=1)["action"], "unchanged")
        frappe.db.commit()
        prepare(entry)
        record = tax_context.provenance_of(self.submitted(entry))["employer"]
        self.assertEqual(record["colorado_ui"]["amount"], 1.45)  # 55.00 * 2.63%
        self.assertEqual(record["ui_profile"]["employer_account"], "000SYNTHETIC")
        self.assertEqual(record["ui_profile"]["components"]["ui_base_rate"], 2.13)
        report = tax_context.ui_premium_reconciliation(firm.name, 2027, 1)
        self.assertEqual(report["rates"][0]["sum_of_payment_premiums"], 1.45)
        warnings = tax_context.payroll_tax_readiness(firm.name, "2027-01-04")["warnings"]
        self.assertTrue(any("wage base" in warning for warning in warnings))

    def test_tax02_payment_date_is_required(self):
        firm = fixtures.company()
        person = fixtures.employee(firm, "Undated")
        fixtures.work(person, fixtures.WEEK[0])
        entry = fixtures.payroll_entry(firm, [person])
        frappe.db.set_value("Payroll Entry", entry, "rootedops_payment_date", None)
        frappe.db.commit()
        with self.assertRaises(frappe.ValidationError):
            prepare(entry)
        self.assertEqual(slips(entry), [])

    def test_tax03_missing_rules_or_employer_settings_stop_payroll(self):
        for paid in ("2028-01-07", "2027-01-04"):
            with self.subTest(paid=paid):
                firm = fixtures.company()
                frappe.db.delete("RootedOps Employer Tax Setting", {"company": firm.name})
                person = fixtures.employee(firm, "Unsupported")
                fixtures.work(person, self.WORKED[0])
                entry = fixtures.payroll_entry(firm, [person], self.WORKED, payment_date=paid)
                with self.assertRaises(frappe.ValidationError):
                    prepare(entry)
                self.assertEqual(slips(entry), [])
        self.assertFalse(tax_context.payroll_tax_readiness(firm.name, "2027-01-04")["ready"])

    def test_tax04_social_security_limit_and_new_year_reset(self):
        # 2.75 hours at 72000.00 an hour is 198000.00 a week.
        firm, person, entry = self.prepared("2026-12-28", period=("2026-12-21", "2026-12-27"), hourly=72000.0)
        december = self.submitted(entry)
        self.assertEqual(self.amounts(december)["Social Security"], 11439.00)  # 184500 * 6.2%
        _firm, _person, entry = self.prepared("2027-01-04", firm, person)
        january = self.submitted(entry)
        self.assertEqual(self.amounts(january)["Social Security"], 11922.60)  # 192300 * 6.2%

    def test_tax05_payment_recorded_in_another_year_is_refused(self):
        _firm, _person, entry = self.prepared("2026-12-28", period=("2026-12-21", "2026-12-27"))
        result = finalize(entry)
        payment = frappe.get_doc("Journal Entry", journals(_firm)["payment"][0].name)
        self.assertEqual(str(payment.posting_date), "2026-12-28")
        payment.posting_date = "2027-01-04"
        with self.assertRaises(frappe.ValidationError):
            payment.submit()
        frappe.db.rollback()

    def test_tax06_wages_paid_since_preparation_require_a_refresh(self):
        firm, person, later = self.prepared("2027-01-11", period=("2027-01-04", "2027-01-10"))
        _firm, _person, earlier = self.prepared("2027-01-04", firm, person)
        self.submitted(earlier)
        with self.assertRaises(frappe.ValidationError):
            request(actions.submit_draft_salary_slips, later)
        prepare(later)
        self.assertEqual(self.submitted(later).gross_year_to_date, 110.0)

    def test_tax07_later_settings_do_not_restate_an_earlier_quarter(self):
        firm, _person, entry = self.prepared("2026-12-28", period=("2026-12-21", "2026-12-27"))
        self.submitted(entry)
        before = quarter_totals(firm.name, 2026, "Q4")
        self.assertEqual(before["gross_pay"], 55.0)
        frappe.db.set_value("Company", firm.name, {
            "rootedops_colorado_famli_enabled": 1, "rootedops_colorado_famli_employer_rate": 0.5})
        frappe.db.commit()
        self.assertEqual(quarter_totals(firm.name, 2026, "Q4"), before)

    def test_tax08_historical_payment_date_is_previewed_then_recorded(self):
        _firm, person, entry = self.prepared("2026-12-28", period=("2026-12-21", "2026-12-27"))
        slip = self.submitted(entry)
        frappe.db.set_value("Salary Slip", slip.name, "rootedops_payment_date", None)
        frappe.db.commit()
        with self.assertRaises(frappe.ValidationError):
            tax_context.ytd_gross_paid(person, "2027-01-04")
        tax_context.record_historical_payment_date(slip.name, "2026-12-28", "synthetic bank record")
        self.assertIsNone(frappe.db.get_value("Salary Slip", slip.name, "rootedops_payment_date"))
        tax_context.record_historical_payment_date(slip.name, "2026-12-28", "synthetic bank record", apply=1)
        frappe.db.commit()
        self.assertEqual(tax_context.ytd_gross_paid(person, "2027-01-04"), 0)


ACCOUNT_FIELD = "rootedops_colorado_ui_employer_account"
SETTING = "RootedOps Employer Tax Setting"
DECEMBER = ("2026-12-21", "2026-12-27")


def payment_of(slip_name):
    name = frappe.db.get_value(
        "Journal Entry", {"rootedops_payroll_payment_salary_slip": slip_name, "docstatus": ["!=", 2]})
    return frappe.get_doc("Journal Entry", name) if name else None


def post(entry, posting_date=None):
    """Submit a voucher the way the operator does once the money has been sent."""
    if posting_date:
        entry.posting_date = posting_date
    entry.cheque_no, entry.cheque_date = "SYNTHETIC", entry.posting_date
    entry.submit()
    frappe.db.commit()
    return entry


def undated(*names):
    """As a slip from before payment dates were recorded, made when its period ended.

    A slip is dated the day it is created. Left like that, these historical ones would move to another quarter's
    reports whenever the tests run outside their quarter, which recovery rightly asks the operator to confirm."""
    for name in names:
        frappe.db.set_value("Salary Slip", name, {
            "rootedops_payment_date": None, "rootedops_tax_provenance": None,
            "posting_date": frappe.db.get_value("Salary Slip", name, "end_date")})
    frappe.db.commit()


def paid_week(hours=(True,), period=fixtures.WEEK):
    firm, people, entry = scenario(hours, period)
    finalize(entry)
    by_employee = {row.employee: row.name for row in slips(entry)}
    return firm, people, [by_employee[person] for person in people]


def ledger(company):
    return sorted(
        (row.voucher_no, row.account, round(row.debit, 2), round(row.credit, 2), row.is_cancelled)
        for row in frappe.get_all(
            "GL Entry", filters={"company": company},
            fields=["voucher_no", "account", "debit", "credit", "is_cancelled"]))


def vouchers_state(company):
    return sorted(
        (row.name, row.docstatus, str(row.modified))
        for row in frappe.get_all("Journal Entry", filters={"company": company},
                                  fields=["name", "docstatus", "modified"]))


class Registration(PayrollCase):
    def test_cfg01_company_registration_is_the_only_source(self):
        from rootedops_payroll.services import employer_registration as registration

        firm = fixtures.company()
        with self.assertRaises(frappe.ValidationError):
            fixtures.employer_setting(firm.name, ui_status="Liable", ui_rate=2.63)
        frappe.db.rollback()
        frappe.db.set_value("Company", firm.name, ACCOUNT_FIELD, "0007700")
        setting = fixtures.employer_setting(firm.name, ui_status="Liable", ui_rate=2.63)
        self.assertFalse(setting.ui_employer_account)
        self.assertEqual(tax_context.employer_settings(firm.name, "2027-01-04")["ui"]["employer_account"], "0007700")
        meta = frappe.get_meta(SETTING)
        self.assertTrue(meta.get_field("ui_employer_account").hidden)
        self.assertEqual(registration.compare_copies(firm.name), [])

    def test_cfg02_retained_copies_are_compared_never_overwritten(self):
        from rootedops_payroll.services import employer_registration as registration

        cases = {"matches": ("0001", "0001"), "differs": ("0002", "0003"), "company_missing": ("", "0004")}
        firms = {}
        for status, (canonical, copy) in cases.items():
            firm = fixtures.company()
            setting = fixtures.employer_setting(firm.name)
            frappe.db.set_value(SETTING, setting.name, "ui_employer_account", copy)
            frappe.db.set_value("Company", firm.name, ACCOUNT_FIELD, canonical)
            firms[status] = (firm.name, setting.name)
        frappe.db.commit()
        report = [registration.compare_copies(company)[0]["status"] for company, _setting in firms.values()]
        self.assertEqual(report, list(cases))
        preflight = registration.ui_registration_preflight()
        for number in ("0001", "0002", "0003", "0004"):
            self.assertNotIn(f"'{number}'", str(preflight))

        adopted = registration.adopt_missing_registrations()
        self.assertIn(firms["company_missing"][0], adopted)
        self.assertNotIn(firms["differs"][0], adopted)
        self.assertEqual(registration.adopt_missing_registrations(), [])
        value = lambda company: frappe.db.get_value("Company", company, ACCOUNT_FIELD)
        self.assertEqual(value(firms["company_missing"][0]), "0004")  # leading zeros kept
        self.assertEqual(value(firms["differs"][0]), "0002")
        self.assertEqual(frappe.db.get_value(SETTING, firms["differs"][1], "ui_employer_account"), "0003")

        company, setting = firms["differs"]
        warnings = tax_context.payroll_tax_readiness(company, "2027-01-04")["warnings"]
        self.assertTrue(any("differs from the Company" in warning for warning in warnings))
        self.assertFalse(registration.confirm_ui_registration(company)["applied"])
        self.assertTrue(registration.confirm_ui_registration(company, apply=1)["applied"])
        self.assertFalse(registration.confirm_ui_registration(company, apply=1)["applied"])
        self.assertEqual(registration.compare_copies(company)[0]["status"], "differs_reviewed")

    def test_cfg03_company_2026_fields_are_protected_once_payroll_used_them(self):
        firm, _person, _slips = paid_week()
        before = quarter_totals(firm.name, 2026, "Q4")
        company = frappe.get_doc("Company", firm.name)
        company.set(ACCOUNT_FIELD, "0009")
        company.save()
        company.rootedops_colorado_ui_rate = 3.5
        with self.assertRaises(frappe.ValidationError):
            company.save()
        frappe.db.rollback()
        self.assertEqual(quarter_totals(firm.name, 2026, "Q4"), before)
        meta = frappe.get_meta("Company")
        for field in ("rootedops_colorado_ui_rate", "rootedops_colorado_famli_employer_rate"):
            self.assertTrue(meta.get_field(field).read_only, field)
        self.assertFalse(meta.get_field(ACCOUNT_FIELD).read_only)

    def test_cfg04_rollover_to_synthetic_2028_rules(self):
        from rootedops_payroll.tax import rules as tax_rules

        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory)
        for source in tax_rules.DATA_DIRECTORY.glob("*.json"):
            shutil.copy(source, directory / source.name)
        data = json.loads((tax_rules.DATA_DIRECTORY / "us-co-2027.r1.json").read_text())
        data.update(tax_year=2028, revision=1, status="approved", effective_from="2028-01-01",
                    effective_to="2028-12-31", notes="SYNTHETIC TEST DATA")
        data["colorado_famli"].update(employee_rate_percent="0.60", employer_rate_percent="0.60")
        (directory / "us-co-2028.r1.json").write_text(json.dumps(data))

        firm = fixtures.company()
        frappe.db.set_value("Company", firm.name, ACCOUNT_FIELD, "0000028")
        fixtures.employer_setting(
            firm.name, famli_participation="Participating", famli_employer_size="10 or more employees",
            ui_status="Liable", ui_rate=2.63)
        person = fixtures.employee(firm, "Rollover")
        fixtures.work(person, "2027-12-20")
        entry = fixtures.payroll_entry(firm, [person], ("2027-12-20", "2027-12-26"), payment_date="2028-01-03")
        with patch.object(tax_rules, "DATA_DIRECTORY", directory):
            plan = tax_context.next_year_setting(firm.name, 2028)
            values = plan["values"]
            self.assertEqual(
                (values["famli_participation"], values["ui_status"], values["famli_employee_rate"],
                 values["famli_employer_rate"]), ("Participating", "Liable", 0.6, 0.6))
            for blank in ("ui_rate", "ui_employer_account", "verified_by", "evidence"):
                self.assertNotIn(blank, values)
            with self.assertRaises(frappe.ValidationError):
                prepare(entry)
            frappe.db.rollback()
            frappe.get_doc(dict(values, doctype=SETTING, ui_rate=1.5, verified_by="Synthetic",
                                verified_on="2027-12-01", evidence="Synthetic notice")).insert()
            frappe.db.commit()
            self.assertIn("existing", tax_context.next_year_setting(firm.name, 2028))
            prepare(entry)
            request(actions.submit_draft_salary_slips, entry)
            record = tax_context.provenance_of(frappe.get_doc("Salary Slip", slips(entry)[0].name))
        self.assertEqual(record["rules"], "US-CO-2028.r1")
        self.assertEqual(record["employer"]["ui_profile"]["employer_account"], "0000028")
        self.assertEqual(record["employer"]["colorado_famli"]["employer_expense"], 0.33)  # 55.00 * 0.60%


class W2Preparation(PayrollCase):
    def report(self, firm, year=2026, household=0, number="123456789"):
        """Run the installed report as Desk does. ``number`` is a synthetic SSN or one for each employee."""
        from frappe.desk.query_report import run
        from rootedops_payroll.rootedops_payroll.report.w2_preparation_report import w2_preparation_report as module

        find = number.get if isinstance(number, dict) else (lambda _employee: number)
        filters = {"company": firm.name, "year": year, "household_employer": household}
        with patch.object(module, "_get_ssn", side_effect=find):
            result = run("W2 Preparation Report", filters=filters, ignore_prepared_report=True)
        self.assertNotIn("123456789", str(result))
        return {row["employee"]: row for row in result["result"] if isinstance(row, dict) and row.get("employee")}

    def complete(self, *people):
        for person in people:
            frappe.db.set_value("Employee", person, {"last_name": "Synthetic", "current_address": "1 Example St"})
        frappe.db.commit()

    def test_w201_boxes_follow_the_payment_year(self):
        firm, (person,), _names = paid_week()
        self.complete(person)
        fixtures.work(person, DECEMBER[0])
        entry = fixtures.payroll_entry(firm, [person], DECEMBER, payment_date="2027-01-04")
        prepare(entry)
        request(actions.submit_draft_salary_slips, entry)
        before = [snapshot(row.name) for row in slips(entry)]
        for year in (2026, 2027):
            row = self.report(firm, year)[person]
            self.assertEqual([row[f"box_{box}"] for box in (1, 2, 3, 4, 5, 6, 16, 17)],
                             [55.0, 0.0, 55.0, 3.41, 55.0, 0.80, 55.0, 0.0], year)
            self.assertEqual((row["salary_slips"], row["review"]), (1, ""), year)
        self.assertEqual([snapshot(row.name) for row in slips(entry)], before)

    def test_w202_an_undated_december_slip_is_named_in_both_years(self):
        firm, (person,), (name,) = paid_week(period=DECEMBER)
        self.complete(person)
        undated(name)
        rows = {year: self.report(firm, year)[person] for year in (2026, 2027)}
        self.assertEqual({year: row["box_1"] for year, row in rows.items()}, {2026: 55.0, 2027: 0.0})
        for row in rows.values():
            self.assertIn(name, row["review"])

    def test_w203_drafts_cancelled_slips_and_other_companies_are_left_out(self):
        firm, (kept, cancelled), names = paid_week((True, True))
        other, (stranger,), _names = paid_week()
        frappe.db.set_value("Salary Slip", names[1], "docstatus", 2)
        drafted = fixtures.employee(firm, "Draft")
        fixtures.work(drafted, DECEMBER[0])
        entry = fixtures.payroll_entry(firm, [drafted], DECEMBER)
        prepare(entry)
        rows = self.report(firm)
        self.assertEqual(sorted(rows), sorted([kept, drafted]))
        self.assertEqual(rows[drafted]["box_1"], 0.0)
        self.assertIn(slips(entry)[0].name, rows[drafted]["review"])
        self.assertEqual(list(self.report(other)), [stranger])

    def test_w204_household_and_identity_checks(self):
        firm, people, _names = paid_week((True, True, True))
        self.complete(*people)
        rows = self.report(firm, household=1, number={
            people[0]: "123456789", people[1]: "123456789", people[2]: "900000000"})
        self.assertIsNone(rows[people[0]].get("box_3"))
        self.assertIn("4.21", rows[people[0]]["review"])
        self.assertIn(people[1], rows[people[0]]["review"])
        self.assertIn("No valid Social Security number", rows[people[2]]["review"])


    def test_w205_famli_the_employer_paid_is_found_after_the_setting_changed(self):
        """Slips without a record, from when the employer paid the share; the Company now says employees pay."""
        firm, (person,), (early,) = paid_week(period=("2026-10-26", "2026-11-01"))
        self.complete(person)
        undated(early)
        self.assertEqual(self.report(firm)[person]["famli_not_withheld"], 0.0)  # not taking part
        frappe.db.set_value("Company", firm.name, {
            "rootedops_colorado_famli_enabled": 1, "rootedops_colorado_famli_employee_rate": 0.44,
            "rootedops_colorado_famli_wage_base": 184500, "rootedops_colorado_famli_employer_pays_employee": 0,
            "rootedops_colorado_famli_effective_date": "2026-11-02"})
        frappe.db.commit()
        fixtures.work(person, fixtures.WEEK[0])
        entry = fixtures.payroll_entry(firm, [person])
        prepare(entry)
        request(actions.submit_draft_salary_slips, entry)
        row = self.report(firm)[person]
        # 55.00 * 0.44% = 0.24 for each week
        self.assertEqual((row["famli_withheld"], row["famli_not_withheld"], row["box_1"]), (0.24, 0.24, 110.0))
        self.assertIn("1 salary slip(s) dated 2026-11-01", row["review"])


class Recovery(PayrollCase):
    def recover(self, firm, apply=0):
        from rootedops_payroll.services.payment_recovery import recover_historical_payment_dates

        result = request(recover_historical_payment_dates, firm.name, apply)
        return result, {row["salary_slip"]: row for row in result["slips"]}

    def test_rec01_only_an_unambiguous_submitted_voucher_is_applied(self):
        firm, people, names = paid_week((True,) * 6 + (False,))
        good, draft, cancelled, duplicate, unlinked, unpaid, zero = names
        post(payment_of(good))
        post(payment_of(cancelled)).cancel()
        first = post(payment_of(duplicate))
        second = frappe.copy_doc(first)
        for field in ("rootedops_payroll_payment_employee", "rootedops_payroll_payment_salary_slip"):
            second.set(field, first.get(field))
        second.rootedops_payroll_payment_key = f"{first.rootedops_payroll_payment_key}:again"
        second.insert()
        post(second)
        manual = frappe.copy_doc(payment_of(unlinked))
        # copy_doc keeps these; an older voucher has neither.
        manual.rootedops_payroll_payment_employee = manual.rootedops_payroll_payment_salary_slip = None
        manual.user_remark = f"Payroll transfer for {unlinked}"
        frappe.delete_doc("Journal Entry", payment_of(unlinked).name, force=True)
        manual.insert()
        post(manual)
        frappe.delete_doc("Journal Entry", payment_of(unpaid).name, force=True)
        undated(*names)
        before = ([snapshot(name) for name in names], ledger(firm.name), vouchers_state(firm.name))

        preview, rows = self.recover(firm)
        self.assertEqual(
            [rows[name]["status"] for name in names],
            ["ready", "unmatched", "unmatched", "conflict", "candidate", "unmatched", "zero_wage"])
        self.assertEqual(rows[unlinked]["candidates"][0]["journal_entry"], manual.name)
        self.assertEqual(preview["applied"], [])
        self.assertIsNone(frappe.db.get_value("Salary Slip", good, "rootedops_payment_date"))

        applied, _rows = self.recover(firm, apply=1)
        self.assertEqual(applied["applied"], [good])
        self.assertEqual(str(frappe.db.get_value("Salary Slip", good, "rootedops_payment_date")), fixtures.WEEK[1])
        comments = frappe.get_all(
            "Comment", filters={"reference_doctype": "Salary Slip", "reference_name": good}, pluck="content")
        self.assertTrue(any(payment_of(good).name in comment for comment in comments))
        again, rows = self.recover(firm, apply=1)
        self.assertEqual(again["applied"], [])
        self.assertNotIn(good, rows)
        self.assertEqual(
            before, ([snapshot(name) for name in names], ledger(firm.name), vouchers_state(firm.name)))

    def test_rec02_a_voucher_in_another_year_needs_confirmation(self):
        firm, _people, (name,) = paid_week(period=DECEMBER)
        undated(name)
        post(payment_of(name), "2027-01-04")
        with patch("rootedops_payroll.services.payment_recovery.today", return_value="2027-01-01"):
            _result, rows = self.recover(firm)
        self.assertEqual(rows[name]["status"], "conflict")  # a voucher dated after today proves nothing
        with patch("rootedops_payroll.services.payment_recovery.today", return_value="2027-02-01"):
            result, rows = self.recover(firm, apply=1)
        self.assertEqual((rows[name]["status"], rows[name]["payment_date"]), ("needs_confirmation", "2027-01-04"))
        self.assertEqual(result["applied"], [])
        self.assertIsNone(frappe.db.get_value("Salary Slip", name, "rootedops_payment_date"))

    def test_rec03_zero_wage_december_slips_do_not_block_january(self):
        firm, (worker, idle), (positive, zero) = paid_week((True, False), DECEMBER)
        undated(positive, zero)
        self.assertEqual(tax_context.ytd_gross_paid(idle, "2027-01-04"), 0)
        with self.assertRaises(frappe.ValidationError):
            tax_context.ytd_gross_paid(worker, "2027-01-04")
        blockers = tax_context.payroll_tax_readiness(firm.name, "2027-01-04")["blockers"]
        self.assertEqual([item.split(":")[0] for item in blockers], [worker])
        post(payment_of(positive))
        self.recover(firm, apply=1)
        self.assertTrue(tax_context.payroll_tax_readiness(firm.name, "2027-01-04")["ready"])
        self.assertEqual(tax_context.ytd_gross_paid(worker, "2027-01-04"), 0)
        self.assertIsNone(frappe.db.get_value("Salary Slip", zero, "rootedops_payment_date"))
        self.assertEqual(frappe.db.get_value("Salary Slip", zero, "docstatus"), 1)
        self.assertEqual(quarter_totals(firm.name, 2026, "Q4")["gross_pay"], 55.0)
        self.assertEqual(quarter_totals(firm.name, 2027, "Q1").get("gross_pay", 0), 0)
        # Gross pay with nothing left to pay is still wages: its date is required.
        frappe.db.set_value("Salary Slip", positive, {"net_pay": 0, "rootedops_payment_date": None})
        self.assertFalse(tax_context.is_zero_wage_slip(positive))


class YearBoundary(PayrollCase):
    """Recovery and cross-year payroll give the same result on either side of New Year, whatever the site's time
    zone, and in later years."""

    CASES = ((Recovery, "test_rec01_only_an_unambiguous_submitted_voucher_is_applied"),
             (Recovery, "test_rec02_a_voucher_in_another_year_needs_confirmation"),
             (Recovery, "test_rec03_zero_wage_december_slips_do_not_block_january"),
             (PaymentYear, "test_tax01_one_week_across_the_year_is_taxed_when_paid"))
    ZONES = ("America/Denver", "Asia/Kolkata", "UTC", "Pacific/Auckland")

    def test_year01_recovery_before_and_after_midnight(self):
        for zone in self.ZONES:
            for local_time in ("2026-12-31 23:50:00", "2027-01-01 00:10:00"):
                self.run_cases(zone, local_time, self.CASES)

    def test_year02_recovery_still_works_in_a_later_year(self):
        self.run_cases("America/Denver", "2031-03-15 12:00:00", self.CASES)

    def test_year03_a_missing_fiscal_year_blocks_readiness(self):
        firm = fixtures.company()
        day = "2099-01-07"  # no fixture, including the simulated later years, creates this far ahead
        blockers = tax_context.payroll_tax_readiness(firm.name, day)["blockers"]
        self.assertIn(f"No Fiscal Year covers {day}.", blockers)

    def run_cases(self, zone, local_time, cases):
        for suite, case in cases:
            with self.subTest(zone=zone, now=local_time, case=case), fixtures.site_clock(zone, local_time):
                self.assertEqual(frappe.utils.today(), local_time[:10])
                suite(case).debug()


BASELINE_MARK = "payroll_acceptance_baseline"


def baseline_state(seeded):
    """Everything an upgrade must leave as it was."""
    settings = {}
    for name in seeded["settings"]:
        doc = frappe.get_doc(SETTING, name)
        settings[name] = {field: str(doc.get(field)) for field in seeded["setting_fields"]}
    return json.loads(json.dumps({
        "settings": settings,
        "company_fields": {
            company: {field: str(frappe.db.get_value("Company", company, field)) for field in (
                "rootedops_colorado_ui_enabled", "rootedops_colorado_ui_rate", "rootedops_colorado_ui_wage_base")}
            for company in seeded["companies"]},
        "slips": [snapshot(name) for name in seeded["slips"]],
        "ledger": ledger(seeded["companies"][0]),
        "quarter": quarter_totals(seeded["companies"][0], 2026, "Q4"),
    }, default=str))


def seed_baseline():
    """Run by the production revision, before the upgrade."""
    fixtures.ensure_global()
    firm, (worker, _idle), names = paid_week((True, False), DECEMBER)
    post(payment_of(names[0]))
    frappe.db.set_value("Company", firm.name, {
        "rootedops_colorado_ui_enabled": 1, "rootedops_colorado_ui_rate": 1.7,
        "rootedops_colorado_ui_effective_date": "2026-01-01"})
    undated(*names)
    companies, settings = [firm.name], []
    for index, (canonical, copy) in enumerate((("0001", "0001"), ("0002", "0003"), ("", "0004"))):
        company = firm.name if not index else fixtures.company().name
        if index:
            companies.append(company)
        frappe.db.set_value("Company", company, ACCOUNT_FIELD, canonical)
        settings.append(fixtures.employer_setting(
            company, ui_status="Liable", ui_rate=2.63, ui_employer_account=copy,
            famli_participation="Participating", famli_employer_size="Fewer than 10 employees",
            famli_employee_rate=0.43, famli_employer_rate=0).name)
    frappe.db.commit()
    seeded = {"companies": companies, "settings": settings, "slips": names, "worker": worker,
              "setting_fields": [field.fieldname for field in frappe.get_meta(SETTING).fields
                                 if field.fieldtype not in ("Section Break", "Column Break")]}
    seeded["state"] = baseline_state(seeded)
    frappe.db.set_default(BASELINE_MARK, json.dumps(seeded))
    frappe.db.commit()


class ProductionUpgrade(PayrollCase):
    def test_upg01_production_data_survives_and_january_can_be_paid(self):
        from rootedops_payroll.services import employer_registration as registration
        from rootedops_payroll.services.payment_recovery import recover_historical_payment_dates

        marker = frappe.db.get_default(BASELINE_MARK)
        if not marker:
            self.skipTest("This site was not upgraded from the production revision.")
        seeded = json.loads(marker)
        matching, differing, missing = seeded["companies"]
        self.assertEqual(baseline_state(seeded), seeded["state"])
        value = lambda company: frappe.db.get_value("Company", company, ACCOUNT_FIELD)
        self.assertEqual([value(matching), value(differing), value(missing)], ["0001", "0002", "0004"])
        self.assertEqual(
            [registration.compare_copies(company)[0]["status"] for company in seeded["companies"]],
            ["matches", "differs", "matches"])
        self.assertTrue(frappe.get_meta("Company").get_field("rootedops_colorado_ui_rate").read_only)

        firm = frappe._dict(name=matching)
        preview = recover_historical_payment_dates(matching)
        self.assertEqual(preview["counts"], {"ready": 1, "zero_wage": 1})
        self.assertEqual(request(recover_historical_payment_dates, matching, 1)["applied"], [seeded["slips"][0]])
        self.assertEqual(request(recover_historical_payment_dates, matching, 1)["applied"], [])
        self.assertEqual(baseline_state(seeded), seeded["state"])

        for label, field in (("payable", "RO Payroll Payable"), ("checking", "Synthetic Checking")):
            firm[label] = frappe.db.get_value("Account", {"company": matching, "account_name": field})
        firm.cost_center = frappe.db.get_value("Company", matching, "cost_center")
        for period, paid in ((("2026-12-28", "2027-01-03"), "2027-01-04"),
                             (("2027-01-04", "2027-01-10"), "2027-01-11")):
            self.assertTrue(tax_context.payroll_tax_readiness(matching, paid)["ready"])
            fixtures.work(seeded["worker"], period[0])
            entry = fixtures.payroll_entry(firm, [seeded["worker"]], period, payment_date=paid)
            prepare(entry)
            finalize(entry)
        record = tax_context.provenance_of(frappe.get_doc("Salary Slip", slips(entry)[0].name))
        self.assertEqual((record["rules"], record["ytd_gross_before"]), ("US-CO-2027.r1", 55.0))
        self.assertEqual(record["employer"]["ui_profile"]["employer_account"], "0001")


class Notifications(PayrollCase):
    def setUp(self):
        super().setUp()
        from rootedops_payroll.api import notifications as api
        from rootedops_payroll.services import notifications

        self.api = api
        self.service = notifications

    def finalized(self, enabled=True, encrypt=False):
        fixtures.email_setup(enabled, encrypt)
        firm, people, entry = scenario()
        finalize(entry)
        return firm, slips(entry)[0].name, entry

    def status(self, name):
        return frappe.db.get_value(self.service.NOTIFICATION, name, "status")

    def queued(self, name):
        return frappe.get_all("Email Queue", filters={"reference_doctype": "Salary Slip", "reference_name": name},
                              pluck="name")

    def attachment(self, name):
        raw = frappe.db.get_value("Email Queue", self.queued(name)[0], "message")
        for part in email.message_from_string(raw).walk():
            if (part.get_filename() or "").endswith(".pdf"):
                return part.get_payload(decode=True)
        self.fail("The queued message has no PDF attachment")

    def financial_state(self, firm, name):
        return (snapshot(name), sorted((doc.name, str(doc.modified)) for rows in journals(firm).values() for doc in rows))

    def test_pay10_pdf_failure_is_recorded_and_retryable(self):
        firm, name, _entry = self.finalized()
        before = self.financial_state(firm, name)
        with patch.object(frappe, "attach_print", side_effect=RuntimeError("synthetic renderer failure")):
            self.service.process_notification(name)
        self.assertEqual(self.status(name), "Failed")
        self.assertIn("synthetic renderer failure",
                      frappe.db.get_value(self.service.NOTIFICATION, name, "last_error"))
        self.assertEqual(self.queued(name), [])
        request(self.api.retry_notification, name)
        self.service.process_notification(name)
        self.assertEqual(self.status(name), "Queued for Delivery")
        self.assertEqual(len(self.queued(name)), 1)
        self.assertEqual(self.financial_state(firm, name), before)

    def test_pay11_pay24_delivery_failure_retries_the_same_message(self):
        firm, name, _entry = self.finalized()
        self.service.process_notification(name)
        before = self.financial_state(firm, name)
        queue = self.queued(name)
        frappe.db.set_value("Email Queue", queue[0], "status", "Error")
        frappe.db.commit()
        self.assertEqual(request(self.api.retry_notification, name)["action"], "requeued_email")
        self.assertEqual(self.queued(name), queue)
        self.assertEqual(frappe.db.get_value("Email Queue", queue[0], "status"), "Not Sent")
        with self.assertRaises(frappe.ValidationError):
            request(self.api.retry_notification, name)
        self.assertEqual(self.financial_state(firm, name), before)

    def test_pay14_repeated_requests_and_jobs_send_once(self):
        _firm, name, _entry = self.finalized()
        slip = frappe.get_doc("Salary Slip", name)
        request(self.service.request_salary_slip_notification, slip)
        request(self.service.request_salary_slip_notification, slip)
        self.assertEqual(frappe.db.count(self.service.NOTIFICATION, {"salary_slip": name}), 1)
        self.service.process_notification(name)
        self.service.process_notification(name)
        self.assertEqual(len(self.queued(name)), 1)

    def test_pay15_disabled_email_requests_nothing(self):
        _firm, name, _entry = self.finalized(enabled=False)
        self.assertIsNone(self.status(name))
        self.assertEqual(self.queued(name), [])

    def test_pay16_enabled_email_is_requested_then_rendered_later(self):
        _firm, name, _entry = self.finalized()
        self.assertEqual((self.status(name), self.queued(name)), ("Requested", []))
        self.service.process_notification(name)
        self.assertEqual(self.status(name), "Queued for Delivery")
        self.assertTrue(self.attachment(name).startswith(b"%PDF"))

    def test_pay17_password_protected_pdf(self):
        _firm, name, _entry = self.finalized(encrypt=True)
        self.service.process_notification(name)
        self.assertEqual(self.status(name), "Queued for Delivery",
                         frappe.db.get_value(self.service.NOTIFICATION, name, "last_error"))
        self.assertIn(b"/Encrypt", self.attachment(name))

    def test_cancelled_slip_is_not_sent(self):
        fixtures.email_setup(True)
        _firm, _people, entry = scenario()
        name = slips(entry)[0].name
        request(actions.submit_draft_salary_slips, entry)
        frappe.get_doc("Salary Slip", name).cancel()
        frappe.db.commit()
        self.service.process_notification(name)
        self.assertEqual((self.status(name), self.queued(name)), ("Skipped", []))

    def test_backfill_previews_then_sends_only_the_selection(self):
        firm, name, _entry = self.finalized(enabled=False)
        before = self.financial_state(firm, name)
        window = (fixtures.WEEK[0], fixtures.WEEK[1])
        preview = self.api.preview_missed_notifications(*window, company=firm.name)
        self.assertEqual([row["salary_slip"] for row in preview["salary_slips"]], [name])
        request(self.api.backfill_notifications, *window, [name], firm.name)
        self.assertIsNone(self.status(name))
        request(self.api.backfill_notifications, *window, [name], firm.name, 0)
        self.service.process_notification(name)
        self.assertEqual(self.status(name), "Queued for Delivery")
        self.assertEqual(self.api.preview_missed_notifications(*window, company=firm.name)["count"], 0)
        self.assertEqual(self.financial_state(firm, name), before)

    def test_sweep_surfaces_a_dead_job_without_resending(self):
        _firm, name, _entry = self.finalized()
        frappe.db.set_value(self.service.NOTIFICATION, name,
                            {"status": "Processing", "processed_on": "2026-01-01 00:00:00"})
        frappe.db.commit()
        self.service.sweep_notifications()
        self.assertEqual((self.status(name), self.queued(name)), ("Unknown", []))


def seed_incident():
    """The incident state, created by the earlier release before an upgrade."""
    fixtures.email_setup(False)
    firm, people, entry = scenario((False, True))
    first = next(row for row in slips(entry) if row.employee == people[0])
    request(engine.submit_custom_salary_slip, first.name)
    frappe.db.set_default("payroll_acceptance_incident", f"{entry}|{first.name}|{firm.name}")
    frappe.db.commit()


class Upgraded(PayrollCase):
    def test_pay22_restored_and_upgraded_incident_resumes(self):
        marker = frappe.db.get_default("payroll_acceptance_incident")
        if not marker:
            self.skipTest("This site was not restored from the earlier release.")
        entry, submitted, company = marker.split("|")
        firm = frappe._dict(name=company)
        for label, field in (("wages", "Wages"), ("payable", "RO Payroll Payable"),
                             ("tax_payable", "Payroll Tax Payable"), ("checking", "Synthetic Checking"),
                             ("reserve", "Synthetic Withholding Savings")):
            firm[label] = frappe.db.get_value("Account", {"company": company, "account_name": field})
        before = snapshot(submitted)
        # The draft was calculated by the earlier release; record when it is being paid.
        frappe.db.set_value("Payroll Entry", entry, "rootedops_payment_date", fixtures.WEEK[1])
        frappe.db.commit()
        result = finalize(entry)
        self.assertEqual(result["slips"]["already_submitted_salary_slip_names"], [submitted])
        self.assertEqual(snapshot(submitted), before)
        self.assert_positive_week(firm)


def main(site, *filters):
    frappe.init(site=site)
    frappe.connect()
    frappe.set_user("Administrator")
    fixtures.require_disposable_site()
    if filters == ("seed-baseline",):
        seed_baseline()
        frappe.destroy()
        return 0
    if filters == ("seed-incident",):
        seed_incident()
        return 0
    if filters[:1] == ("seed-browser",):
        from rootedops_payroll.tests.acceptance.browser_seed import seed

        seed(*filters[1:])
        return 0
    loader = unittest.TestLoader()
    loader.testNamePatterns = [f"*{value}*" for value in filters] or None
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    outcome = unittest.TextTestRunner(verbosity=2).run(suite)
    for test, trace in outcome.failures + outcome.errors:
        tail = trace[-1500:].replace("%", "%25").replace("\n", "%0A")
        print(f"::error title={test.id().split('.')[-1]}::{tail}")
    if not outcome.wasSuccessful():
        frappe.db.rollback()
        # Synthetic data only: show what Frappe logged without raising.
        for row in frappe.get_all("Error Log", fields=["method", "error"], order_by="creation desc", limit=5):
            print(f"ERROR LOG {row.method}: {(row.error or '')[-900:]}")
    frappe.destroy()
    return 0 if outcome.wasSuccessful() and outcome.testsRun else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
