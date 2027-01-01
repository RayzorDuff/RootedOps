"""Deposit posting, replay and reversal against an in-memory ERP. Synthetic data; no site, network or ledger."""
import copy
import inspect
import sys
import types
from datetime import date, datetime
from unittest import TestCase
from unittest.mock import patch

try:
    import frappe  # noqa: F401 - the real one when a bench runs this suite
except ImportError:
    stub, utils = types.ModuleType("frappe"), types.ModuleType("frappe.utils")
    stub._, stub.utils = str, utils
    utils.getdate = lambda value: value if isinstance(value, date) else date.fromisoformat(str(value))
    utils.now_datetime, utils.today = datetime.now, lambda: date.today().isoformat()
    sys.modules.update({"frappe": stub, "frappe.utils": utils})

from rootedops_payroll.services import signaturegate_deposits as service

BATCH = "31cc02f3-3477-46eb-a4e7-4f2f2a756a12"
ACTOR = "0b8b0a53-9c1f-4f0c-8f7e-2b1a7c6d5e4f"
POSTED = dict(source_key=f"signaturegate:deposit_batch:{BATCH}", deposit_batch_id=BATCH, status="confirmed",
              deposit_date="2026-10-08", deposit_slip_number="SYNTHETIC", destination_bank_account="Synthetic Bank",
              expected_amount_cents=73700, actual_amount_cents=73700)


