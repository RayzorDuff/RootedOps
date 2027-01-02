"""Colorado wage files: what they contain, where they may be written and what they never print. Synthetic people only."""
import csv
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from rootedops_payroll.services import co_famli_wage_export as famli
from rootedops_payroll.services import co_ui_wage_export as ui

COMPANY = "Example Employer LLC"
# Two numbers withdrawn after appearing in advertising. They pass the FAMLI format check and belong to nobody.
SSN = {"EMP-1": "219-09-9999", "EMP-2": "078051120"}


class Row(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


class Refused(Exception):
    pass


def slip(name, employee, paid_on, gross, subject=None):
    return Row(name=name, employee=employee, employee_name=f"Person {employee}", paid_on=paid_on, posting_date=paid_on,
               start_date=paid_on.replace(day=1), end_date=paid_on.replace(day=28), gross_pay=gross,
               subject=gross if subject is None else subject)


class ExportCase(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "sites/example/public/files").mkdir(parents=True)
        (self.root / "sites/assets").mkdir()
        self.slips = [
            slip("S-1", "EMP-1", date(2026, 2, 10), 500),
            slip("S-2", "EMP-1", date(2026, 4, 10), "1000.10"),
            slip("S-3", "EMP-1", date(2026, 5, 10), "1000.15", "900.15"),
            slip("S-4", "EMP-2", date(2026, 6, 10), 200),
            slip("S-5", "EMP-3", date(2026, 1, 10), 700),  # paid only before the quarter
        ]
        self.ssn = dict(SSN)
        people = {"EMP-1": Row(first_name="Ana", middle_name="Q", last_name="Example", employee_name="Ana Q Example"),
                  "EMP-2": Row(first_name="Bo", middle_name=None, last_name="Sample", employee_name="Bo Sample")}
        address = Row(name="A", address_line1="1 Example Street", city="Example", state="CO", pincode="80000",
                      country="United States", is_primary_address=1)

        def get_value(doctype, name, field, as_dict=False):
            if doctype == "Employee":
                return people[name] if as_dict else people[name][field]
            return "12-3456789" if (doctype, field) == ("Company", "tax_id") else None

        fake = MagicMock()
        fake.throw.side_effect = Refused
        fake.local = SimpleNamespace(sites_path=str(self.root / "sites"))
        fake.get_site_path.side_effect = lambda *parts: str(self.root.joinpath("sites/example", *parts))
        fake.db.exists.side_effect = lambda doctype, name: name == COMPANY
        fake.db.get_value.side_effect = get_value
        fake.get_meta.return_value.get_field.side_effect = lambda name: Row(fieldtype="Password") if name == "ssn" else None
        fake.get_doc.side_effect = lambda doctype, name: SimpleNamespace(
            get_password=lambda field, raise_exception: self.ssn.get(name))
        fake.get_all.side_effect = lambda doctype, **kw: ["A"] if doctype == "Dynamic Link" else [address]
        self.fake = fake

        context = MagicMock()
        context.slips_paid_between.side_effect = lambda company, first, last, fields=(): [
            Row(row) for row in self.slips if first <= row.paid_on <= last]
        context.slip_employer_amounts.side_effect = lambda row, legacy_date: {"colorado_famli": {
            "taxable_wages": row.subject, "employee_withholding": "4.50", "employer_expense": "1.25"}}
        for module in (ui, famli):
            for name, value in (("frappe", fake), ("tax_context", context)):
                patcher = patch.object(module, name, value)
                patcher.start()
                self.addCleanup(patcher.stop)

    def run_export(self, module, name="wages.csv", **extra):
        """Returns (rows, result); nothing printed or returned may identify an employee."""
        path = self.root / "private" / name
        printed = io.StringIO()
        with redirect_stdout(printed), redirect_stderr(printed):
            result = module.export(COMPANY, 2026, 2, str(path), **extra)
        visible = printed.getvalue() + json.dumps(result)
        for private in ("219099999", "078051120", "219-09-9999", "Ana", "Sample"):
            self.assertNotIn(private, visible)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual([item.name for item in path.parent.iterdir()], [name])
        with open(path, newline="", encoding="utf-8") as file:
            return list(csv.DictReader(file)), result


class TestContents(ExportCase):
    def test_ui_file_totals_wages_paid_in_the_quarter(self):
        rows, result = self.run_export(ui)
        self.assertEqual([(r["employee_id"], r["ssn"], r["ui_gross_wages"]) for r in rows],
                         [("EMP-1", "219099999", "2000.25"), ("EMP-2", "078051120", "200.00")])
        self.assertEqual([rows[0][f"employment_month_{n}_review"] for n in (1, 2, 3)], ["1", "1", "0"])
        self.assertEqual((result["gross_wages_total"], result["employee_count"], result["upload_ready"]), ("2200.25", 2, False))

    def test_famli_file_separates_quarter_and_year_to_date(self):
        rows, result = self.run_export(famli, settlement_date="2026-07-01T00:00:00")
        self.assertEqual(list(rows[0]), famli.HEADERS)
        self.assertEqual(len(famli.HEADERS), 35)
        ana = rows[0]
        self.assertEqual((ana["GrossWagesThisQtr"], ana["SubjectWagesThisQtr"], ana["YearToDateWages"],
                          ana["FAMLIContributionThisQtr"]), ("2000.25", "1900.25", "2400.25", "9.00"))
        self.assertEqual((ana["FAMLIPremiumStartDate"], ana["FAMLIPremiumEndDate"]), ("2026-04-01", "2026-06-30"))
        self.assertEqual({r["DocumentCount"] for r in rows}, {"2"})
        self.assertEqual({r["TotalContributionsDue"] for r in rows}, {"17.25"})
        self.assertEqual((result["remittance_due"], result["payment_total"]), ("17.25", "0.00"))

    def test_famli_payment_is_nothing_or_the_exact_amount(self):
        self.assertEqual(self.run_export(famli, payment_amount_total="17.25")[1]["payment_total"], "17.25")
        for wrong in ("17.24", "-1"):
            with self.subTest(payment=wrong), self.assertRaises(Refused):
                famli.export(COMPANY, 2026, 2, str(self.root / "private/other.csv"), payment_amount_total=wrong)

    def test_both_files_start_from_the_same_wages(self):
        rows, _ = self.run_export(ui, "ui.csv")
        (self.root / "private/ui.csv").unlink()
        other, _ = self.run_export(famli, "famli.csv")
        self.assertEqual([r["ui_gross_wages"] for r in rows], [r["GrossWagesThisQtr"] for r in other])


class TestRefusals(ExportCase):
    def refused(self, path=None, company=COMPANY, year=2026, quarter=2, modules=(ui, famli)):
        for module in modules:
            with self.subTest(module=module.__name__):
                target = path or str(self.root / "private/wages.csv")
                with self.assertRaises(Refused) as caught:
                    module.export(company, year, quarter, target)
                for number in ("219099999", "078051120", "219-09-9999"):
                    self.assertNotIn(number, str(caught.exception))
        self.assertEqual([p for p in self.root.rglob("*") if p.is_file() and p.name != "earlier.csv"], [])

    def test_unknown_company_period_or_empty_quarter(self):
        self.refused(company="Other")
        self.refused(quarter=5)
        self.refused(year=1999)
        self.refused(quarter=4)

    def test_a_missing_number_names_the_employee_and_leaves_no_file(self):
        self.ssn["EMP-2"] = None
        self.refused()

    def test_famli_refuses_a_number_that_cannot_be_real(self):
        for number in ("000121234", "666121234", "900121234", "123001234", "123120000"):
            self.ssn["EMP-2"] = number
            self.refused(modules=(famli,))

    def test_published_folders_are_refused_even_through_a_link(self):
        os.symlink(self.root / "sites/example/public", self.root / "looks-private")
        for folder in ("sites/example/public/files", "sites/example/public/new", "sites/assets", "looks-private/files"):
            with self.subTest(folder=folder):
                self.refused(str(self.root / folder / "wages.csv"))
        self.assertFalse((self.root / "sites/example/public/new").exists())

    def test_app_folders_linked_into_assets_are_refused(self):
        """sites/assets/<app> is a link on a bench; the file would be served although its path is elsewhere."""
        public = self.root / "apps/frappe/frappe/public"
        public.mkdir(parents=True)
        elsewhere = self.root / "linked-elsewhere"
        elsewhere.mkdir()
        os.symlink(public, self.root / "sites/assets/frappe")
        os.symlink(elsewhere, self.root / "sites/assets/other")
        for folder in ("sites/assets/frappe", "apps/frappe/frappe/public/new", "linked-elsewhere"):
            with self.subTest(folder=folder):
                self.refused(str(self.root / folder / "wages.csv"))
        self.assertFalse((public / "new").exists())

    def test_relative_paths_and_existing_files_are_refused(self):
        self.refused("wages.csv")
        (self.root / "private").mkdir()
        earlier = self.root / "private/earlier.csv"
        earlier.write_text("earlier")
        self.refused(str(earlier))
        self.assertEqual(earlier.read_text(), "earlier")
        link = self.root / "private/link.csv"
        os.symlink(self.root / "nowhere", link)
        self.refused(str(link))

    def test_a_failed_write_leaves_nothing(self):
        for module in (ui, famli):
            with self.subTest(module=module.__name__), patch.object(module.os, "replace", side_effect=OSError("disk")):
                with self.assertRaises(OSError):
                    module.export(COMPANY, 2026, 2, str(self.root / "private/wages.csv"))
            self.assertEqual(list((self.root / "private").iterdir()), [])


class TestNotRemote(TestCase):
    def test_exports_cannot_be_called_over_http(self):
        for function in (ui.export, famli.export):
            self.assertNotIn(function, frappe.whitelisted)
