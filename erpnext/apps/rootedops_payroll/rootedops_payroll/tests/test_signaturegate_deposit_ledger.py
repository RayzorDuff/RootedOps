"""Post and reverse one synthetic deposit in a real ERPNext ledger. Disposable acceptance sites only."""
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import flt, today

from rootedops_payroll.services import signaturegate_deposits as service

conf = getattr(frappe.local, "conf", None) or {}


@skipUnless(conf.get("payroll_acceptance"), "needs a marked disposable ERPNext site")
class DepositLedger(TestCase):
    def setUp(self):
        from rootedops_payroll.tests.acceptance import fixtures

        fixtures.require_disposable_site()
        self.firm = fixtures.company()
        self.addCleanup(frappe.db.rollback)
        income = fixtures._account(self.firm.name, "Synthetic Donation Income", "Income")
        bank = fixtures.make("Bank", bank_name=f"Synthetic Bank {self.firm.tag}").name
        self.bank_account = fixtures.make("Bank Account", account_name=f"Synthetic {self.firm.tag}", bank=bank,
                                          is_company_account=1, company=self.firm.name, account=self.firm.checking).name
        self.transactions = []
        for amount in (732, 5):
            row = fixtures.make("Bank Transaction", date=today(), bank_account=self.bank_account, company=self.firm.name,
                                deposit=amount, withdrawal=0, currency="USD", description="Synthetic deposit")
            row.submit()
            self.transactions.append(row.name)
        for name, value in (("COMPANY", self.firm.name), ("DONATION_INCOME_ACCOUNT", income)):
            patcher = patch.object(service, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        frappe.db.commit()

    def ledger(self):
        rows = frappe.get_all("GL Entry", filters={"company": self.firm.name, "is_cancelled": 0}, fields=["account", "debit", "credit"])
        totals = {}
        for row in rows:
            totals[row.account] = flt(totals.get(row.account, 0) + row.debit - row.credit, 2)
        return totals

    def test_deposit_posts_then_reverses_once(self):
        batch = str(uuid4())
        event = dict(source_key=f"signaturegate:deposit_batch:{batch}", deposit_batch_id=batch, status="confirmed",
                     deposit_date=today(), deposit_slip_number=f"SYN-{self.firm.tag}", destination_bank_account=self.bank_account,
                     expected_amount_cents=73700, actual_amount_cents=73700)
        posted = service.sync_signaturegate_cash_deposit_event(**event, originating_user=str(uuid4()))
        self.assertTrue(posted["ok"], posted)
        self.assertEqual(self.ledger()[self.firm.checking], 737)
        reversal = dict(source_key=f"signaturegate:deposit_batch_reversal:{batch}", deposit_batch_id=batch,
                        original_source_key=event["source_key"], original_erp_name=posted["erp_name"],
                        reason="Synthetic correction", requested_by=str(uuid4()))
        result = service.reverse_signaturegate_cash_deposit_event(**reversal)
        self.assertTrue(result["ok"], result)
        self.assertEqual(set(self.ledger().values()), {0})
        self.assertEqual(frappe.db.get_value("Journal Entry", posted["erp_name"], "docstatus"), 1)
        self.assertEqual(frappe.db.get_value("Journal Entry", result["erp_name"], "reversal_of"), posted["erp_name"])
        for name in self.transactions:
            row = frappe.get_doc("Bank Transaction", name)
            self.assertEqual((row.status, len(row.payment_entries), flt(row.unallocated_amount)), ("Unreconciled", 0, flt(row.deposit)))
        again = service.reverse_signaturegate_cash_deposit_event(**reversal)
        self.assertEqual((again["idempotent_replay"], again["erp_name"]), (True, result["erp_name"]))
        replay = service.sync_signaturegate_cash_deposit_event(**event)
        self.assertEqual((replay["erp_name"], replay["reversed_by"]), (posted["erp_name"], result["erp_name"]))
        self.assertEqual(frappe.db.count("Journal Entry", {"company": self.firm.name}), 2)
