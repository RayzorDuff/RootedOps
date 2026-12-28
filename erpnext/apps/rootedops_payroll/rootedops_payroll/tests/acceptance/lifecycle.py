"""Payroll lifecycle acceptance against real Frappe, ERPNext and HRMS.

    cd sites && ../env/bin/python -m rootedops_payroll.tests.acceptance.lifecycle SITE [name filter ...]

The module name deliberately does not start with ``test_``: it commits, so it
runs only on a disposable site. ``Regression`` uses only interfaces that exist
before the fix, so CI can show that it fails there.
"""

import email
import sys
import unittest
from unittest.mock import patch

import frappe

from rootedops_payroll.api import payroll_entry_actions as actions
from rootedops_payroll.services import payroll_engine as engine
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
        for period in (("2026-12-21", "2026-12-27"), ("2026-12-28", "2027-01-03"), ("2027-01-04", "2027-01-10")):
            fixtures.work(person, period[0], "21:00:00", "07:00:00",
                          end_day=str(frappe.utils.add_days(period[0], 1)))
            expected = engine.hybrid_overnight_summary(person, period[0], period[1], fixtures.HOURLY_RATE, 100.0)
            entry = fixtures.payroll_entry(firm, [person], period)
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
        self.assertEqual(engine.ytd_gross_before_period(person, "2026-12-28", end_date="2027-01-03"), 0)
        self.assertEqual(engine.ytd_gross_before_period(person, "2027-01-04", end_date="2027-01-10"), first.gross_pay)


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
        result = finalize(entry)
        self.assertEqual(result["slips"]["already_submitted_salary_slip_names"], [submitted])
        self.assertEqual(snapshot(submitted), before)
        self.assert_positive_week(firm)


def main(site, *filters):
    frappe.init(site=site)
    frappe.connect()
    frappe.set_user("Administrator")
    fixtures.require_disposable_site()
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
