"""Offline purchase receipt contract. Every company, supplier, item and receipt here is invented."""
import ast
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "erpnext/apps/rootedops_commerce/rootedops_commerce"
# MushroomProcess keeps an identical copy and projects it into PostgreSQL.
FIXTURE = ROOT / "tests/fixtures/commerce/purchase_receipt_lines.json"
NOW = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)
REQUEST = {"company": "Synthetic Farm", "posted_from": "2026-11-01", "posted_to": "2026-11-20",
           "item_codes": ["SYN-SOY", "SYN-MALT", "SYN-TWEEN", "SYN-BAGGED"]}


def load(name, modules=None):
    spec = importlib.util.spec_from_file_location("offline_" + name, APP / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    previous = {key: sys.modules.get(key) for key in modules or {}}
    sys.modules.update(modules or {})
    try:
        spec.loader.exec_module(module)
    finally:
        for key, value in previous.items():
            sys.modules.pop(key) if value is None else sys.modules.update({key: value})
    return module


contract = load("purchase_receipt_contract")


def receipt(name, day, **values):
    return dict({"name": name, "company": "Synthetic Farm", "docstatus": 1, "status": "To Bill", "is_return": 0,
                 "supplier": "SYN-SUP-1", "supplier_name": "Synthetic Supplier One", "posting_date": date(2026, 11, day),
                 "posting_time": timedelta(hours=9, minutes=30), "modified": datetime(2026, 11, day, 10, 0)}, **values)


def line(name, parent, item, qty, uom, factor, stock_uom, **values):
    return dict({"name": name, "parent": parent, "idx": 1, "item_code": item, "item_name": item.title(), "description": "",
                 "qty": qty, "rejected_qty": 0.0, "uom": uom, "conversion_factor": factor, "stock_qty": qty * factor,
                 "stock_uom": stock_uom, "warehouse": "Stores - SF", "batch_no": None, "serial_and_batch_bundle": None,
                 "purchase_order": None}, **values)


class SyntheticReceipts:
    """The adapter interface with fixed data."""

    def __init__(self):
        self.data = {
            "time_zone": "America/Denver",
            "receipts": [receipt("SYN-PRE-0001", 2), receipt("SYN-PRE-0002", 5, supplier="SYN-SUP-2",
                                                              supplier_name="Synthetic Supplier Two")],
            "lines": [
                line("synrow0001", "SYN-PRE-0001", "SYN-SOY", 2.0, "Bag", 50.0, "Pound", rejected_qty=1.0),
                line("synrow0002", "SYN-PRE-0001", "SYN-MALT", 10.0, "Kg", 1.0, "Kg", idx=2,
                     serial_and_batch_bundle="SYN-SBB-1"),
                line("synrow0003", "SYN-PRE-0002", "SYN-TWEEN", 1.0, "Gallon Liquid (US)", 1.0, "Gallon Liquid (US)",
                     batch_no="SYN-BATCH-T"),
                line("synrow0004", "SYN-PRE-0002", "SYN-BAGGED", 4.0, "Bag", 1.0, "Bag", idx=2)],
            "batches": {"SYN-SBB-1": [{"batch_no": "SYN-BATCH-B", "qty": 4.0}, {"batch_no": "SYN-BATCH-A", "qty": 6.0}]},
            "returned": {}}

    def read(self, request):
        self.request = request
        return self.data


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.adapter = SyntheticReceipts()

    def build(self, **changes):
        return contract.build(dict(REQUEST, **changes), self.adapter, NOW)

    def test_response_equals_the_fixture_shared_with_mushroomprocess(self):
        self.assertEqual(json.loads(FIXTURE.read_text()), self.build())

    def test_units_and_quantities_stay_exact_strings(self):
        soy = self.build()["lines"][0]
        self.assertEqual(("2", "Bag", "50", "100", "Pound", "1"),
                         tuple(soy[k] for k in ("qty", "uom", "conversion_factor", "stock_qty", "stock_uom", "rejected_qty")))
        for value, expected in ((0.1 + 0.2, "0.30000000000000004"), (1e-7, "0.0000001"), (1e6, "1000000"), (None, "0")):
            self.assertEqual(expected, contract.number(value))
        with self.assertRaises(ValueError):
            contract.number(float("nan"))

    def test_local_site_time_becomes_utc_on_both_sides_of_the_clock_change(self):
        self.assertEqual("2026-11-02T16:30:00.000000Z", self.build()["lines"][0]["received_at"])
        zone = contract.ZoneInfo("America/Denver")
        self.assertEqual("2026-10-31T15:30:00.000000Z", contract._utc(datetime(2026, 10, 31, 9, 30), zone))
        # 01:30 happens twice on 2026-11-01.
        self.assertEqual("2026-11-01T07:30:00.000000Z", contract._utc(datetime(2026, 11, 1, 1, 30), zone))

    def test_batches_of_one_line_are_listed_and_ordered(self):
        lines = self.build()["lines"]
        self.assertEqual([{"batch_no": "SYN-BATCH-A", "stock_qty": "6"}, {"batch_no": "SYN-BATCH-B", "stock_qty": "4"}],
                         lines[1]["batches"])
        self.assertEqual([{"batch_no": "SYN-BATCH-T", "stock_qty": "1"}], lines[2]["batches"])
        self.assertIsNone(lines[0]["vendor_lot"])

    def test_cancelled_and_returned_receipts_are_reported(self):
        self.adapter.data["receipts"][0]["docstatus"] = 2
        self.adapter.data["returned"] = {"synrow0003": 1.0}
        lines = self.build()["lines"]
        self.assertEqual([2, 2, 1, 1], [x["docstatus"] for x in lines])
        self.assertEqual("1", lines[2]["returned_qty"])

    def test_an_adapter_cannot_widen_the_request(self):
        for change in ({"company": "Other"}, {"docstatus": 0}, {"is_return": 1}, {"posting_date": date(2026, 10, 1)}):
            self.adapter = SyntheticReceipts()
            self.adapter.data["receipts"][0].update(change)
            with self.subTest(change), self.assertRaises(ValueError):
                self.build()

    def test_too_many_lines_are_refused_not_shortened(self):
        self.adapter.data["lines"] = self.adapter.data["lines"][:1] * (contract.MAX_LINES + 1)
        with self.assertRaisesRegex(ValueError, "shorter posting window"):
            self.build()

    def test_invalid_requests(self):
        for change in ({"company": " "}, {"posted_from": "2026-11-21"}, {"posted_from": "2026-01-01"}, {"posted_to": "11/20/2026"},
                       {"posted_to": None}, {"item_codes": []}, {"item_codes": ["A", "A"]}, {"item_codes": "SYN-SOY"}, {"limit": 5}):
            with self.subTest(change), self.assertRaises(ValueError):
                self.build(**change)

    def test_no_price_or_account_field_leaves_erpnext(self):
        self.assertNotRegex(FIXTURE.read_text(), r'"[a-z_]*(rate|amount|price|tax|account|address|cost)[a-z_]*"')


class Refused(Exception):
    pass


class EndpointTests(unittest.TestCase):
    def setUp(self):
        fake = types.ModuleType("frappe")
        self.conf, self.restricted, self.queries, self.permitted = {"mp_purchase_receipt_read_enabled": 1}, [], [], True
        data = SyntheticReceipts().data
        answers = {"Purchase Receipt": [data["receipts"]], "Serial and Batch Entry": [
            [dict(e, parent=k) for k, v in data["batches"].items() for e in v]],
            "Purchase Receipt Item": [data["lines"], [{"purchase_receipt_item": "synrow0003", "qty": -0.5},
                                                      {"purchase_receipt_item": "synrow0003", "qty": -0.25}]]}

        def get_all(doctype, **kwargs):
            self.queries.append((doctype, kwargs))
            return answers[doctype].pop(0)

        def throw(message, kind=Refused):
            raise kind(message)

        def has_permission(doctype, ptype, throw):
            if not self.permitted:
                raise Refused(f"{doctype}:{ptype}")

        fake.conf, fake.get_all, fake.throw, fake.has_permission = self.conf, get_all, throw, has_permission
        fake.parse_json = lambda p: json.loads(p) if isinstance(p, str) else p
        fake.whitelist = lambda **kwargs: (lambda fn: fn)
        fake.PermissionError = Refused
        fake.utils = types.SimpleNamespace(get_system_timezone=lambda: "America/Denver", strip_html=lambda s: s)
        trial, diagnostics = types.ModuleType("t"), types.ModuleType("d")
        trial.restricted_by, diagnostics.commerce_rpc = lambda: self.restricted, lambda fn: fn
        self.modules = {"frappe": fake, "rootedops_commerce": types.ModuleType("rootedops_commerce"),
                        "rootedops_commerce.diagnostics": diagnostics, "rootedops_commerce.posting_trial": trial,
                        "rootedops_commerce.purchase_receipt_contract": contract}
        self.endpoint = load("purchase_receipts", self.modules)

    @contextmanager
    def installed(self):
        previous = {key: sys.modules.get(key) for key in self.modules}
        sys.modules.update(self.modules)
        try:
            yield
        finally:
            for key, value in previous.items():
                sys.modules.pop(key) if value is None else sys.modules.update({key: value})

    def call(self):
        with self.installed():
            return self.endpoint.list_lines(json.dumps(REQUEST))

    def test_reads_submitted_and_cancelled_receipts_and_sums_returns(self):
        result = self.call()
        self.assertEqual(4, len(result["lines"]))
        self.assertEqual("0.75", result["lines"][2]["returned_qty"])
        self.assertIn(["docstatus", "in", [1, 2]], self.queries[0][1]["filters"])
        self.assertIn(["is_return", "=", 0], self.queries[0][1]["filters"])

    def test_off_unpermitted_or_restricted_reads_nothing(self):
        for change in (lambda: self.conf.clear(), lambda: setattr(self, "permitted", False),
                       lambda: self.restricted.append("Company")):
            self.setUp()
            change()
            with self.assertRaises(Refused):
                self.call()
            self.assertEqual([], self.queries)

    def test_the_endpoint_has_no_write_call(self):
        tree = ast.parse((APP / "purchase_receipts.py").read_text())
        called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        self.assertFalse(called & {"insert", "save", "submit", "cancel", "delete", "delete_doc", "set_value", "db_set",
                                   "new_doc", "get_doc", "sql", "commit", "enqueue"}, called)


if __name__ == "__main__":
    unittest.main()
