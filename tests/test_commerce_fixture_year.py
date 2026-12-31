import datetime as dt
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock

FIXTURE = Path(__file__).resolve().parents[1] / (
    "erpnext/apps/rootedops_commerce/rootedops_commerce/tests/order_http_fixture.py")
D = dt.date


class CommerceFixtureYearTests(unittest.TestCase):
    """The taxed-cash fixture creates every Fiscal Year its UTC and site dated documents can fall in."""

    def test_years_around_midnight(self):
        with mock.patch.dict(sys.modules, {"frappe": mock.MagicMock()}):
            spec = importlib.util.spec_from_file_location("order_http_fixture", FIXTURE)
            fixture = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fixture)
        need = fixture.fiscal_years_needed
        for year in (2026, 2031):
            # East of UTC the site enters the new year while orders are still dated in the old one.
            self.assertEqual(need(D(year + 1, 1, 1), D(year, 12, 31)), [year, year + 1])
            # West of UTC it is the other way round.
            self.assertEqual(need(D(year, 12, 31), D(year + 1, 1, 1)), [year, year + 1])
            self.assertEqual(need(D(year, 6, 15), D(year, 6, 15)), [year])
