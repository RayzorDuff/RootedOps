from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
import hmac
import json
from unittest.mock import MagicMock, Mock, patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'integrations/commerce'))
sys.path.insert(0,str(ROOT/'erpnext/apps/rootedops_commerce'))
from postage_reconciliation import reconcile_postage


class Postage(unittest.TestCase):
    def endpoint(self):
        with patch.dict(sys.modules,{'frappe':SimpleNamespace(whitelist=lambda **_:lambda f:f)}):
            from rootedops_commerce import postage
        f=MagicMock()
        f.conf={'commerce_mp_postage':{'enabled':True,'evidence_key':'x'*32,'company':'Synthetic Company','expense_account':'Expense','funding_account':'Clearing'}}
        f.parse_json=json.loads;f.get_roles.return_value=['Accounts Manager'];f.local.site='erp-test2.danks.store'
        f.get_doc.return_value=SimpleNamespace(check_permission=lambda *a:None,sales_order='SO',company='Synthetic Company',docstatus=1,is_group=False,disabled=False,account_currency='USD')
        data=dict(provider='woocommerce',site_key='shop-test2.danks.store',external_order_id='660',reference='synthetic',kind='postage',amount='7.50',currency='USD',carrier_reference='receipt')
        signature=hmac.digest(('x'*32).encode(),postage.canonical(data),'sha256').hex()
        return postage,f,data,signature

    def test_authenticated_endpoint_creates_draft_only(self):
        module,f,data,signature=self.endpoint()
        receipt=SimpleNamespace(result=None)
        with patch.object(module,'frappe',f),patch.object(module.live_order,'authorize',return_value=False),patch.object(module,'lock_receipt',return_value=receipt),patch.object(module,'finish',side_effect=lambda r,result:result):
            result=module.record(json.dumps(data),signature)
        self.assertEqual(result['docstatus'],0)
        f.new_doc.return_value.insert.assert_called_once()
        f.new_doc.return_value.submit.assert_not_called()

    def test_duplicate_endpoint_returns_same_receipt_without_new_journal(self):
        module,f,data,signature=self.endpoint()
        saved=dict(reference='synthetic',journal_entry='JE-SAVED',docstatus=0)
        with patch.object(module,'frappe',f),patch.object(module.live_order,'authorize',return_value=False),patch.object(module,'lock_receipt',return_value=SimpleNamespace(result=json.dumps(saved))):
            self.assertEqual(module.record(json.dumps(data),signature),saved)
        f.new_doc.assert_not_called()

    def test_bad_signature_and_disabled_endpoint_do_not_write(self):
        module,f,data,signature=self.endpoint()
        with patch.object(module,'frappe',f):
            with self.assertRaises(ValueError):module.record(json.dumps(data),'bad')
            f.conf['commerce_mp_postage']['enabled']=False
            with self.assertRaises(ValueError):module.record(json.dumps(data),signature)
        f.new_doc.assert_not_called()

    def test_live_endpoint_blocked_even_with_valid_signature(self):
        module,f,data,signature=self.endpoint()
        with patch.object(module,'frappe',f),patch.object(module.live_order,'authorize',return_value=True):
            with self.assertRaisesRegex(ValueError,'production blocked'):
                module.record(json.dumps(data),signature)
        f.new_doc.assert_not_called()

    def test_production_reconciler_blocked_before_database(self):
        mp=Mock()
        erp=Mock()
        with self.assertRaisesRegex(ValueError,'provenance'):
            reconcile_postage(mp,erp,'synthetic','x'*32,production=True)
        mp.connect.assert_not_called()
        erp.request.assert_not_called()

    def test_wrong_amount_not_acknowledged(self):
        db=MagicMock();mp=SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value=db
        db.execute.return_value.fetchone.return_value=('woocommerce','shop-test2.danks.store','660','synthetic-postage','postage',Decimal('7.50'),'USD','receipt','box')
        erp=SimpleNamespace(base='https://erp-test2.danks.store',authorization='synthetic',request=Mock(return_value={'message':dict(reference='synthetic-postage',journal_entry='JE',docstatus=0,amount='7.51',status='draft_for_review')}))
        with self.assertRaisesRegex(ValueError,'mismatch'):
            reconcile_postage(mp,erp,'synthetic-postage','x'*32)
        self.assertFalse(any('acknowledged_at=now()' in x.args[0] for x in db.execute.call_args_list))

    def test_expense_and_refund_reverse_without_revenue_or_stock(self):
        with patch.dict(sys.modules,{'frappe':SimpleNamespace(whitelist=lambda **_:lambda f:f)}):
            from rootedops_commerce.postage import entries
        expense=entries('postage','7.50','Shipping Expense','Postage Clearing')
        refund=entries('refund','7.50','Shipping Expense','Postage Clearing')
        self.assertEqual(expense[0],dict(account='Shipping Expense',debit_in_account_currency=7.50))
        self.assertEqual(refund[0],dict(account='Postage Clearing',debit_in_account_currency=7.50))
        for value in ['0','-1','NaN','1.001']:
            with self.assertRaises(ValueError):entries('postage',value,'expense','funding')

    def test_timeout_reuses_identical_evidence_and_acknowledges_only_after_receipt(self):
        db=MagicMock();mp=SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value=db
        db.execute.return_value.fetchone.return_value=('woocommerce','shop-test2.danks.store','660','synthetic-postage','postage',Decimal('7.50'),'USD','synthetic-carrier','box')
        erp=SimpleNamespace(base='https://erp-test2.danks.store',authorization='synthetic',request=Mock())
        erp.request.side_effect=[TimeoutError(),{'message':dict(reference='synthetic-postage',journal_entry='JE-SYNTHETIC',docstatus=0,amount='7.50',status='draft_for_review')}]
        with self.assertRaises(TimeoutError):reconcile_postage(mp,erp,'synthetic-postage','x'*32)
        self.assertFalse(any('acknowledged_at=now()' in x.args[0] for x in db.execute.call_args_list))
        reconcile_postage(mp,erp,'synthetic-postage','x'*32)
        self.assertEqual(erp.request.call_args_list[0],erp.request.call_args_list[1])
        self.assertTrue(any('UPDATE public.mp_shipping_cost_events' in x.args[0] for x in db.execute.call_args_list))

    def test_mismatched_erp_receipt_not_acknowledged(self):
        db=MagicMock();mp=SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value=db
        db.execute.return_value.fetchone.return_value=('woocommerce','shop-test2.danks.store','660','synthetic-postage','refund',Decimal('7.50'),'USD','refund-proof','box')
        erp=SimpleNamespace(base='https://erp-test2.danks.store',authorization='synthetic',request=Mock(return_value={'message':{'reference':'other'}}))
        with self.assertRaises(ValueError):reconcile_postage(mp,erp,'synthetic-postage','x'*32)
        self.assertFalse(any('acknowledged_at=now()' in x.args[0] for x in db.execute.call_args_list))

if __name__=='__main__':unittest.main()
