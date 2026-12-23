"""Run in a disposable Frappe site with bench run-tests --app rootedops_commerce."""
import frappe
from frappe.tests import IntegrationTestCase
from rootedops_commerce.api import catalog


class TestCatalog(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        if not frappe.db.exists('Item Group', 'All Item Groups'):
            frappe.get_doc({'doctype':'Item Group','item_group_name':'All Item Groups',
                            'is_group':1}).insert()
        if not frappe.db.exists('Item Group', '_Test Commerce Group'):
            frappe.get_doc({'doctype':'Item Group','item_group_name':'_Test Commerce Group',
                            'parent_item_group':'All Item Groups','is_group':0}).insert()
        if not frappe.db.exists('UOM','Nos'):
            frappe.get_doc({'doctype':'UOM','uom_name':'Nos','must_be_whole_number':1}).insert()

    def test_guest_cannot_read_catalog(self):
        item = frappe.get_doc({'doctype':'Item','item_code':'_Test Commerce Permission ' + frappe.generate_hash(length=8),
                              'item_name':'Permission test','item_group':'_Test Commerce Group',
                              'stock_uom':'Nos','is_stock_item':0}).insert()
        frappe.get_doc({'doctype':'Commercial Product Content','item':item.name,
                        'public_title':'Test','publication_status':'Draft'}).insert()
        try:
            frappe.set_user('Guest')
            with self.assertRaises(frappe.PermissionError):
                catalog(item.name)
        finally:
            frappe.set_user('Administrator')

    def test_duplicate_override_rejected(self):
        item = frappe.get_doc({'doctype':'Item','item_code':'_Test Commerce Overrides ' + frappe.generate_hash(length=8),
                              'item_name':'Overrides test','item_group':'_Test Commerce Group',
                              'stock_uom':'Nos','is_stock_item':0}).insert()
        doc=frappe.get_doc({'doctype':'Commercial Product Content','item':item.name,
            'public_title':'Test','channel_overrides':[
                {'provider':'woocommerce','site_key':'test'},
                {'provider':' WooCommerce ','site_key':'test'}]})
        with self.assertRaises(frappe.ValidationError):doc.insert()

    def test_repeated_import_does_not_duplicate_or_write_stock(self):
        from rootedops_commerce.api import import_product
        import json
        payload = {
            'item': {'item_code':'_Test Commerce Retry','item_name':'Retry',
                     'item_group':'_Test Commerce Group','stock_uom':'Nos'},
            'content': {'item':'_Test Commerce Retry','public_title':'Retry',
                        'source_key':'ecwid:test:product:retry','source_payload':'{"id":"retry"}'},
            'mapping': {'item':'_Test Commerce Retry','provider':'ecwid','site_key':'test',
                        'external_product_id':'retry','external_sku':'_Test Commerce Retry'}}
        first = import_product(json.dumps(payload))
        second = import_product(json.dumps(payload))
        self.assertEqual(first, second)
        self.assertEqual(frappe.db.count('Commercial Product Content', {'item':'_Test Commerce Retry'}), 1)
        self.assertEqual(frappe.db.get_value('Item','_Test Commerce Retry','is_stock_item'), 0)
        payload['content']['source_payload']='{"id":"changed"}'
        with self.assertRaises(frappe.ValidationError):import_product(json.dumps(payload))

    def test_native_item_price_import_catalog_retry_and_drift(self):
        from rootedops_commerce.api import import_product
        price_list = '_Test Commerce Native USD'
        if not frappe.db.exists('Price List', price_list):
            frappe.get_doc({'doctype':'Price List','price_list_name':price_list,
                            'currency':'USD','selling':1,'enabled':1}).insert()
        code = '_Test Commerce Native Price'
        payload = {
            'item': {'item_code':code,'item_name':'Native price fixture',
                     'item_group':'_Test Commerce Group','stock_uom':'Nos'},
            'content': {'item':code,'public_title':'Native price fixture',
                        'source_key':'synthetic:native-price','source_payload':'{"fixture":"native-price"}'},
            'mapping': {'item':code,'provider':'woocommerce','site_key':'synthetic',
                        'external_product_id':'native-price','external_sku':code},
            'price': {'price_list':price_list,'currency':'USD','item_price_rate':'12.50'}}
        first = import_product(payload)
        self.assertEqual(first, import_product(payload))
        filters = {'item_code':code,'price_list':price_list,'currency':'USD','uom':'Nos'}
        self.assertEqual(frappe.db.count('Item Price', filters), 1)
        self.assertEqual(float(frappe.db.get_value('Item Price',filters,'price_list_rate')), 12.5)
        response = catalog(code, price_list)
        self.assertEqual(len(response['prices']), 1)
        self.assertEqual(float(response['prices'][0]['item_price_rate']), 12.5)
        self.assertNotIn('price_list_rate', response['prices'][0])
        payload['price']['item_price_rate'] = '13.00'
        with self.assertRaises(frappe.ValidationError):
            import_product(payload)
        self.assertEqual(float(frappe.db.get_value('Item Price',filters,'price_list_rate')), 12.5)
        self.assertEqual(frappe.db.get_value('Item', code, 'is_stock_item'), 0)

    def test_source_archive_identity_and_payload_are_immutable(self):
        doc = frappe.get_doc({'doctype':'Commerce Source Archive',
            'source_key':'ecwid:test:order:archive','record_type':'order','payload':'{"id":"archive"}'}).insert()
        original_hash = doc.payload_hash
        doc.reload()
        self.assertEqual(doc.payload_hash, original_hash)
        doc.source_key = 'ecwid:test:order:other'
        with self.assertRaises(frappe.ValidationError):doc.save()

    def test_guest_cannot_import(self):
        from rootedops_commerce.api import import_product
        try:
            frappe.set_user('Guest')
            with self.assertRaises(frappe.PermissionError):import_product('{}')
        finally:
            frappe.set_user('Administrator')

    def test_history_contact_address_replay_and_order_feature_guard(self):
        from rootedops_commerce.history import import_history
        from rootedops_commerce.order_service import stage_order
        if not frappe.db.exists('Customer Group','_Test Commerce Customers'):
            frappe.get_doc({'doctype':'Customer Group','customer_group_name':'_Test Commerce Customers','is_group':0}).insert()
        if not frappe.db.exists('Territory','_Test Commerce Territory'):
            frappe.get_doc({'doctype':'Territory','territory_name':'_Test Commerce Territory','is_group':0}).insert()
        if not frappe.db.exists('Address Template',{'is_default':1}):
            frappe.get_doc({'doctype':'Address Template','country':'United States','is_default':1,
                            'template':'{{ address_line1 }} {{ city }}'}).insert()
        plan={'financial_replay':False,'fulfillment_replay':False,'customers':[{
            'source_key':'synthetic-native-customer','source_payload':{'id':'native'},
            'customer':{'customer_name':'Synthetic Commerce Customer','customer_type':'Individual',
                        'customer_group':'_Test Commerce Customers','territory':'_Test Commerce Territory'},
            'contact':{'first_name':'Synthetic','email_ids':[{'email_id':'synthetic@example.invalid','is_primary':1}]},
            'addresses':[{'source_address_id':'billing','address_title':'Synthetic billing','address_type':'Billing',
                          'address_line1':'Synthetic test location','city':'Test city','country':'United States'}]}],'orders':[]}
        old=frappe.conf.get('commerce_history_import_enabled');frappe.conf.commerce_history_import_enabled=True
        try:
            first=import_history(plan);second=import_history(plan)
            self.assertEqual(first,second)
            self.assertEqual(frappe.db.count('Commerce Migration Identity',{'target_doctype':'Contact','source_key':'synthetic-native-customer:contact'}),1)
            contact_name=frappe.db.get_value('Commerce Migration Identity','synthetic-native-customer:contact','target_name')
            contact=frappe.get_doc('Contact',contact_name)
            self.assertEqual(contact.links[0].link_name,first['customers']['synthetic-native-customer'])
            self.assertEqual(first['invoices_created'],0)
        finally:frappe.conf.commerce_history_import_enabled=old
        with self.assertRaises(ValueError):stage_order({})

    def test_native_order_staging_replay_and_cancel_never_post_accounting(self):
        from rootedops_commerce.order_service import stage_order
        from frappe.utils import today
        if not frappe.db.exists('Warehouse Type','Transit'):
            values={'doctype':'Warehouse Type','name':'Transit'}
            autoname=frappe.get_meta('Warehouse Type').autoname or ''
            if autoname.startswith('field:'):values[autoname.split(':',1)[1]]='Transit'
            frappe.get_doc(values).insert()
        year = today()[:4]
        if not frappe.db.exists('Fiscal Year', {'year_start_date': year + '-01-01',
                                               'year_end_date': year + '-12-31'}):
            frappe.get_doc(dict(doctype='Fiscal Year', year='Commerce ' + year,
                                year_start_date=year + '-01-01', year_end_date=year + '-12-31')).insert()
        if not frappe.db.exists('Party Type', 'Customer'):
            frappe.get_doc(dict(doctype='Party Type', party_type='Customer', account_type='Receivable')).insert()
        run_id = frappe.generate_hash(length=5)
        company='_Test Commerce Company ' + run_id
        if not frappe.db.exists('Company',company):
            frappe.get_doc({'doctype':'Company','company_name':company,'abbr':run_id.upper(),
                'default_currency':'USD','country':'United States','chart_of_accounts':'Standard'}).insert()
        if not frappe.db.exists('Price List','_Test Commerce USD'):
            frappe.get_doc({'doctype':'Price List','price_list_name':'_Test Commerce USD','currency':'USD','selling':1,'enabled':1}).insert()
        customer=frappe.get_doc({'doctype':'Customer','customer_name':'Synthetic order customer','customer_type':'Individual'}).insert()
        item=frappe.get_doc({'doctype':'Item','item_code':'_Test Commerce Order','item_name':'Synthetic order item',
                            'item_group':'_Test Commerce Group','stock_uom':'Nos','is_stock_item':0}).insert()
        event={'schema_version':1,'provider':'woocommerce','site_key':'native','external_order_id':'order-native',
               'revision':1,'status':'processing','currency':'USD','total':'10.00',
               'lines':[{'erp_item_code':item.name,'quantity':1}]}
        draft={'customer':customer.name,'company':company,'currency':'USD','conversion_rate':1,
               'transaction_date':today(),'delivery_date':today(),'selling_price_list':'_Test Commerce USD',
               'items':[{'item_code':item.name,'qty':1,'rate':'10.00','delivery_date':today()}],
               'taxes':[],'docstatus':0,'ignore_pricing_rule':1}
        before_invoice=frappe.db.count('Sales Invoice');before_payment=frappe.db.count('Payment Entry')
        old=frappe.conf.get('commerce_order_integration_enabled');frappe.conf.commerce_order_integration_enabled=True
        try:
            first=stage_order({'event':event,'reviewed_draft':draft})
            second=stage_order({'event':event,'reviewed_draft':draft})
            self.assertEqual(first['sales_order'],second['sales_order'])
            event.update(revision=2,status='cancelled')
            result=stage_order({'event':event,'reviewed_draft':draft})
            self.assertEqual(result['sales_order'],first['sales_order'])
            self.assertEqual(frappe.db.get_value('Sales Order',first['sales_order'],'docstatus'),0)
            with self.assertRaisesRegex(frappe.ValidationError,'Commerce order requires'):
                frappe.get_doc('Sales Order',first['sales_order']).submit()
            self.assertEqual(frappe.db.count('Sales Invoice'),before_invoice)
            self.assertEqual(frappe.db.count('Payment Entry'),before_payment)
            # An explicitly submitted operational order can still resolve links.
            # Updating source state never cancels or posts its ERP documents.
            event.update(revision=3,status='processing')
            stage_order({'event':event,'reviewed_draft':draft})
            order=frappe.get_doc('Sales Order',first['sales_order']);order.submit()
            from rootedops_commerce.order_service import resolve_order
            self.assertEqual(resolve_order(event)['sales_order'],order.name)
            event.update(revision=4,status='cancelled')
            result=stage_order({'event':event,'reviewed_draft':draft})
            self.assertTrue(result['reconciliation_required'])
            self.assertEqual(frappe.db.get_value('Sales Order',order.name,'docstatus'),1)
            self.assertEqual(frappe.db.count('Sales Invoice'),before_invoice)
            self.assertEqual(frappe.db.count('Payment Entry'),before_payment)
            if frappe.local.site == 'erp-test.danks.store':
                from rootedops_commerce.customer_sync import link_key
                shop = 'shop-test.danks.store'
                registered = frappe.get_doc(dict(doctype='Customer',
                    customer_name='Synthetic linked Woo buyer', customer_type='Individual')).insert()
                frappe.get_doc(dict(doctype='Commerce Customer Link', source_key=link_key(shop, '123'),
                                    site_key=shop, woo_customer_id='123', customer=registered.name)).insert()
                event.update(site_key=shop, revision=10, status='pending',
                             order_intake_mode='unpaid_pilot', payment_processor='manual_unpaid',
                             lines=[{'line_id': '1', 'erp_item_code': item.name, 'quantity': 1}],
                             line_amounts={'1': '10.00'})
                for woo_customer_id, order_id, expected in (
                    (None, '451', customer.name), ('123', '452', registered.name),
                ):
                    reviewed = dict(draft)
                    if woo_customer_id is not None:
                        del reviewed['customer']
                    event.update(external_customer_id=woo_customer_id, external_order_id=order_id)
                    result = stage_order({'event': event, 'reviewed_draft': reviewed})
                    draft_order = frappe.get_doc('Sales Order', result['sales_order'])
                    self.assertEqual(draft_order.customer, expected)
                    self.assertEqual(draft_order.docstatus, 0)
                    self.assertFalse(result['accounting_posted'])

                self._assert_native_capture_recovery(company, event, draft)
                self._assert_native_cash_recovery(company, draft)
        finally:frappe.conf.commerce_order_integration_enabled=old

    def _assert_native_capture_recovery(self, company, event, draft):
        import hmac
        from unittest.mock import patch

        from rootedops_commerce.clover_payment import reconcile_capture
        from rootedops_commerce.external_receipt import canonical
        from rootedops_commerce.order_service import stage_order

        parent = frappe.db.get_value('Account', {'company': company, 'root_type': 'Asset', 'is_group': 1})
        account_name = 'Fixture Clover Clearing'
        clearing = frappe.get_doc(dict(doctype='Account', account_name=account_name, parent_account=parent,
                                      company=company, account_type='Bank', account_currency='USD')).insert()
        secret = 'synthetic-capture-proof-fixture-only'
        with patch.dict(frappe.conf, {'commerce_clover_capture_pilot': dict(enabled=True,
                evidence_hmac=secret, merchant_id='SYNTHETIC', company=company,
                clearing_account=clearing.name), 'commerce_mapped_zero_tax_fixture': True}):
            paid = dict(event, order_intake_mode='reviewed_mapping', payment_processor='clover',
                        processor_payment_id='fixture-charge-453', external_order_id='453',
                        external_customer_id=None, status='processing', refunds=[],
                        commercial=dict(line_totals={'1': '10.00'}, shipping='0', tax='0'))
            paid['lines'] = [dict(paid['lines'][0], quantity=2)]
            reviewed = dict(draft, items=[dict(draft['items'][0], qty=2, rate='5.00')])
            order_id = stage_order({'event': paid, 'reviewed_draft': reviewed})['sales_order']
            frappe.get_doc('Sales Order', order_id).submit()
            evidence = dict(provider='woocommerce', site_key=paid['site_key'], external_order_id='453',
                            processor='clover', provider_environment='sandbox',
                            verification='verified_adapter', state='captured', merchant_id='SYNTHETIC',
                            processor_reference_type='clover_ecommerce_charge',
                            payment_id='fixture-charge-453', currency='USD', captured_amount='10.00',
                            refunded_amount='0.00', posting_date=draft['transaction_date'])
            proof = hmac.digest(secret.encode(), canonical(evidence), 'sha256').hex()
            count = frappe.db.count('Sales Invoice')
            frappe.db.savepoint('capture_fixture')
            path = 'erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry'
            with patch(path, side_effect=RuntimeError('Fixture payment failure')):
                with self.assertRaisesRegex(RuntimeError, 'Fixture payment failure'):
                    reconcile_capture(evidence, proof)
            frappe.db.rollback(save_point='capture_fixture')
            self.assertEqual(frappe.db.count('Sales Invoice'), count)
            first = reconcile_capture(evidence, proof)
            self.assertEqual(first, reconcile_capture(evidence, proof))
            invoice = frappe.get_doc('Sales Invoice', first['sales_invoice'])
            payment = frappe.get_doc('Payment Entry', first['payment_entry'])
            self.assertEqual((invoice.docstatus, invoice.update_stock, payment.docstatus), (1, 0, 1))
            self.assertEqual(payment.paid_to, clearing.name)

            from rootedops_commerce.clover_settlement import draft_settlement
            bank = frappe.get_doc(dict(doctype='Account', account_name='Funding Fixture Bank',
                parent_account=parent, company=company, account_type='Bank', account_currency='USD')).insert()
            expense_parent = frappe.db.get_value('Account', {'company': company, 'root_type': 'Expense',
                                                             'is_group': 1})
            fees = frappe.get_doc(dict(doctype='Account', account_name='Funding Fixture Fees',
                parent_account=expense_parent, company=company, account_currency='USD')).insert()
            cfg = dict(enabled=True, merchant='SYNTHETIC', environment='sandbox', currency='USD',
                       company=company, bank=bank.name, fees=fees.name,
                       clearing_by_channel={'woo': clearing.name})
            funding = dict(merchant='SYNTHETIC', environment='sandbox', reference='FUND-NATIVE',
                           currency='USD', source='funding_report', source_sha256='1' * 64,
                           bank=dict(reference='BANK-NATIVE', date=draft['transaction_date'],
                                     amount='9.50', kind='deposit'),
                           gross='10.00', net='9.50', kind='deposit',
                           records=[dict(kind='capture', reference='CHARGE-NATIVE', channel='woo',
                                         amount='10.00', erp_reference='Payment Entry:' + payment.name),
                                    dict(kind='processing_fee', reference='FEE-NATIVE', amount='0.50')])
            from rootedops_commerce.settlement_contract import approval, settlement_plan
            cfg['review_sha256'] = approval(funding, settlement_plan(funding, cfg))
            with patch.dict(frappe.conf, {'commerce_clover_settlement_pilot': cfg}):
                before = frappe.db.count('Journal Entry')
                frappe.db.savepoint('funding_failure')
                with patch('rootedops_commerce.clover_settlement.finish', side_effect=TimeoutError):
                    with self.assertRaises(TimeoutError):
                        draft_settlement(funding)
                frappe.db.rollback(save_point='funding_failure')
                self.assertEqual(before, frappe.db.count('Journal Entry'))
                settled = draft_settlement(funding)
                self.assertEqual(before + 1, frappe.db.count('Journal Entry'))
                self.assertEqual(settled, draft_settlement(funding))
                journal = frappe.get_doc('Journal Entry', settled['journal_entry'])
                self.assertEqual(journal.docstatus, 0)
                self.assertEqual(len(journal.accounts), 3)
                self.assertEqual({r.account: float(r.debit) - float(r.credit) for r in journal.accounts},
                                 {bank.name: 9.5, fees.name: 0.5, clearing.name: -10.0})
                alternative = dict(funding, reference='DIFFERENT-FUNDING')
                with self.assertRaisesRegex(ValueError, 'review changed'):
                    draft_settlement(alternative)
                cfg['review_sha256'] = approval(alternative, settlement_plan(alternative, cfg))
                with self.assertRaisesRegex(ValueError, 'requires reconciliation'):
                    draft_settlement(alternative)
                # Distinct batch, bank and detail IDs cannot consume the same posted voucher.
                alternative.update(bank=dict(funding['bank'], reference='SECOND-BANK'),
                                   records=[dict(r, reference='SECOND-' + r['reference'])
                                            for r in funding['records']])
                cfg['review_sha256'] = approval(alternative, settlement_plan(alternative, cfg))
                with self.assertRaisesRegex(ValueError, 'requires reconciliation'):
                    draft_settlement(alternative)
                cfg['review_sha256'] = approval(funding, settlement_plan(funding, cfg))
                from rootedops_commerce.clover_settlement import _revision, draft_deposit_reversal
                frappe.db.savepoint('posted_deposit_fixture')
                # Synthetic posted original exists only inside this disposable test transaction.
                journal.submit()
                journal.reload()
                revision = _revision(journal)
                returned = dict(posted_revision=revision, existing_matches=[],
                    bank=dict(reference='RETURN-FIXTURE', kind='returned_deposit',
                              date=draft['transaction_date'], amount='9.50'))
                cfg['reversal_sha256'] = approval(returned, dict(batch=funding, plan=settlement_plan(funding, cfg)))
                reversal = draft_deposit_reversal(funding, returned)
                self.assertEqual(reversal, draft_deposit_reversal(funding, returned))
                correction = frappe.get_doc('Journal Entry', reversal['journal_entry'])
                self.assertEqual(correction.docstatus, 0)
                self.assertEqual({r.account: float(r.debit) - float(r.credit) for r in correction.accounts},
                                 {bank.name: -9.5, fees.name: -0.5, clearing.name: 10.0})
                self.assertEqual(_revision(frappe.get_doc('Journal Entry', journal.name)), revision)
                frappe.db.rollback(save_point='posted_deposit_fixture')
                journal.reload()
                journal.db_set('user_remark', 'changed')
                with self.assertRaisesRegex(ValueError, 'needs reconciliation'):
                    draft_settlement(funding)


            from rootedops_commerce.fulfillment import acknowledge_shipment, inspect_lifecycle
            from rootedops_commerce.history_drafts import rehearse
            import hashlib
            historical = dict(doctype='Sales Invoice', docstatus=0, company=company,
                customer=invoice.customer, posting_date=draft['transaction_date'], update_stock=0,
                ignore_pricing_rule=1, items=[dict(item_code=invoice.items[0].item_code, qty=2, rate=5)])
            advance = dict(doctype='Payment Entry', docstatus=0, company=company,
                party_type='Customer', party=invoice.customer, payment_type='Receive',
                paid_from=payment.paid_from, paid_to=clearing.name, paid_amount=10, received_amount=10,
                posting_date=draft['transaction_date'], reference_date=draft['transaction_date'],
                reference_no='synthetic-history-receipt')
            packet = dict(orders=[dict(erp_key='synthetic-history', total='10.00', drafts=[historical, advance])])
            approval = hashlib.sha256(canonical(packet)).hexdigest()
            with patch.dict(frappe.flags, {'mute_emails': True}):
                result = rehearse(packet, approval)
                self.assertEqual(result, rehearse(packet, approval))
                self.assertEqual(len(result[0]['documents']), 2)
                receipt = frappe.get_doc('Payment Entry', result[0]['documents'][1][1])
                self.assertEqual((receipt.docstatus, receipt.paid_to, receipt.paid_amount), (0, clearing.name, 10))
                from rootedops_commerce.history_drafts import fingerprint, rehearse_credit
                import json
                existing = frappe.get_doc(dict(json.loads(canonical(draft)), doctype='Sales Order')).insert()
                existing.reload()
                frappe.get_doc(dict(doctype='Commerce Migration Identity', source_key='prior-pair',
                                    payload_hash='a' * 64, source_payload='{}', target_doctype='Sales Order',
                                    target_name=existing.name)).insert()
                pair = dict(orders=[dict(erp_key='prior-pair', total='10.00', currency='USD',
                    erp_customer=invoice.customer, drafts=[], prior=dict(sales_order=existing.name,
                    payload_hash='a' * 64, draft_hash=fingerprint(existing), woo_id=42))])
                token = hashlib.sha256(canonical(pair)).hexdigest()
                count = frappe.db.count('Sales Order')
                self.assertEqual(rehearse(pair, token), rehearse(pair, token))
                self.assertEqual(frappe.db.count('Sales Order'), count)
                invoice.reload()
                for quantity in (1, 2):
                    frappe.db.savepoint('return_fixture')
                    review = dict(invoice=invoice.name, invoice_hash=fingerprint(invoice), company=company,
                        customer=invoice.customer, currency='USD', source_key='fixture', refund_id='return-test',
                        existing_matches=[], period_open=True, posting_date=str(invoice.posting_date),
                        amount=str(quantity * 5), charges='0', quantities={invoice.items[0].name: quantity})
                    token = hashlib.sha256(canonical(review)).hexdigest()
                    credit = rehearse_credit(review, token)
                    self.assertEqual(credit, rehearse_credit(review, token))
                    note = frappe.get_doc('Sales Invoice', credit['credit'])
                    self.assertEqual((note.return_against, note.grand_total, note.docstatus),
                                     (invoice.name, -quantity * 5, 0))
                    frappe.db.rollback(save_point='return_fixture')
            shipment_key = 'synthetic-shipment-proof-fixture-only'
            with patch.dict(frappe.conf, {'commerce_mp_fulfillment_pilot':
                                         dict(enabled=True, movement_hmac=shipment_key)}):
                shipment = dict(provider='woocommerce', site_key=paid['site_key'],
                                external_order_id='453', reference='fixture-movement',
                                sales_order=order_id,
                                lines=[dict(line_id='1', item_code=reviewed['items'][0]['item_code'],
                                            quantity=1)])
                proof = hmac.digest(shipment_key.encode(), canonical(shipment), 'sha256').hex()
                deliveries = frappe.db.count('Delivery Note')
                projected = acknowledge_shipment(shipment, proof)
                self.assertEqual(projected['status'], 'partial')
                lifecycle = inspect_lifecycle(paid['site_key'], '453')
                self.assertEqual(lifecycle['sales_order'], order_id)
                self.assertFalse(lifecycle['all_movements_acknowledged'])
                self.assertGreater(sum(lifecycle['unacknowledged_units'].values()), 0)
                cancelled = dict(paid, revision=paid['revision'] + 1, status='cancelled')
                stage_order({'event': cancelled, 'reviewed_draft': reviewed})
                self.assertEqual(projected, acknowledge_shipment(shipment, proof))
                self.assertEqual(frappe.db.count('Delivery Note'), deliveries)

    def _assert_native_cash_recovery(self, company, draft):
        import hmac
        from unittest.mock import patch
        from rootedops_commerce.cash_payment import reconcile_receipt
        from rootedops_commerce.external_receipt import canonical
        parent = frappe.db.get_value('Account', {'company': company, 'root_type': 'Asset', 'is_group': 1})
        cash = frappe.get_doc(dict(doctype='Account', account_name='Fixture Cash On Hand',
            parent_account=parent, company=company, account_type='Cash', account_currency='USD')).insert()
        data = dict(provider='ecwid', site_key='cash-native', external_order_id='cash-order-1',
            receipt_id='cb745708-5f2b-4099-b220-bbe3196493f7', amount='10.00', currency='USD',
            received_at=draft['transaction_date']+'T12:00:00+00:00', operator='synthetic@example.invalid',
            processor='cash', state='received', verification='mp_operator_receipt', refunded_amount='0.00',
            source_fingerprint='a'*64, lines=[dict(line_id='1',erp_item_code=draft['items'][0]['item_code'],quantity=1)])
        secret='synthetic-cash-receipt-evidence-key-only'
        approval=dict(enabled=True,source_fingerprint='a'*64,reviewed_draft=draft,posting_date=draft['transaction_date'])
        config=dict(enabled=True,evidence_hmac=secret,company=company,cash_account=cash.name,
            approved_orders={'ecwid|cash-native|cash-order-1':approval})
        proof=hmac.digest(secret.encode(),canonical(data),'sha256').hex()
        with patch.dict(frappe.conf, {'commerce_cash_accounting':config}):
            with self.assertRaisesRegex(ValueError,'not authenticated'):
                reconcile_receipt(data,'invalid')
            invoices=frappe.db.count('Sales Invoice');payments=frappe.db.count('Payment Entry')
            stock_entries=frappe.db.count('Stock Ledger Entry');deliveries=frappe.db.count('Delivery Note')
            frappe.db.savepoint('cash_receipt_fixture')
            with patch('erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry',side_effect=RuntimeError('Cash payment write failure')):
                with self.assertRaisesRegex(RuntimeError,'Cash payment write failure'):
                    reconcile_receipt(data,proof)
            frappe.db.rollback(save_point='cash_receipt_fixture')
            self.assertEqual(frappe.db.count('Sales Invoice'),invoices)
            first=reconcile_receipt(data,proof)
            self.assertEqual(first,reconcile_receipt(data,proof))
            self.assertEqual(frappe.db.count('Sales Invoice'),invoices+1)
            self.assertEqual(frappe.db.count('Payment Entry'),payments+1)
            invoice=frappe.get_doc('Sales Invoice',first['sales_invoice'])
            payment=frappe.get_doc('Payment Entry',first['payment_entry'])
            self.assertEqual((invoice.docstatus,invoice.update_stock,payment.docstatus),(1,0,1))
            self.assertEqual(payment.paid_to,cash.name)
            self.assertEqual(payment.reference_no,'mp-cash:'+data['receipt_id'])
            self.assertEqual(frappe.db.count('Stock Ledger Entry'),stock_entries)
            self.assertEqual(frappe.db.count('Delivery Note'),deliveries)
            changed=dict(data,amount='11.00')
            badproof=hmac.digest(secret.encode(),canonical(changed),'sha256').hex()
            with self.assertRaises(ValueError):reconcile_receipt(changed,badproof)
            # Woo cash must reuse its admitted sale, including a native shipping
            # Item, rather than create a parallel order from the receipt.
            shipping=frappe.get_doc(dict(doctype='Item',item_code='_Test Cash Shipping',
                item_name='Synthetic cash shipping',item_group='_Test Commerce Group',
                stock_uom='Nos',is_stock_item=0)).insert()
            woo_draft=dict(draft,items=list(draft['items'])+[dict(item_code=shipping.name,qty=1,rate='3.00',delivery_date=draft['delivery_date'])])
            commercial=dict(line_totals={'1':'10.00'},shipping='3.00',tax='0.00',destination='native-cash-fixture')
            woo_data=dict(data,provider='woocommerce',site_key='shop-test.danks.store',external_order_id='cash-woo-1',
                receipt_id='00a690c5-616c-4fb0-8050-ea286ad8e217',amount='13.00',commercial=commercial)
            woo_event=dict(schema_version=1,provider='woocommerce',site_key=woo_data['site_key'],
                external_order_id=woo_data['external_order_id'],external_customer_id=None,revision=1,
                status='pending',currency='USD',total='13.00',lines=woo_data['lines'],refunds=[],
                payment_processor='cash',processor_payment_id=None,order_intake_mode='reviewed_mapping',commercial=commercial)
            config['approved_orders']['woocommerce|shop-test.danks.store|cash-woo-1']=dict(approval,reviewed_draft=woo_draft)
            from rootedops_commerce.order_service import stage_order
            with patch.dict(frappe.conf, {'commerce_mapped_zero_tax_fixture':True,'commerce_order_shipping_item':shipping.name}):
                existing=stage_order({'event':woo_event,'reviewed_draft':woo_draft})['sales_order']
                frappe.get_doc('Sales Order',existing).submit()
                count=frappe.db.count('Sales Order')
                proof=hmac.digest(secret.encode(),canonical(woo_data),'sha256').hex()
                posted=reconcile_receipt(woo_data,proof)
                self.assertEqual(posted,reconcile_receipt(woo_data,proof))
                self.assertEqual(posted['sales_order'],existing)
                self.assertEqual(frappe.db.count('Sales Order'),count)
                self.assertEqual(frappe.db.count('Sales Invoice'),invoices+2)
                self.assertEqual(frappe.db.count('Payment Entry'),payments+2)
                self.assertEqual(frappe.db.count('Stock Ledger Entry'),stock_entries)

    def test_operator_classification_from_mushroomprocess(self):
        from datetime import date, timedelta
        from unittest.mock import patch
        import uuid

        from rootedops_commerce import item_tax_review as tax

        code, request = '_Test Commerce Operator Class', str(uuid.uuid4())
        frappe.get_doc(dict(doctype='Item', item_code=code, item_name='Synthetic block', item_group='_Test Commerce Group',
                            stock_uom='Nos', is_stock_item=0)).insert()
        for email, roles in (('tax-operator@example.test', ['Accounts Manager']), ('grower@example.test', ['Stock User'])):
            if not frappe.db.exists('User', email):
                frappe.get_doc(dict(doctype='User', email=email, first_name=email.split('@')[0], send_welcome_email=0,
                                    roles=[dict(role=role) for role in roles])).insert(ignore_permissions=True)
        real = frappe.get_roles

        def as_integration(user=None, *args, **kwargs):  # only the caller is the integration identity
            return real(user, *args, **kwargs) if user else [tax.REQUESTS_ROLE]

        def record(category, operator='tax-operator@example.test', prior='', item=code):
            return tax.record_catalog_classification(item, category, operator, request, '601', prior)

        # Neither a reviewer nor another role may use the integration call; the metadata role may only list.
        for roles in (['Accounts Manager'], [tax.METADATA_ROLE], ['Sales Manager']):
            with patch('frappe.get_roles', return_value=roles), self.assertRaises(frappe.PermissionError):
                record('cultivation_supply')
        with patch('frappe.get_roles', return_value=['Sales Manager']), self.assertRaises(frappe.PermissionError):
            tax.tax_classification_options()
        with patch('frappe.get_roles', return_value=[tax.METADATA_ROLE]):
            self.assertEqual([o['value'] for o in tax.tax_classification_options()], list(tax.OPTIONS))
            with self.assertRaises(frappe.PermissionError):
                tax.catalog_item_classification(code)
        with patch('frappe.get_roles', side_effect=as_integration):
            with self.assertRaises(frappe.PermissionError):  # the integration identity is no reviewer itself
                tax.approve_item_tax(code, 'cultivation_supply', tax.utc_day(), 'Synthetic')
            self.assertIsNone(tax.catalog_item_classification(code)['current'])
            for operator in ('grower@example.test', 'nobody@example.test', ''):
                self.assertEqual('not_authorized', record('cultivation_supply', operator)['code'])
            self.assertEqual('invalid_classification', record('made_up')['code'])
            saved = record('cultivation_supply', 'Tax-Operator@example.test')
            self.assertEqual(('recorded', 'tax-operator@example.test', tax.utc_day()),
                             (saved['status'], saved['review']['reviewer'], saved['review']['effective_from']))
            self.assertIn(request, saved['review']['review_reference'])
            self.assertEqual('unchanged', record('cultivation_supply')['status'])
            self.assertEqual(1, frappe.db.count(tax.DOCTYPE, {'item': code}))
            self.assertEqual('changed_in_erpnext', record('culinary_food', prior='other')['code'])
            # A correction on the same day keeps the first review and starts the next day.
            changed = record('culinary_food', prior=saved['review']['review_id'])
            tomorrow = (date.fromisoformat(tax.utc_day()) + timedelta(days=1)).isoformat()
            self.assertEqual(('recorded', tomorrow), (changed['status'], changed['review']['effective_from']))
            evidence = tax.catalog_item_classification(code)
            self.assertEqual(('cultivation_supply', 'culinary_food'),
                             (evidence['current']['category'], evidence['scheduled']['category']))
            self.assertEqual('change_scheduled', record('ordinary_merchandise', prior=changed['review']['review_id'])['code'])
        self.assertEqual(2, len(tax.item_tax_status(code)['history']))

    def test_native_tax_and_geographic_reviews_authorization_and_reuse(self):
        from datetime import date, timedelta
        from unittest.mock import patch

        from rootedops_commerce.catalog_mapping import sync_channel_mapping
        from rootedops_commerce.geographic_eligibility import ACTIONS, verify_dispatch, evaluate
        from rootedops_commerce.geographic_review import approve_geographic_review
        from rootedops_commerce.item_tax_review import (
            approve_item_tax, channel_item_tax_status, item_tax_status, utc_day, validate_policy_review,
        )

        code = '_Test Commerce Reviews'
        frappe.get_doc(dict(doctype='Item', item_code=code, item_name='Synthetic ordinary Item',
                            item_group='_Test Commerce Group', stock_uom='Nos', is_stock_item=0)).insert()
        self.assertIsNone(item_tax_status(code)['current'])
        with patch('frappe.get_roles', return_value=['Sales Manager']):
            with self.assertRaises(frappe.PermissionError):
                approve_item_tax(code, 'culinary_food', utc_day(), 'Synthetic reviewed label')
            with self.assertRaises(frappe.PermissionError):
                approve_geographic_review(code, utc_day(), 'Synthetic reviewed origin', {})
        review = approve_item_tax(code, 'culinary_food', utc_day(), 'Synthetic reviewed label')
        self.assertEqual(review['reviewer'], frappe.session.user)
        self.assertEqual(review, approve_item_tax(code, 'culinary_food', utc_day(), 'Synthetic reviewed label'))
        for provider, identity in [('woocommerce', '12345'), ('clover', 'synthetic-12345')]:
            sync_channel_mapping(dict(item_code=code, provider=provider, site_key='synthetic',
                                      external_product_id=identity, external_sku=code, ecommerce_id=123))
            self.assertEqual(channel_item_tax_status(provider, 'synthetic', identity)['review']['name'],
                             review['name'])
        tomorrow = (date.fromisoformat(utc_day()) + timedelta(days=1)).isoformat()
        revised = approve_item_tax(code, 'ordinary_merchandise', tomorrow, 'Synthetic second review', review['name'])
        self.assertEqual(revised['prior_review'], review['name'])
        self.assertEqual(item_tax_status(code)['current']['name'], review['name'])
        self.assertEqual(validate_policy_review(dict(item_classes={code: 'grocery_food'}, co_gis=dict(
            item_classifications={code: 623}, item_reviews={code: review['name']})), code, tomorrow), 'grocery_food')
        rules = {action: dict(mode='unrestricted', jurisdictions=[]) for action in ACTIONS}
        geographic = approve_geographic_review(code, utc_day(), 'Synthetic ordinary-product policy', rules)
        accepted = evaluate(code, geographic['policy'], 'shipping', 'US', 'CO', utc_day())
        self.assertEqual(verify_dispatch(code, geographic['policy'], accepted, 'shipping', 'US', 'CO',
                                         utc_day())['status'], 'eligible')
        self.assertEqual(verify_dispatch(code, geographic['policy'], accepted, 'shipping', 'US', 'OR',
                                         utc_day())['reason'], 'fulfillment_destination_changed')
        self.assertEqual(channel_item_tax_status('woocommerce', 'synthetic', '12345')['geographic']['revision'],
                         geographic['revision'])

    def test_checkout_reads_current_identity_and_retained_review(self):
        from unittest.mock import patch

        from rootedops_commerce import item_tax_review as tax
        from rootedops_commerce.catalog_mapping import sync_channel_mapping

        suffix = frappe.generate_hash(length=8)
        codes = [f'_Test Checkout {name} {suffix}' for name in ('Stock', 'Native', 'Known')]
        for code in codes:
            frappe.get_doc(dict(doctype='Item', item_code=code, item_name=code, item_group='_Test Commerce Group',
                                stock_uom='Nos', is_stock_item=0)).insert()
        site = 'synthetic-checkout'
        sync_channel_mapping(dict(item_code=codes[0], provider='woocommerce', site_key=site,
                                  external_product_id='70252', external_sku=codes[0], ecommerce_id=89))
        # Sold directly in WooCommerce: a variation without a MushroomProcess listing.
        frappe.get_doc(dict(doctype='Commerce Channel Mapping', item=codes[1], provider='woocommerce', site_key=site,
                            external_product_id='70300', external_variation_id='70301', external_sku=codes[1])).insert()

        def read(products):
            with patch('frappe.get_roles', return_value=[tax.METADATA_ROLE]):
                return tax.checkout_products(site, frappe.as_json(products), frappe.as_json([codes[2]]))

        first = read(['70252', '70301', '70300', '70999'])
        self.assertEqual(first['products']['70252'], dict(item=codes[0], sku=codes[0], product_id=70252, ecommerce_id=89))
        self.assertEqual(first['products']['70301'], dict(item=codes[1], sku=codes[1], product_id=70300, ecommerce_id=None))
        self.assertIsNone(first['products']['70300'])  # A variable parent is not sellable itself.
        self.assertIsNone(first['products']['70999'])
        self.assertEqual(first['items'][codes[2]], dict(disabled=False, review=None))
        self.assertIsNone(first['items'][codes[0]]['review'])

        review = tax.approve_item_tax(codes[0], 'cultivation_supply', tax.utc_day(), 'Synthetic one-time review')
        state = read(['70252'])['items'][codes[0]]['review']
        self.assertEqual((state['review_id'], state['commercial_class'], state['gis_classification']),
                         (review['name'], 'cultivation_supply', 1))
        evidence = {key: state[key] for key in ('review_id', 'commercial_class', 'gis_classification')}
        self.assertEqual(tax.verify_checkout_review(codes[0], evidence, tax.utc_day()), 'cultivation_supply')
        for item, changed, day in ((codes[1], evidence, tax.utc_day()), (codes[0], evidence, '2020-01-01'),
                                   (codes[0], dict(evidence, commercial_class='grocery_food'), tax.utc_day()),
                                   (codes[0], dict(evidence, review_id='f' * 64), tax.utc_day())):
            with self.assertRaises(ValueError):
                tax.verify_checkout_review(item, changed, day)
        with patch('frappe.get_roles', return_value=['Guest']), self.assertRaises(frappe.PermissionError):
            tax.checkout_products(site, '["70252"]')
