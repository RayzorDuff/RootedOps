"""W-2 box amounts, without a site. Expected amounts are worked by hand."""

import unittest
from decimal import Decimal as D

from rootedops_payroll.services.w2_boxes import employee_boxes, famli_premiums_due
from rootedops_payroll.tax import rules

R2026 = rules.rules_for("2026-12-31")


def slip(gross, federal=0, ss=None, medicare=None, colorado=0, famli=0, not_withheld=0, earnings=None, other=()):
    return {
        "gross_pay": gross, "famli_not_withheld": not_withheld, "paid_on": "2026-03-06",
        "earnings": earnings or [("Hourly Wage", gross)],
        "deductions": [
            ("Federal Withholding", federal), ("Social Security", round(gross * 0.062, 2) if ss is None else ss),
            ("Medicare", round(gross * 0.0145, 2) if medicare is None else medicare),
            ("Colorado Withholding", colorado), ("Colorado FAMLI", famli), *other],
    }


class Boxes(unittest.TestCase):
    def test_ordinary_year(self):
        boxes, problems = employee_boxes(R2026, [slip(1000, 78.04, colorado=39.0, famli=4.4)] * 2)
        self.assertEqual(problems, [])
        self.assertEqual(boxes, {
            "box_1": D("2000.00"), "box_2": D("156.08"), "box_3": D("2000.00"), "box_4": D("124.00"),
            "box_5": D("2000.00"), "box_6": D("29.00"), "box_16": D("2000.00"), "box_17": D("78.00"),
            "famli_withheld": D("8.80"), "famli_not_withheld": D("0.00")})

    def test_social_security_stops_at_the_wage_base_and_medicare_does_not(self):
        # 184500 * 6.2% = 11439; 210000 * 1.45% = 3045; 10000 * 0.9% = 90
        boxes, problems = employee_boxes(R2026, [slip(210000, ss=11439, medicare=3135)])
        self.assertEqual((boxes["box_3"], boxes["box_5"], boxes["box_16"]), (D("184500"), D("210000.00"), D("210000.00")))
        self.assertEqual(problems, [])

    def test_wrong_withholding_is_reported_and_not_changed(self):
        boxes, problems = employee_boxes(R2026, [slip(1000, ss=50, medicare=0)])
        self.assertEqual((boxes["box_4"], boxes["box_6"]), (D("50.00"), D("0.00")))
        self.assertEqual(problems, ["Social Security withheld is 50.00; these wages call for 62.00.",
                                    "Medicare withheld is 0.00; these wages call for 14.50."])

    def test_rounding_of_many_slips_is_not_a_difference(self):
        # 10.07 * 6.2% = 0.62434, recorded as 0.62: 52 slips differ from the year's amount by 0.23
        self.assertEqual(employee_boxes(R2026, [slip(10.07)] * 52)[1], [])

    def test_household_threshold(self):
        # 2999.99 * 7.65% = 186.00 + 43.50
        below, problems = employee_boxes(R2026, [slip(2999.99, 10)], household=True)
        self.assertEqual([below[f"box_{n}"] for n in (3, 4, 5, 6)], [None] * 4)
        self.assertEqual((below["box_1"], len(problems)), (D("2999.99"), 1))
        self.assertIn("229.50", problems[0])
        at, problems = employee_boxes(R2026, [slip(3000, 10)], household=True)
        self.assertEqual((at["box_3"], problems), (D("3000.00"), []))
        # The threshold is only for household employers.
        self.assertEqual(employee_boxes(R2026, [slip(100)])[0]["box_3"], D("100.00"))

    def test_household_employee_who_needs_no_w2(self):
        _boxes, problems = employee_boxes(R2026, [slip(500, ss=0, medicare=0)], household=True)
        self.assertEqual(len(problems), 1)
        self.assertIn("No W-2 is required", problems[0])

    def test_famli_not_withheld_is_flagged_as_possible_wages(self):
        boxes, problems = employee_boxes(R2026, [slip(1000, not_withheld=4.4)] * 2 + [slip(1000, famli=4.4)])
        self.assertEqual((boxes["box_1"], boxes["famli_withheld"], boxes["famli_not_withheld"]),
                         (D("3000.00"), D("4.40"), D("8.80")))
        self.assertEqual(len(problems), 1)
        self.assertIn("2 salary slip(s)", problems[0])
        self.assertIn("8.80", problems[0])

    def test_famli_premium_stops_at_the_wage_base(self):
        # 0.44%: 1000 -> 4.40; 183500 left -> 807.40; nothing after that
        self.assertEqual(famli_premiums_due(R2026, [1000, 200000, 500]), [D("4.40"), D("807.40"), D("0.00")])

    def test_unknown_components_and_inconsistent_slips_are_flagged(self):
        _boxes, problems = employee_boxes(R2026, [
            slip(1000, earnings=[("Hourly Wage", 900), ("Mileage", 50)], other=[("Health", 20), ("Unused", 0)])])
        self.assertEqual(len(problems), 3)
        for text, name in zip(problems, ("1 salary slip", "Mileage", "Health")):
            self.assertIn(name, text)
        self.assertNotIn("Unused", " ".join(problems))


if __name__ == "__main__":
    unittest.main()