class Row(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


class Doc(Row):
    def __init__(self, erp, values):
        super().__init__(copy.deepcopy(dict(values)))
        object.__setattr__(self, "erp", erp)
        object.__setattr__(self, "flags", Row())
        for table in ("accounts", "payment_entries"):
            if table in self:
                self[table] = [Row(row) for row in self[table]]

    def set(self, key, value):
        self[key] = value

    def insert(self, ignore_permissions=False):
        kind = self["doctype"]
        if kind == "Journal Entry":
            self.erp.entries += 1
            self["name"], self["docstatus"] = f"SYN-JE-{self.erp.entries}", 0
        else:
            self["name"] = self["source_key"]
        if (kind, self["name"]) in self.erp.docs:
            raise RuntimeError("Duplicate entry")
        self.save()

    def submit(self):
        if self.erp.fail_submit:
            raise RuntimeError("Synthetic ledger outage")
        debit = sum(row["debit_in_account_currency"] for row in self["accounts"])
        credit = sum(row["credit_in_account_currency"] for row in self["accounts"])
        assert round(debit - credit, 2) == 0, "unbalanced"
        self["docstatus"] = 1
        self.save()

    def save(self, ignore_permissions=False):
        self.erp.docs[self["doctype"], self["name"]] = copy.deepcopy(dict(self))

    def reload(self):
        self.update(Doc(self.erp, self.erp.docs[self["doctype"], self["name"]]))

    # Bank Transaction
    def add_payment_entries(self, vouchers):
        for voucher in vouchers:
            self["payment_entries"].append(Row(payment_document=voucher["payment_doctype"],
                                               payment_entry=voucher["payment_name"], allocated_amount=self["deposit"]))
        self._allocate()

    def remove_payment_entry(self, row):
        self["payment_entries"].remove(row)
        self._allocate()

    def _allocate(self):
        done = sum(row["allocated_amount"] for row in self["payment_entries"])
        self.update(allocated_amount=done, unallocated_amount=self["deposit"] - done,
                    status="Unreconciled" if done < self["deposit"] else "Reconciled")


class ERP:
    """The few frappe calls the service makes, with real rollback to the last commit."""

    def __init__(self):
        self.docs, self.entries, self.fail_submit = {}, 0, False
        self.db, self._ = self, str
        for name, amount in (("SYN-BT-1", 732.0), ("SYN-BT-2", 5.0)):
            self.docs["Bank Transaction", name] = dict(
                doctype="Bank Transaction", name=name, bank_account="Synthetic Bank", date=date(2026, 10, 8), deposit=amount,
                withdrawal=0, status="Unreconciled", allocated_amount=0, unallocated_amount=amount, payment_entries=[])
        self.commit()

    def commit(self):
        self.saved = copy.deepcopy(self.docs)

    def rollback(self):
        self.docs = copy.deepcopy(self.saved)

    def exists(self, doctype, match):
        if isinstance(match, str):
            return (doctype, match) in self.docs
        return next((name for (kind, name), doc in self.docs.items()
                     if kind == doctype and all(doc.get(k) == v for k, v in match.items())), None)

    def get_doc(self, first, name=None):
        return Doc(self, first if name is None else self.docs[first, name])

    def get_cached_doc(self, doctype, name):
        return Row(cost_center="Synthetic Center")

    def get_value(self, doctype, name, fields, as_dict=False):
        return Row(name=name, company=service.COMPANY, is_group=0, disabled=0)

    def get_all(self, doctype, filters=None, **_options):
        if doctype == "Bank Account":
            return [Row(name="Synthetic Bank", account="Synthetic Checking")]
        rows = [Row(doc) for (kind, _name), doc in self.docs.items() if kind == doctype]
        return rows if isinstance(filters, dict) else [row for row in rows if row.status == "Unreconciled"]

    def balances(self):
        totals = {}
        for (kind, _name), doc in self.docs.items():
            if kind == "Journal Entry" and doc["docstatus"] == 1:
                for row in doc["accounts"]:
                    totals[row["account"]] = round(totals.get(row["account"], 0) + row["debit_in_account_currency"]
                                                   - row["credit_in_account_currency"], 2)
        return totals


class DepositContract(TestCase):
    def setUp(self):
        self.erp = ERP()
        patcher = patch.object(service, "frappe", self.erp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, **changes):
        result = service.sync_signaturegate_cash_deposit_event(**{**POSTED, **changes})
        self.erp.commit()
        return result

    def reverse(self, entry="SYN-JE-1", **changes):
        result = service.reverse_signaturegate_cash_deposit_event(**{**dict(
            source_key=f"signaturegate:deposit_batch_reversal:{BATCH}", deposit_batch_id=BATCH,
            original_source_key=POSTED["source_key"], original_erp_name=entry, reason="Wrong account", requested_by=ACTOR), **changes})
        self.erp.commit()
        return result

    def registry(self, kind="deposit_batch"):
        return self.erp.docs[service.INTEGRATION_EVENT_DOCTYPE, f"signaturegate:{kind}:{BATCH}"]

    def test_one_deposit_posts_once_and_keeps_its_originator(self):
        first, again = self.post(originating_user=ACTOR), self.post()
        self.assertEqual((first["ok"], first["erp_name"]), (True, "SYN-JE-1"))
        self.assertEqual((again["erp_name"], again["idempotent_replay"]), ("SYN-JE-1", True))
        self.assertEqual(self.erp.entries, 1)
        self.assertIn(ACTOR, self.registry()["metadata_json"])
        self.assertEqual(self.erp.balances(), {"Synthetic Checking": 737.0, service.DONATION_INCOME_ACCOUNT: -737.0})
        self.assertFalse(self.post(actual_amount_cents=1, expected_amount_cents=1)["ok"])

    def test_outage_is_reported_and_the_retry_posts_once(self):
        self.erp.fail_submit = True
        failed = self.post()
        self.assertEqual((failed["ok"], failed["error"]), (False, "Synthetic ledger outage"))
        self.assertEqual(self.erp.balances(), {})
        self.erp.fail_submit = False
        self.assertTrue(self.post()["ok"])
        self.assertEqual(self.registry()["attempt_count"], 2)
        self.assertEqual(self.erp.balances()["Synthetic Checking"], 737.0)

    def test_reversal_nets_to_zero_once_and_frees_the_bank_rows(self):
        self.post()
        original = copy.deepcopy(self.erp.docs["Journal Entry", "SYN-JE-1"])
        first, again = self.reverse(), self.reverse()
        self.assertEqual((first["ok"], first["erp_name"], first["original_erp_name"]), (True, "SYN-JE-2", "SYN-JE-1"))
        self.assertEqual((again["erp_name"], again["idempotent_replay"]), ("SYN-JE-2", True))
        self.assertEqual(self.erp.entries, 2)
        self.assertEqual(set(self.erp.balances().values()), {0.0})
        self.assertEqual(self.erp.docs["Journal Entry", "SYN-JE-1"], original)
        self.assertEqual(self.erp.docs["Journal Entry", "SYN-JE-2"]["reversal_of"], "SYN-JE-1")
        for name in ("SYN-BT-1", "SYN-BT-2"):
            row = self.erp.docs["Bank Transaction", name]
            self.assertEqual((row["status"], row["payment_entries"]), ("Unreconciled", []))
        # A replay of the deposit reports the reversal and never posts again.
        replay = self.post()
        self.assertEqual((replay["erp_name"], replay["reversed_by"], self.erp.entries), ("SYN-JE-1", "SYN-JE-2", 2))

    def test_failed_reversal_changes_nothing_and_can_be_retried(self):
        self.post()
        before = self.erp.balances()
        self.erp.fail_submit = True
        failed = self.reverse()
        self.assertEqual((failed["ok"], failed["status"]), (False, "Failed"))
        self.assertEqual(self.erp.balances(), before)
        self.assertEqual(self.erp.docs["Bank Transaction", "SYN-BT-1"]["status"], "Reconciled")
        self.assertEqual(self.registry("deposit_batch_reversal")["source_type"], "deposit_batch_reversal")
        self.erp.fail_submit = False
        self.assertTrue(self.reverse()["ok"])
        self.assertEqual(self.registry("deposit_batch_reversal")["attempt_count"], 2)

    def test_losing_a_race_keeps_the_winning_reversal(self):
        self.post()
        winner = self.reverse()
        real, seen = service._existing_event, []

        def stale_first_read(key):
            seen.append(key)
            return None if len(seen) == 1 else real(key)

        with patch.object(service, "_existing_event", stale_first_read):
            loser = self.reverse()
        self.assertEqual((loser["ok"], loser["erp_name"]), (True, winner["erp_name"]))
        self.assertEqual(self.registry("deposit_batch_reversal")["status"], "Succeeded")
        self.assertEqual(self.erp.entries, 2)

    def test_reversal_refuses_what_it_cannot_prove(self):
        self.assertIn("no successful ERP posting", self.reverse()["error"])
        self.post()
        # Each refusal below rolls the in-memory ERP back to the posted state.
        self.assertIn("different ERP document", self.reverse(entry="SYN-JE-9")["error"])
        self.erp.docs["Bank Transaction", "SYN-BT-1"]["payment_entries"][0]["payment_entry"] = "OTHER"
        self.assertIn("no longer reconciled only", self.reverse()["error"])
        self.erp.docs["Journal Entry", "MANUAL"] = dict(
            doctype="Journal Entry", name="MANUAL", docstatus=1, reversal_of="SYN-JE-1", accounts=[])
        self.assertIn("already reversed outside", self.reverse()["error"])
        self.assertTrue(self.reverse()["ok"])
        self.assertIn("different request fingerprint", self.reverse(reason="Another reason")["error"])
        for bad in (dict(source_key=POSTED["source_key"]), dict(reason=" "), dict(requested_by="x"), dict(original_source_key="x")):
            with self.subTest(bad=bad), self.assertRaises(service.SignatureGateDepositError):
                self.reverse(**bad)

    def test_parameters_carry_no_donor_identity(self):
        names = {name for function in (service.sync_signaturegate_cash_deposit_event, service.reverse_signaturegate_cash_deposit_event)
                 for name in inspect.signature(function).parameters}
        self.assertFalse([name for name in names if any(word in name for word in ("donor", "contributor", "member", "email"))])
