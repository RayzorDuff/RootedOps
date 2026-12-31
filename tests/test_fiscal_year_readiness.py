import datetime as dt
import importlib.util
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location(
    "fiscal_year_readiness", Path(__file__).resolve().parents[1] / "scripts/check_fiscal_year_readiness.py")
readiness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(readiness)

D = dt.date


def year(number, companies=(), disabled=False):
    return {"name": str(number), "start": D(number, 1, 1), "end": D(number, 12, 31), "disabled": disabled,
            "companies": list(companies)}


class FiscalYearReadinessTests(unittest.TestCase):
    def test_the_horizon_and_new_year_are_checked_from_any_date(self):
        for first in (2026, 2031):  # not tied to one transition
            self.assertEqual(readiness.dates_to_cover(D(first, 12, 15), D(first, 12, 15), 60),
                             [D(first, 12, 15), D(first + 1, 1, 1), D(first + 1, 2, 13)])
        # A site already in the new year while commerce still dates documents in the old one.
        self.assertIn(D(2026, 12, 31), readiness.dates_to_cover(D(2027, 1, 1), D(2026, 12, 31), 30))

    def test_missing_disabled_and_company_restricted_years_are_reported(self):
        dates = [D(2026, 12, 31), D(2027, 1, 1)]
        self.assertEqual(readiness.gaps(["A"], [year(2026), year(2027)], dates), [])
        self.assertEqual(readiness.gaps(["A"], [year(2026)], dates), [{"company": "A", "date": "2027-01-01"}])
        self.assertEqual(len(readiness.gaps(["A"], [year(2026), year(2027, disabled=True)], dates)), 1)
        self.assertEqual(readiness.gaps(["A", "B"], [year(2026), year(2027, ["A"])], dates),
                         [{"company": "B", "date": "2027-01-01"}])


if __name__ == "__main__":
    unittest.main()
