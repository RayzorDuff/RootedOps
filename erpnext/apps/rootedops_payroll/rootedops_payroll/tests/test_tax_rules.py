"""Statutory rules and calculations, without a site.

Expected amounts are worked by hand from IRS Publication 15-T (Worksheet 1A for
2027, the weekly percentage tables for 2026) and Colorado DR 1098.
"""

import ast
import builtins
import symtable
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from rootedops_payroll.tax import calc, rules

R2026 = rules.rules_for("2026-12-28")
R2027 = rules.rules_for("2027-01-04")
SINGLE, JOINT, HEAD = rules.FILING_STATUSES[1], rules.FILING_STATUSES[0], rules.FILING_STATUSES[2]


def federal(r, gross, periods=52, status=SINGLE, **certificate):
    return calc.federal_withholding(r, gross, periods, status, certificate)["withholding"]


def colorado(r, gross, periods=52, status=SINGLE, **certificate):
    return calc.colorado_withholding(r, gross, periods, status, certificate)["withholding"]


class Selection(unittest.TestCase):
    def test_the_payment_date_selects_the_year(self):
        self.assertEqual(rules.rule_id(rules.rules_for("2026-12-31")), "US-CO-2026.r1")
        self.assertEqual(rules.rule_id(rules.rules_for("2027-01-01")), "US-CO-2027.r1")

    def test_unsupported_years_are_refused(self):
        for day in ("2025-12-31", "2028-01-07", "2029-01-05", None):
            with self.assertRaises(rules.RulesError):
                rules.rules_for(day)


class Federal(unittest.TestCase):
    def test_2027_automated_worksheet(self):
        # 52000 - 8600 = 43400; 1280 + 22600 * 12% = 3992; / 52
        self.assertEqual(federal(R2027, 1000), 76.77)
        # Step 2 box: 78000; 5987 + 9375 * 22% = 8049.50; / 52
        self.assertEqual(federal(R2027, 1500, status=JOINT, step2_checked=1), 154.80)
        # Biweekly: 104000 + 5200 - 2600 - 8600 = 98000; 5987 + 37975 * 22%; / 26
        self.assertEqual(federal(R2027, 4000, 26, step4a_other_income=5200, step4b_deductions=2600), 551.60)

    def test_2027_credits_and_extra_withholding(self):
        # Head of household: 33000; 16675 * 10% = 1667.50; / 52 = 32.07, below 2200 / 52
        self.assertEqual(federal(R2027, 800, status=HEAD, step3_annual_credits=2200), 0.0)
        self.assertEqual(federal(R2027, 800, status=HEAD, step3_annual_credits=2200, step4c_extra_withholding=25), 25.0)
        self.assertEqual(federal(R2027, 100), 0.0)

    def test_2026_amounts_are_unchanged(self):
        # 23.80 + (1000 - 548) * 12%
        self.assertEqual(federal(R2026, 1000), 78.04)
        with self.assertRaises(rules.RulesError):
            federal(R2026, 1000, 26)


class Colorado(unittest.TestCase):
    def test_every_2027_bracket_boundary(self):
        expected = {
            25000: 925.00, 25000.50: 925.02, 25001: 925.00,
            100000: 4074.96, 100001: 4075.00,
            500000: 21674.96, 500001: 21675.00,
            750000: 40174.93, 750001: 40175.00,
            1000000: 59924.92, 1000001: 59925.00, 1100001: 68325.00,
        }
        for taxable, tax in expected.items():
            with self.subTest(taxable=taxable):
                self.assertEqual(colorado(R2027, taxable, 1, line2_override=1, line2=0), tax)

    def test_default_subtraction_by_filing_status(self):
        # 52000 less 5500, 8500 or 11000, then the second bracket
        self.assertEqual(colorado(R2027, 1000), 35.15)
        self.assertEqual(colorado(R2027, 1000, status=HEAD), 32.73)
        self.assertEqual(colorado(R2027, 1000, status=JOINT), 30.71)

    def test_an_explicit_zero_override_is_kept(self):
        self.assertEqual(colorado(R2027, 1000, line2_override=1, line2=0), 39.60)

    def test_line_three_keeps_the_meaning_of_its_form_year(self):
        # A 2022-2026 certificate: line 3 is extra withholding.
        self.assertEqual(colorado(R2027, 1000, line3_additional=10, line3_credit=520), 45.15)
        # A 2027 certificate: line 3 is an annual credit, line 4 is extra.
        new = dict(form_year=2027, line3_additional=10, line3_credit=520, line4_additional=10)
        self.assertEqual(colorado(R2027, 1000, **new), 35.15)

    def test_2026_amounts_are_unchanged(self):
        self.assertEqual(colorado(R2026, 1000), 39.35)


class Contributions(unittest.TestCase):
    def test_social_security_limit_and_reset(self):
        for ytd, expected in ((0, 62.00), (192000, 18.60), (192300, 0.0), (200000, 0.0)):
            self.assertEqual(calc.social_security(R2027, 1000, ytd), expected)
        self.assertEqual(calc.social_security(R2026, 1000, 184000), 31.00)

    def test_additional_medicare_is_employee_only(self):
        self.assertEqual(calc.medicare_employee(R2027, 1000, 198000), 14.50)
        self.assertEqual(calc.medicare_employee(R2027, 1000, 199500), 19.00)
        self.assertEqual(calc.medicare_employee(R2027, 1000, 250000), 23.50)
        self.assertEqual(calc.medicare_employer(R2027, 1000), 14.50)

    def test_annual_wage_caps(self):
        self.assertEqual(calc.futa(R2027, 1000, 6500), 3.00)
        for year, base in ((R2026, 30600), (R2027, 32100)):
            limit = year["colorado_ui"]["wage_base"]
            self.assertEqual(float(limit), base)
            self.assertEqual(calc.capped_wages(1000, base - 400, limit), 400.0)
            self.assertEqual(calc.capped_wages(1000, base, limit), 0.0)
        self.assertEqual(calc.capped_wages(1000, 192000, R2027["colorado_famli"]["wage_base"]), 300.0)


