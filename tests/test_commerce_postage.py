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
    def endpoint(self, *, carrier_environment='manual_actual', site='erp-test2.danks.store', site_key='shop-test2.danks.store'):
        with patch.dict(sys.modules,{'frappe':SimpleNamespace(whitelist=lambda **_:lambda f:f)}):
            from rootedops_commerce import postage
        f=MagicMock()
        f.conf={'commerce_mp_postage':{'enabled':True,'auto_submit':False,'evidence_key':'x'*32,'company':'Synthetic Company','expense_account':'Expense','funding_account':'Clearing'}}
        f.parse_json=json.loads;f.get_roles.return_value=['Accounts Manager'];f.local.site=site
        f.get_doc.return_value=SimpleNamespace(check_permission=lambda *a:None,sales_order='SO',company='Synthetic Company',docstatus=1,is_group=False,disabled=False,account_currency='USD')
        data=dict(provider='woocommerce',site_key=site_key,external_order_id='660',reference='synthetic',kind='postage',amount='7.50',currency='USD',carrier_reference='receipt',carrier_environment=carrier_environment,box_id='box')
        f.conf['commerce_mp_postage']['production_policy'] = dict(
            version=1, enabled=True, approved_references={
                'synthetic': dict(order_id='660', box_id='box', classification='business_postage'),
            },
        )
        signature=hmac.digest(('x'*32).encode(),postage.canonical(data),'sha256').hex()
        return postage,f,data,signature

    def test_authenticated_endpoint_creates_draft_only(self):
        module,f,data,signature=self.endpoint()
        receipt=SimpleNamespace(result=None)
        with patch.object(module,'frappe',f),patch.object(module,'lock_receipt',return_value=receipt),patch.object(module,'finish',side_effect=lambda r,result:result):
            result=module.record(json.dumps(data),signature)
        self.assertEqual(result['docstatus'],0)
        self.assertEqual(result['carrier_environment'],'manual_actual')
        f.new_doc.return_value.insert.assert_called_once()
        f.new_doc.return_value.submit.assert_not_called()

    def test_duplicate_endpoint_returns_same_receipt_without_new_journal(self):
        module,f,data,signature=self.endpoint()
        saved=dict(reference='synthetic',journal_entry='JE-SAVED',docstatus=0,carrier_environment='manual_actual')
        with patch.object(module,'frappe',f),patch.object(module,'lock_receipt',return_value=SimpleNamespace(result=json.dumps(saved))):
            self.assertEqual(module.record(json.dumps(data),signature),saved)
        f.new_doc.assert_not_called()

    def test_bad_signature_and_disabled_endpoint_do_not_write(self):
        module,f,data,signature=self.endpoint()
        with patch.object(module,'frappe',f):
            with self.assertRaises(ValueError):module.record(json.dumps(data),'bad')
            f.conf['commerce_mp_postage']['enabled']=False
            with self.assertRaises(ValueError):module.record(json.dumps(data),signature)
        f.new_doc.assert_not_called()

    def test_auto_submit_prohibited(self):
        module,f,data,signature=self.endpoint()
        f.conf['commerce_mp_postage']['auto_submit']=True
        with patch.object(module,'frappe',f):
            with self.assertRaisesRegex(ValueError,'submission is prohibited'):
                module.record(json.dumps(data),signature)
        f.new_doc.assert_not_called()

    def test_tem_and_unknown_provenance_rejected_by_endpoint(self):
        for bad_env in ('tem','unknown','',None):
            module,f,data,signature=self.endpoint(carrier_environment=bad_env,site='erp.danks.store',site_key='danks.store')
            with patch.object(module,'frappe',f):
                with self.assertRaisesRegex(ValueError,'provenance'):
                    module.record(json.dumps(data),signature)
            f.new_doc.assert_not_called()

    def test_live_endpoint_creates_draft_only_for_verified_production_provenance(self):
        module,f,data,signature=self.endpoint(carrier_environment='production',site='erp.danks.store',site_key='danks.store')
        receipt=SimpleNamespace(result=None)
        with patch.object(module,'frappe',f),patch.object(module,'lock_receipt',return_value=receipt),patch.object(module,'finish',side_effect=lambda r,result:result):
            result=module.record(json.dumps(data),signature)
        self.assertEqual(result['docstatus'],0)
        self.assertEqual(result['carrier_environment'],'production')
        f.new_doc.return_value.insert.assert_called_once()
        f.new_doc.return_value.submit.assert_not_called()

    def test_production_personal_postage_stops_before_any_erp_write(self):
        module, f, data, signature = self.endpoint(
            carrier_environment='production', site='erp.danks.store', site_key='danks.store',
        )
        approvals = f.conf['commerce_mp_postage']['production_policy']['approved_references']
        approvals['synthetic']['classification'] = 'personal_distribution'
        with patch.object(module, 'frappe', f):
            with self.assertRaisesRegex(ValueError, 'reviewed business classification'):
                module.record(json.dumps(data), signature)
        f.get_doc.assert_not_called()
        f.new_doc.assert_not_called()

    def test_reconciler_queries_actual_cost_view_and_rejects_tem_or_mismatched_provenance(self):
        for cost_env,box_env in (('tem','tem'),('unknown','unknown'),('production','tem')):
            db=MagicMock();mp=SimpleNamespace(connect=MagicMock())
            mp.connect.return_value.__enter__.return_value=db
            db.execute.return_value.fetchone.return_value=('woocommerce','danks.store','660','synthetic','postage',Decimal('7.50'),'USD','receipt','box',cost_env,box_env)
            erp=SimpleNamespace(base='https://erp.danks.store',authorization='synthetic',request=Mock())
            with self.assertRaisesRegex(ValueError,'provenance'):
                reconcile_postage(mp,erp,'synthetic','x'*32,production=True)
            sql=db.execute.call_args_list[0].args[0]
            self.assertIn('public.mp_shipping_actual_cost_events',sql)
            erp.request.assert_not_called()

    def test_production_reconciler_accepts_verified_production_draft_and_rejects_site_mismatch(self):
        db=MagicMock();mp=SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value=db
        db.execute.return_value.fetchone.return_value=('woocommerce','danks.store','660','prod-postage','postage',Decimal('7.50'),'USD','usps-receipt','box','production','production')
        erp_wrong=SimpleNamespace(base='https://erp-test2.danks.store',authorization='synthetic',request=Mock())
        with self.assertRaisesRegex(ValueError,'matched production'):
            reconcile_postage(mp,erp_wrong,'prod-postage','x'*32,production=True)
        erp_wrong.request.assert_not_called()
        import hashlib
        from postage_reconciliation import canonical

        data = dict(provider='woocommerce', site_key='danks.store', external_order_id='660',
                    reference='prod-postage', kind='postage', amount='7.50', currency='USD',
                    carrier_reference='usps-receipt', box_id='box', carrier_environment='production')
        draft = dict(reference='prod-postage', journal_entry='JE-PROD-DRAFT', docstatus=0,
                     amount='7.50', carrier_environment='production', status='draft_for_review',
                     external_order_id='660', box_id='box', kind='postage', company='Company',
                     expense_account='Expense', funding_account='Clearing')
        identity = hashlib.sha256(canonical(['mp_postage', ['danks.store', 'prod-postage']])).hexdigest()
        receipt = {'data': dict(name=identity, fingerprint=hashlib.sha256(canonical(data)).hexdigest(),
                                result=json.dumps(draft))}
        journal = dict(name='JE-PROD-DRAFT', docstatus=0, company='Company',
                       user_remark='MushroomProcess actual postage prod-postage; carrier usps-receipt [production]',
                       accounts=[
                           dict(account='Expense', debit_in_account_currency=7.5, credit_in_account_currency=0),
                           dict(account='Clearing', debit_in_account_currency=0, credit_in_account_currency=7.5),
                       ])
        erp = SimpleNamespace(base='https://erp.danks.store', authorization='synthetic', request=Mock())
        erp.request.side_effect = [{'message': draft}, receipt, {'data': dict(journal, docstatus=2)}]
        with self.assertRaisesRegex(ValueError, 'journal readback'):
            reconcile_postage(mp, erp, 'prod-postage', 'x'*32, production=True)
        self.assertFalse(any('acknowledged_at=now()' in call.args[0] for call in db.execute.call_args_list))
        erp.request.side_effect = [{'message': draft}, receipt, {'data': journal}]
        result=reconcile_postage(mp,erp,'prod-postage','x'*32,production=True)
        self.assertEqual(result['docstatus'],0)
        self.assertEqual(result['carrier_environment'],'production')
        self.assertTrue(any('acknowledged_at=now()' in x.args[0] for x in db.execute.call_args_list))

    def test_draft_receipt_requires_exact_carrier_provenance_before_acknowledgment(self):
        db = MagicMock()
        mp = SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value = db
        db.execute.return_value.fetchone.return_value = (
            'woocommerce', 'danks.store', '660', 'prod-postage', 'postage',
            Decimal('7.50'), 'USD', 'synthetic-receipt', 'box', 'production', 'production',
        )
        for provenance in ({}, {'carrier_environment': 'manual_actual'}):
            with self.subTest(provenance=provenance):
                db.reset_mock()
                message = dict(reference='prod-postage', journal_entry='JE-DRAFT', docstatus=0,
                               amount='7.50', status='draft_for_review', **provenance)
                erp = SimpleNamespace(base='https://erp.danks.store', authorization='synthetic',
                                      request=Mock(return_value={'message': message}))
                with self.assertRaisesRegex(ValueError, 'receipt mismatch'):
                    reconcile_postage(mp, erp, 'prod-postage', 'x' * 32, production=True)
                self.assertFalse(any('acknowledged_at=now()' in call.args[0]
                                     for call in db.execute.call_args_list))

    def test_wrong_amount_not_acknowledged(self):
        db=MagicMock();mp=SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value=db
        db.execute.return_value.fetchone.return_value=('woocommerce','shop-test2.danks.store','660','synthetic-postage','postage',Decimal('7.50'),'USD','receipt','box','manual_actual','manual_actual')
        erp=SimpleNamespace(base='https://erp-test2.danks.store',authorization='synthetic',request=Mock(return_value={'message':dict(reference='synthetic-postage',journal_entry='JE',docstatus=0,amount='7.51',carrier_environment='manual_actual',status='draft_for_review')}))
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
        db.execute.return_value.fetchone.return_value=('woocommerce','shop-test2.danks.store','660','synthetic-postage','postage',Decimal('7.50'),'USD','synthetic-carrier','box','manual_actual','manual_actual')
        erp=SimpleNamespace(base='https://erp-test2.danks.store',authorization='synthetic',request=Mock())
        erp.request.side_effect=[TimeoutError(),{'message':dict(reference='synthetic-postage',journal_entry='JE-SYNTHETIC',docstatus=0,amount='7.50',carrier_environment='manual_actual',status='draft_for_review')}]
        with self.assertRaises(TimeoutError):reconcile_postage(mp,erp,'synthetic-postage','x'*32)
        self.assertFalse(any('acknowledged_at=now()' in x.args[0] for x in db.execute.call_args_list))
        reconcile_postage(mp,erp,'synthetic-postage','x'*32)
        self.assertEqual(erp.request.call_args_list[0],erp.request.call_args_list[1])
        self.assertTrue(any('UPDATE public.mp_shipping_cost_events' in x.args[0] for x in db.execute.call_args_list))

    def test_mismatched_erp_receipt_not_acknowledged(self):
        db=MagicMock();mp=SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value=db
        db.execute.return_value.fetchone.return_value=('woocommerce','shop-test2.danks.store','660','synthetic-postage','refund',Decimal('7.50'),'USD','refund-proof','box','manual_actual','manual_actual')
        erp=SimpleNamespace(base='https://erp-test2.danks.store',authorization='synthetic',request=Mock(return_value={'message':{'reference':'other'}}))
        with self.assertRaises(ValueError):reconcile_postage(mp,erp,'synthetic-postage','x'*32)
        self.assertFalse(any('acknowledged_at=now()' in x.args[0] for x in db.execute.call_args_list))

    def test_ordinary_business_policy_and_owner_distribution_equity_separation(self):
        module, f, data, signature = self.endpoint(
            carrier_environment='production', site='erp.danks.store', site_key='danks.store',
        )
        f.conf['commerce_mp_postage']['production_policy'] = dict(
            version=1, enabled=True, ordinary_business_enabled=True,
        )
        f.conf['commerce_mp_postage']['owner_distribution_account'] = 'Owner Distributions - DM'
        # Positive commercial order with Sales Invoice auto-qualifies as business_postage draft
        state_doc = SimpleNamespace(name='woo:danks.store:660', check_permission=lambda *a: None,
                                    sales_order='SO-660', sales_invoice='SINV-660')
        order_doc = SimpleNamespace(check_permission=lambda *a: None, company='Synthetic Company',
                                    docstatus=1, grand_total=Decimal('45.00'))
        acct_doc = SimpleNamespace(check_permission=lambda *a: None, company='Synthetic Company',
                                   is_group=False, disabled=False, account_currency='USD', root_type='Expense')
        f.get_doc.side_effect = [state_doc, order_doc, acct_doc, acct_doc]
        f.db.exists.return_value = False
        receipt = SimpleNamespace(result=None)
        with patch.object(module, 'frappe', f), patch.object(module, 'lock_receipt', return_value=receipt), \
                patch.object(module, 'finish', side_effect=lambda r, result: result):
            result = module.record(json.dumps(data), signature)
        self.assertEqual(result['docstatus'], 0)
        self.assertEqual(result['expense_account'], 'Expense')

        # Zero-balance / personal gift order MUST NOT auto-classify as promotional business expense
        order_zero = SimpleNamespace(check_permission=lambda *a: None, company='Synthetic Company',
                                     docstatus=1, grand_total=Decimal('0.00'))
        f.get_doc.side_effect = [state_doc, order_zero]
        with patch.object(module, 'frappe', f):
            with self.assertRaisesRegex(ValueError, 'Zero-balance or gift postage requires explicit accounting review'):
                module.record(json.dumps(data), signature)

        # Explicit owner_distribution approval posts to Equity account (rejecting Expense accounts!)
        f.conf['commerce_mp_postage']['production_policy']['approved_references'] = {
            'synthetic': dict(order_id='660', box_id='box', classification='owner_distribution',
                              review_reference='REV-GIFT-2026'),
        }
        equity_doc = SimpleNamespace(check_permission=lambda *a: None, company='Synthetic Company',
                                     is_group=False, disabled=False, account_currency='USD', root_type='Equity')
        f.get_doc.side_effect = [state_doc, order_zero, acct_doc, equity_doc]
        with patch.object(module, 'frappe', f):
            with self.assertRaisesRegex(ValueError, 'Equity/drawing account'):
                module.record(json.dumps(data), signature)

        f.get_doc.side_effect = [state_doc, order_zero, equity_doc, equity_doc]
        with patch.object(module, 'frappe', f), patch.object(module, 'lock_receipt', return_value=receipt), \
                patch.object(module, 'finish', side_effect=lambda r, result: result):
            result_od = module.record(json.dumps(data), signature)
        self.assertEqual(result_od['classification'], 'owner_distribution')
        self.assertEqual(result_od['expense_account'], 'Owner Distributions - DM')

    def test_reconcile_pending_holds_variances_and_acknowledges_eligible(self):
        from postage_reconciliation import reconcile_pending
        db = MagicMock()
        mp = SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value = db
        db.execute.return_value.fetchall.return_value = [
            ('ref-variance', 'Carrier charged a different amount; review before printing', 0),
            ('ref-exhausted', None, 5),
            ('ref-ok', None, 1),
        ]
        erp = SimpleNamespace(base='https://erp-test2.danks.store', authorization='synthetic', request=Mock())
        with patch('postage_reconciliation.reconcile_postage', return_value={'journal_entry': 'JE-1'}) as rec:
            outcomes = reconcile_pending(mp, erp, 'x' * 32, production=False, max_attempts=5)
        self.assertEqual(outcomes[0], {'reference': 'ref-variance', 'status': 'variance_review_required'})
        self.assertEqual(outcomes[1], {'reference': 'ref-exhausted', 'status': 'max_attempts_reached', 'attempts': 5})
        self.assertEqual(outcomes[2]['status'], 'acknowledged')
        rec.assert_called_once()

    def test_http_4xx_rejection_classified_as_accounting_review_required(self):
        from urllib.error import HTTPError
        from postage_reconciliation import reconcile_pending
        db = MagicMock()
        mp = SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value = db
        db.execute.return_value.fetchall.return_value = [('ref-gift', None, 0)]
        db.execute.return_value.fetchone.return_value = (
            'woocommerce', 'danks.store', '240', 'ref-gift', 'postage',
            Decimal('6.50'), 'USD', '9400GIFT', 'box-240', 'production', 'production',
        )
        erp = SimpleNamespace(
            base='https://erp.danks.store', authorization='synthetic',
            request=Mock(side_effect=HTTPError('https://erp.danks.store', 417, 'Expectation Failed', {}, None)),
        )
        outcomes = reconcile_pending(mp, erp, 'x' * 32, production=True)
        self.assertEqual(outcomes[0]['status'], 'accounting_review_required')
        self.assertIn('417', outcomes[0]['reason'])

    def test_production_database_name_and_grants_cover_reconcile_pending_columns(self):
        service = (ROOT / 'config/systemd/rootedops-postage-reconciliation.service').read_text()
        self.assertIn('--production-database mushroomprocess_bridge', service)
        self.assertNotIn('--production-database mushroomprocess\n', service)
        grants = (ROOT / 'config/commerce-postage-grants.sql').read_text()
        for col in ('id', 'provider', 'site_key', 'external_order_id', 'carrier_environment', 'last_error', 'created_at'):
            self.assertIn(col, grants, f'Missing column {col} in commerce-postage-grants.sql')

    def test_reviewed_auto_submit_submits_business_postage_but_keeps_owner_distribution_draft(self):
        import hashlib
        from postage_reconciliation import canonical

        module, f, data, signature = self.endpoint(
            carrier_environment='production', site='erp.danks.store', site_key='danks.store',
        )
        f.conf['commerce_mp_postage']['auto_submit'] = True
        f.conf['commerce_mp_postage']['auto_submit_policy_reference'] = 'REV-ORDINARY-POSTAGE-2026'
        f.new_doc.return_value.name = 'JE-PROD-SUB'
        receipt = SimpleNamespace(result=None)
        with patch.object(module, 'frappe', f), patch.object(module, 'lock_receipt', return_value=receipt), \
                patch.object(module, 'finish', side_effect=lambda r, result: result):
            result = module.record(json.dumps(data), signature)
        self.assertEqual(result['docstatus'], 1)
        self.assertEqual(result['status'], 'submitted')
        self.assertEqual(result['auto_submit_policy_reference'], 'REV-ORDINARY-POSTAGE-2026')
        f.new_doc.return_value.insert.assert_called_once()
        f.new_doc.return_value.submit.assert_called_once()

        # Reconciler readback verifies docstatus=1 and acknowledges cleanly
        db = MagicMock()
        mp = SimpleNamespace(connect=MagicMock())
        mp.connect.return_value.__enter__.return_value = db
        db.execute.return_value.fetchone.return_value = (
            'woocommerce', 'danks.store', '660', 'synthetic', 'postage',
            Decimal('7.50'), 'USD', 'receipt', 'box', 'production', 'production',
        )
        identity = hashlib.sha256(canonical(['mp_postage', ['danks.store', 'synthetic']])).hexdigest()
        erp_receipt = {'data': dict(name=identity, fingerprint=hashlib.sha256(canonical(data)).hexdigest(),
                                    result=json.dumps(result))}
        journal = dict(
            name='JE-PROD-SUB', docstatus=1, company='Synthetic Company',
            user_remark='MushroomProcess actual postage synthetic; carrier receipt [production]',
            accounts=[
                dict(account='Expense', debit_in_account_currency=7.5, credit_in_account_currency=0),
                dict(account='Clearing', debit_in_account_currency=0, credit_in_account_currency=7.5),
            ],
        )
        erp = SimpleNamespace(base='https://erp.danks.store', authorization='synthetic', request=Mock())
        erp.request.side_effect = [{'message': result}, erp_receipt, {'data': journal}]
        rec = reconcile_postage(mp, erp, 'synthetic', 'x' * 32, production=True)
        self.assertEqual(rec['docstatus'], 1)
        self.assertTrue(any('acknowledged_at=now()' in c.args[0] for c in db.execute.call_args_list))

        # Owner distribution MUST remain draft even when auto_submit=True
        module2, f2, data2, sig2 = self.endpoint(
            carrier_environment='production', site='erp.danks.store', site_key='danks.store',
        )
        f2.conf['commerce_mp_postage']['auto_submit'] = True
        f2.conf['commerce_mp_postage']['auto_submit_policy_reference'] = 'REV-ORDINARY-POSTAGE-2026'
        f2.conf['commerce_mp_postage']['owner_distribution_account'] = 'Owner Distributions - DM'
        f2.conf['commerce_mp_postage']['production_policy']['approved_references']['synthetic'] = dict(
            order_id='660', box_id='box', classification='owner_distribution', review_reference='REV-GIFT-2026',
        )
        equity_doc = SimpleNamespace(check_permission=lambda *a: None, company='Synthetic Company',
                                     is_group=False, disabled=False, account_currency='USD', root_type='Equity')
        state_doc = SimpleNamespace(name='woo:danks.store:660', check_permission=lambda *a: None, sales_order='SO')
        order_doc = SimpleNamespace(check_permission=lambda *a: None, company='Synthetic Company', docstatus=1)
        f2.get_doc.side_effect = [state_doc, order_doc, equity_doc, equity_doc]
        with patch.object(module2, 'frappe', f2), patch.object(module2, 'lock_receipt', return_value=SimpleNamespace(result=None)), \
                patch.object(module2, 'finish', side_effect=lambda r, result: result):
            res_od = module2.record(json.dumps(data2), sig2)
        self.assertEqual(res_od['docstatus'], 0)
        self.assertEqual(res_od['status'], 'draft_for_review')
        f2.new_doc.return_value.submit.assert_not_called()

if __name__=='__main__':unittest.main()
