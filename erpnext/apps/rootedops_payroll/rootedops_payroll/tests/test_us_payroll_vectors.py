"""RootedOps against the implementation-neutral expected amounts in data/us_payroll_vectors.json.

scripts/payroll_upstream_evaluation.py applies the same file to another project's source (RootedOps #386).
"""

import json
import unittest
from pathlib import Path

from rootedops_payroll.services.nacha_file import _text_field
from rootedops_payroll.tax import calc, rules

VECTORS = json.loads((Path(__file__).parent / "data" / "us_payroll_vectors.json").read_text())
STATUS = {"joint": "married_filing_jointly", "single": "single_or_married_filing_separately",
          "head": "head_of_household"}
W4 = {"step2": "step2_checked", "step3": "step3_annual_credits", "step4a": "step4a_other_income",
      "step4b": "step4b_deductions", "step4c": "step4c_extra_withholding"}


class Vectors(unittest.TestCase):
    def test_federal_withholding(self):
        for case in VECTORS["federal_withholding"]:
            with self.subTest(case["id"]):
                year = rules.rules_for(case["paid"])
                method = year["federal_withholding"]["method"].split("_")[0]
                arguments = (year, case["gross"], case["periods"], STATUS[case["status"]],
                             {W4[key]: value for key, value in case["w4"].items()})
                if case[method] is None:  # not covered by this method's tables
                    with self.assertRaises(rules.RulesError):
                        calc.federal_withholding(*arguments)
                else:
                    self.assertEqual(calc.federal_withholding(*arguments)["withholding"], case[method])

    def test_contributions(self):
        for name in ("social_security_employee", "medicare_employee"):
            function = {"social_security_employee": calc.social_security, "medicare_employee": calc.medicare_employee}[name]
            for case in VECTORS[name]:
                with self.subTest(f"{name} {case['id']}"):
                    self.assertEqual(function(rules.rules_for(case["paid"]), case["gross"], case["ytd"]), case["expected"])

    def test_unsupported_payment_dates_are_refused(self):
        for day in VECTORS["must_refuse_payment_dates"]:
            with self.subTest(day), self.assertRaises(rules.RulesError):
                rules.rules_for(day)

    def test_receiver_names(self):
        for case in VECTORS["nacha_receiver_names"]:
            with self.subTest(case["name"]):
                self.assertEqual(_text_field(case["name"], 22), case["field"])


if __name__ == "__main__":
    unittest.main()