class Rollover(unittest.TestCase):
    """A later year is data only. The 2028 values here are SYNTHETIC test values, not published rates."""

    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.directory)
        for name in ("us-co-2026.r1.json", "us-co-2027.r1.json"):
            shutil.copy(rules.DATA_DIRECTORY / name, self.directory / name)

    def install(self, status, revision=1, wage_base="999000"):
        data = json.loads((rules.DATA_DIRECTORY / "us-co-2027.r1.json").read_text())
        data.update(tax_year=2028, revision=revision, status=status,
                    effective_from="2028-01-01", effective_to="2028-12-31", notes="SYNTHETIC TEST DATA")
        data["social_security"]["wage_base"] = wage_base
        (self.directory / f"us-co-2028.r{revision}.json").write_text(json.dumps(data))

    def test_unapproved_rules_do_not_pay_anyone(self):
        for status in ("draft", "synthetic"):
            self.install(status)
            with self.assertRaises(rules.RulesError):
                rules.rules_for("2028-01-07", self.directory)

    def test_a_new_year_needs_no_code_change_and_stays_in_its_year(self):
        self.install("synthetic")
        new = rules.rules_for("2028-01-07", self.directory, allow_synthetic=True)
        self.assertEqual(calc.social_security(new, 1000, 500000), 62.00)
        old = rules.rules_for("2027-12-31", self.directory, allow_synthetic=True)
        self.assertEqual(old["sha256"], R2027["sha256"])
        self.assertEqual(calc.social_security(old, 1000, 500000), 0.0)

    def test_a_correction_supersedes_without_erasing(self):
        self.install("approved", 1, "200000")
        self.install("approved", 2, "201000")
        self.assertEqual(rules.rules_for("2028-02-01", self.directory)["revision"], 2)
        self.assertEqual([item["revision"] for item in rules.load_all(self.directory)[2028]], [1, 2])

    def test_inconsistent_definitions_are_rejected(self):
        self.install("approved")
        path = self.directory / "us-co-2028.r1.json"
        data = json.loads(path.read_text())
        data["effective_from"] = "2027-12-01"
        path.write_text(json.dumps(data))
        with self.assertRaises(rules.RulesError):
            rules.load_all(self.directory)


class UnemploymentRate(unittest.TestCase):
    """Synthetic rate components."""

    COMPONENTS = {"ui_base_rate": 2.13, "ui_employment_support_rate": 0.1,
                  "ui_benefit_recovery_rate": 0.05, "ui_program_support_rate": 0.2,
                  "ui_workforce_development_rate": 0.15, "ui_solvency_surcharge_rate": 0}

    def test_components_must_equal_the_total(self):
        self.assertIsNone(calc.ui_component_problem(2.63, self.COMPONENTS))
        self.assertIsNone(calc.ui_component_problem(2.63, {}))
        self.assertIn("2.6300", calc.ui_component_problem(2.5, self.COMPONENTS))

    def test_quarter_rounding_is_reported(self):
        # 13 payments of 55.00: each 1.4465 -> 1.45 (18.85); 715.00 once -> 18.80.
        result = calc.ui_premium_reconciliation(2.63, self.COMPONENTS, 715.0, 13 * 1.45)
        self.assertEqual(result["premium_on_quarter_total"], 18.80)
        self.assertEqual(result["rounding_difference"], -0.05)
        self.assertEqual(result["components"]["ui_base_rate"], 15.23)


class Imports(unittest.TestCase):
    def test_every_name_imported_from_this_app_exists(self):
        """Also covers report modules that only Frappe imports."""
        app = Path(__file__).resolve().parents[2]

        def defined(path):
            names = set()
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    names.add(node.name)
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    names.add(node.id)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
            return names

        for path in app.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if not (isinstance(node, ast.ImportFrom) and (node.module or "").startswith("rootedops_payroll")):
                    continue
                base = app.joinpath(*node.module.split("."))
                module = base.with_suffix(".py") if base.with_suffix(".py").exists() else base / "__init__.py"
                for alias in node.names:
                    if (base / f"{alias.name}.py").exists() or (base / alias.name).is_dir():
                        continue
                    with self.subTest(file=str(path.relative_to(app)), name=alias.name):
                        self.assertIn(alias.name, defined(module))

    def test_no_name_is_used_without_being_defined(self):
        """Frappe-only modules are never imported here, so look for stale names statically."""
        app = Path(__file__).resolve().parents[1]
        # Present before this check existed; not part of payroll.
        known = {("plaid_history.py", "PlaidAPIError")}

        for path in app.rglob("*.py"):
            top = symtable.symtable(path.read_text(), str(path), "exec")
            defined = {s.get_name() for s in top.get_symbols()
                       if s.is_assigned() or s.is_imported() or s.is_namespace()}
            tables = [top]
            while tables:
                table = tables.pop()
                tables.extend(table.get_children())
                for symbol in table.get_symbols():
                    name = symbol.get_name()
                    if (symbol.is_referenced() and (symbol.is_global() or table is top) and name not in defined
                            and not hasattr(builtins, name) and not name.startswith("__")
                            and (path.name, name) not in known):
                        self.fail(f"{path.relative_to(app)}: {table.get_name()} uses undefined {name}")


if __name__ == "__main__":
    unittest.main()
