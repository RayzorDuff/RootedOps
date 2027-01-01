#!/usr/bin/env python3
"""Run Bizmap US Payroll's own functions against our expected amounts (RootedOps #386).

    python3 -I scripts/payroll_upstream_evaluation.py CHECKOUT

CHECKOUT is a clone of https://github.com/Bizmap-Technologies-Pvt-Ltd/US-Payroll. Its unmodified files are
executed with a small in-memory stand-in for Frappe: no site, database, network or real data. This shows what
the calculation code returns; it does not show installation, permissions, native lifecycle or accounting.
Review the checkout first: its code runs with your privileges. The exit status is 0 whatever it finds.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import runpy
import sys
import types

VECTORS = Path(__file__).resolve().parents[1] / (
    "erpnext/apps/rootedops_payroll/rootedops_payroll/tests/data/us_payroll_vectors.json")
SLABS = {("single", False): "Single or Married Filing Separately", ("joint", False): "Married Filing Jointly",
         ("head", False): "Head of Household",
         ("single", True): "Single or Married filing separately with Form W-4",
         ("joint", True): "Married filing jointly with Form W-4", ("head", True): "Head of Household with Form W4"}
# The formula of the Social Security component the app installs, restated here rather than evaluated as text.
SHIPPED_FORMULA = "(custom_taxable_wages+(gross_pay*0.06))*0.062"


class Row(dict):
    """A document or child row: attribute and key access, None when absent."""
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__

    def append(self, table, row):
        self.setdefault(table, []).append(Row(row))

    def insert(self, **_):
        return self

    submit = save = insert


class Refused(Exception):
    pass


class Site:
    """What the evaluated functions read, held in memory."""

    def __init__(self):
        self.docs, self.values, self.sql_rows, self.sql_seen, self.created = {}, {}, [], [], []

    def get_doc(self, doctype, name=None):
        if isinstance(doctype, dict):
            doc = Row(doctype)
            self.created.append(doc)
            return doc
        return self.docs.get((doctype, name)) or self.docs[(doctype, None)]

    def get_value(self, doctype, _filters=None, field="name", **_):
        return self.values.get((doctype, field), "SYNTHETIC")

    def sql(self, query, *_args, **_kwargs):
        self.sql_seen.append(query)
        return self.sql_rows


def install_stand_in(site: Site) -> None:
    def module(name, **attributes):
        found = sys.modules.setdefault(name, types.ModuleType(name))
        found.__dict__.update(attributes)
        return found

    def throw(message, *_args, **_kwargs):
        raise Refused(str(message))

    def as_date(value=None):
        if isinstance(value, datetime):
            return value.date()
        return value if isinstance(value, date) else date.fromisoformat(str(value or date.today())[:10])

    def flt(value, precision=None):
        number = float(value or 0)
        return number if precision is None else round(number, precision)

    database = types.SimpleNamespace(get_value=site.get_value, sql=site.sql, commit=lambda: None,
                                     exists=lambda *_a, **_k: False)
    module("frappe", _=lambda text: text, throw=throw, get_doc=site.get_doc, get_single=site.get_doc,
           get_value=site.get_value, db=database, msgprint=lambda *_: None, PermissionError=PermissionError,
           whitelist=lambda *_a, **_k: (lambda function: function), generate_hash=lambda **_: "synthetic",
           has_permission=lambda *_a, **_k: True, session=types.SimpleNamespace(user="synthetic"),
           get_all=lambda *_a, **_k: ["Synthetic Role"])
    module("frappe.utils", flt=flt, getdate=as_date, get_url=lambda *_: "", now_datetime=datetime.now)
    module("frappe.model")
    module("frappe.model.document", Document=object)
    for name in ("erpnext", "erpnext.accounts", "hrms", "hrms.payroll", "hrms.payroll.doctype",
                 "hrms.payroll.doctype.salary_slip"):
        module(name)
    module("erpnext.accounts.utils", get_fiscal_year=lambda day, **_: ("", date(as_date(day).year, 1, 1), None))
    module("hrms.payroll.doctype.salary_slip.salary_slip", _safe_eval=None)
    module("hrms.payroll.utils", sanitize_expression=None)


def line(check, case, expected, actual):
    verdict = "same" if actual == expected else "DIFFERENT"
    print(f"{verdict:10}{check:26}{case:28}expected {expected!s:>18}  returned {actual}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("checkout", type=Path)
    root = parser.parse_args().checkout.resolve()
    if not (root / "us_payroll/override/salary_slip.py").is_file():
        parser.error("not a US-Payroll checkout")
    vectors = json.loads(VECTORS.read_text())
    site = Site()
    install_stand_in(site)
    sys.path.insert(0, str(root))

    from us_payroll.custom_script import salary_slip as script
    from us_payroll.override.salary_slip import SalarySlipMixin

    setup = runpy.run_path(str(root / "us_payroll/custom_script/setup_wizard/setup_wizard.py"))
    setup["create_income_tax_slabs"]()
    slabs = {doc.name: doc for doc in site.created}
    components = json.loads((root / "us_payroll/payroll/data/salary_components.json").read_text())
    formula = next(c["formula"] for c in components if c["name"] == "Social Security Tax - Employee")

    class Slip(Row, SalarySlipMixin):
        __getattr__ = dict.get

        def get_insurance_flags_from_assignment(self, *_):
            return {}

    def slip(case, ytd=0):
        site.docs.update({
            ("Client Setup", None): Row(total_weeks_of_the_year=case.get("periods", 52),
                                        # One undated setting; assume the operator retyped it for the year.
                                        social_security_wage_base=192300 if case["paid"][:4] == "2027" else 184500,
                                        additional_medicare_tax_threshold=200000),
            ("Salary Component", None): Row(custom_is_this_fit_component=1),
            ("Salary Structure", None): Row(deductions=[Row(salary_component="FIT")]),
        })
        site.sql_rows = [Row(ss_ytd=ytd, mc_ytd=ytd)]
        return Slip(employee="SYN-1", company="Synthetic", posting_date=case["paid"], gross_pay=case["gross"],
                    earnings=[Row(is_tax_applicable=1, amount=case["gross"])],
                    deductions=[Row(salary_component="FIT", amount=0)], total_deduction=0)

    for case in vectors["federal_withholding"]:
        w4 = case["w4"]
        doc = slip(case)
        slab = slabs[SLABS[case["status"], bool(w4.get("step2"))]]
        site.docs["Salary Structure Assignment", None] = Row(income_tax_slab=slab.name,
                                                             custom_employee_insurance_deduction=[])
        site.docs["Income Tax Slab", None] = slab
        # Step 3 is the only W-4 amount the app stores; it has no field for 4(a), 4(b) or 4(c).
        site.values["Employee", "custom_total_credit"] = w4.get("step3", 0)
        doc.set_standard_deduction()
        doc.salary_calculations_for_fit()
        script.tax_calulations_for_fit(doc)
        line("federal withholding", case["id"], case["annual"], round(doc.deductions[0].amount, 2))

    for case in vectors["social_security_employee"]:
        doc = slip(case, case["ytd"])
        doc.update(custom_standard_deduction=8600)
        doc.salary_calculations_for_fit()
        shipped = (round((doc.custom_taxable_wages + doc.gross_pay * 0.06) * 0.062, 2)
                   if formula == SHIPPED_FORMULA else f"formula changed: {formula}")
        line("social security, shipped", case["id"], case["expected"], shipped)
        line("  from its capped wages", case["id"], case["expected"], round(doc.custom_ss_taxable_wages * 0.062, 2))

    for day in vectors["must_refuse_payment_dates"]:
        doc = slip({"paid": day, "gross": 1000})
        doc.update(custom_standard_deduction=8600)
        try:
            doc.salary_calculations_for_fit()
            result = "calculated"
        except Refused:
            result = "refused"
        line("unsupported year", day, "refused", result)

    from us_payroll.us_payroll.doctype.form_941_details.form_941_details import calculate_totals

    site.sql_rows = [Row(gross_pay=10000, taxable_wages=10000, ss_taxable_wages=10000, mc_taxable_wages=10000)]
    form = calculate_totals(json.dumps(dict(year=2026, year_start_date="2026-01-01", year_end_date="2026-12-31",
                                            january_february_march=1)))
    line("941 line 5a wages", "10000 of wages", 10000.0, round(form["taxable_wages"], 2))
    line("941 line 5a tax", "10000 of wages", 1240.0, round(form["social_security_wages_amt"], 2))

    from us_payroll.us_payroll.page.ach_report.ach_report import generate_ach_file

    site.docs["ACH Report Details", None] = Row(
        bank_routing_no="021000021", bank_account_no="1234567890", bank_name="SYNTHETIC BANK",
        company_id="1234567890", company_name="SYNTHETIC COMPANY")
    base = Row(net_pay=100.10, custom_type_of_account="Checking", bank_ac_no="000111",
               custom_routing_number="021000021")
    site.sql_rows = [Row(base, employee_name=case["name"]) for case in vectors["nacha_receiver_names"]]
    site.sql_rows.append(Row(base, employee_name="No Account", bank_ac_no=None))
    generate_ach_file("SYN-PAYROLL")
    lines = site.created[-1].content.splitlines()
    entries = [text for text in lines if text[0] == "6"]
    line("ACH record length", "every record", [94], sorted({len(text) for text in lines}))
    for case, text in zip(vectors["nacha_receiver_names"], entries):
        line("ACH receiver name", case["name"], case["field"].rstrip(), text[54:76].rstrip())
    line("ACH missing account", "4 people, 1 without", "refused", f"file with {len(entries)} entries")
    line("ACH slip query", "submitted slips only", True, "docstatus" in site.sql_seen[-1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
