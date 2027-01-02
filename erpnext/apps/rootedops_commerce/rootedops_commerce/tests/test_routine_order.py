"""Synthetic native ERP acceptance for signed channel evidence and routine posting."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import uuid
from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.bank_account.bank_account import get_bank_account_details
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from rootedops_commerce.clover_payment import read_routine_capture, reconcile_capture
from rootedops_commerce.co_gis_policy import dynamic_evidence_id
from rootedops_commerce.diagnostics import commerce_rpc
from rootedops_commerce.external_receipt import canonical
from rootedops_commerce.order_service import stage_order
from rootedops_commerce.routine_cash import post_receipt, read_receipt
from rootedops_commerce.tests.order_worker import as_order_worker, lacking, provision
from rootedops_commerce.worker_access import check
from rootedops_commerce.zero_balance import attach, read_routine_zero_balance

# Every RPC of the worker runs with the worker's own permissions. Administrator would hide a missing grant.
stage_order, reconcile_capture, read_routine_capture, attach, read_routine_zero_balance, post_receipt, read_receipt = map(
    as_order_worker, (stage_order, reconcile_capture, read_routine_capture, attach, read_routine_zero_balance,
                      post_receipt, read_receipt))
worker_access = as_order_worker(check)


class TestRoutineOrder(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        provision()

    def test_commerce_rpc_rolls_back_with_sanitized_diagnostics(self):
        @commerce_rpc
        def operation(payload):
            raise RuntimeError('instance-secret ' + payload)

        with (patch.object(frappe.local, 'request', object(), create=True),
              patch.object(frappe, 'get_request_header', return_value='a' * 32),
              patch.object(frappe.db, 'rollback') as rollback,
              patch.object(frappe, 'clear_messages') as clear_messages,
              patch.object(frappe, 'logger') as logger):
            response = operation('private-payload')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.get_json(),
            dict(
                operation='operation',
                exc_type='RuntimeError',
                correlation='a' * 32,
                status=500,
                retryable=True,
                error_category='transient',
            ),
        )
        rollback.assert_called_once()
        clear_messages.assert_called_once()
        self.assertNotIn('instance-secret', str(logger.mock_calls))
        self.assertNotIn('private-payload', str(logger.mock_calls))

    def test_align_invoice_dates_distinguishes_immediate_vs_credit_terms_and_historical_schedules(self):
        from rootedops_commerce.routine_order import align_invoice_dates

        # 1. Verified immediately paid routine Clover order aligns due_date and schedule to posting_date
        routine_inv = frappe.get_doc({
            'doctype': 'Sales Invoice',
            'posting_date': '2026-12-15',
            'due_date': '2027-01-15',
            'payment_schedule': [{'due_date': '2026-12-15'}, {'due_date': '2027-01-15'}],
        })
        align_invoice_dates(routine_inv, '2026-12-16', immediate_payment=True)
        self.assertEqual(routine_inv.posting_date, '2026-12-16')
        self.assertEqual(routine_inv.due_date, '2026-12-16')
        self.assertEqual(routine_inv.set_posting_time, 1)
        self.assertEqual([t.due_date for t in routine_inv.payment_schedule], ['2026-12-16', '2026-12-16'])

        # 2. Non-routine / credit-terms / historical invoice preserves future due_date and schedules >= posting_date
        terms_inv = frappe.get_doc({
            'doctype': 'Sales Invoice',
            'posting_date': '2026-12-15',
            'due_date': '2027-01-15',
            'payment_schedule': [{'due_date': '2026-12-31'}, {'due_date': '2027-01-15'}],
        })
        align_invoice_dates(terms_inv, '2026-12-16', immediate_payment=False)
        self.assertEqual(terms_inv.posting_date, '2026-12-16')
        self.assertEqual(terms_inv.due_date, '2027-01-15')
        self.assertEqual([t.due_date for t in terms_inv.payment_schedule], ['2026-12-31', '2027-01-15'])

        # 3. Non-routine / cash / zero-balance / credit-note with local-clock due_date < posting_date
        # clamps ONLY the earlier date up to posting_date while preserving later installments
        boundary_inv = frappe.get_doc({
            'doctype': 'Sales Invoice',
            'posting_date': '2026-12-15',
            'due_date': '2026-12-15',
            'payment_schedule': [{'due_date': '2026-12-15'}, {'due_date': '2026-12-30'}],
        })
        align_invoice_dates(boundary_inv, '2026-12-16', immediate_payment=False)
        self.assertEqual(boundary_inv.posting_date, '2026-12-16')
        self.assertEqual(boundary_inv.due_date, '2026-12-16')
        self.assertEqual([t.due_date for t in boundary_inv.payment_schedule], ['2026-12-16', '2026-12-30'])

    def test_paid_and_promotional_checkout(self):
        def make(doctype, **fields):
            return frappe.get_doc(dict(doctype=doctype, **fields)).insert()

        day = today()
        year = date.fromisoformat(day).year
        if not frappe.db.exists('Fiscal Year', {'year_start_date': ('<=', day),
                                                'year_end_date': ('>=', day), 'disabled': 0}):
            make('Fiscal Year', year=f'Synthetic Routine {year}', year_start_date=f'{year}-01-01',
                 year_end_date=f'{year}-12-31')
        if not frappe.db.exists('Warehouse Type', 'Transit'):
            fields = {'name': 'Transit'}
            autoname = frappe.get_meta('Warehouse Type').autoname or ''
            if autoname.startswith('field:'):
                fields[autoname.split(':', 1)[1]] = 'Transit'
            make('Warehouse Type', **fields)
        if not frappe.db.exists('Party Type', 'Customer'):
            make('Party Type', party_type='Customer', account_type='Receivable')
        if not frappe.db.exists('Item Group', 'All Item Groups'):
            make('Item Group', item_group_name='All Item Groups', is_group=1)
        if not frappe.db.exists('UOM', 'Nos'):
            make('UOM', uom_name='Nos', must_be_whole_number=1)
        run_id = frappe.generate_hash(length=5)
        company = make('Company', company_name='Synthetic Routine Company ' + run_id, abbr=run_id.upper(),
                       default_currency='USD', country='United States', chart_of_accounts='Standard')
        customer = make('Customer', customer_name='Synthetic Routine Guest ' + run_id, customer_type='Individual')
        # Shop customers have both, and ERPNext reads them again while it submits.
        make('Contact', first_name='Synthetic', email_ids=[dict(email_id='synthetic@example.com', is_primary=1)],
             phone_nos=[dict(phone='5555550100', is_primary_phone=1)], links=[dict(link_doctype='Customer', link_name=customer.name)])
        if not frappe.db.exists('Address Template', {'is_default': 1}):
            make('Address Template', country='United States', is_default=1, template='{{ address_line1 }}')
        make('Address', address_title='Synthetic Routine', address_type='Billing', address_line1='1 Fixture Road', city='Fixture',
             state='Colorado', country='United States', pincode='80000', is_primary_address=1, is_shipping_address=1,
             links=[dict(link_doctype='Customer', link_name=customer.name)])
        price = make('Price List', price_list_name='Synthetic Routine USD ' + run_id, currency='USD', selling=1, enabled=1)
        item = make('Item', item_code='SYN-ROUTINE-FOOD-' + run_id, item_name='Synthetic Routine Food',
                    item_group='All Item Groups', stock_uom='Nos', is_stock_item=0)
        freight = make('Item', item_code='SYN-ROUTINE-FREIGHT-' + run_id, item_name='Synthetic Routine Freight',
                       item_group='All Item Groups', stock_uom='Nos', is_stock_item=0)
        parent = frappe.db.get_value('Account', {'company': company.name, 'root_type': 'Asset', 'is_group': 1})
        cash_box = make('Account', account_name='Synthetic Cash Box', parent_account=parent,
                        company=company.name, account_type='Cash', account_currency='USD')
        clearing = make('Account', account_name='Synthetic Routine Clearing', parent_account=parent,
                        company=company.name, account_type='Bank', account_currency='USD')
        # A second, simulated processor clears into its own account and signs with its own key.
        second_clearing = make('Account', account_name='Synthetic Second Clearing', parent_account=parent,
                               company=company.name, account_type='Bank', account_currency='USD')
        liabilities = frappe.db.get_value('Account', {'company': company.name, 'root_type': 'Liability', 'is_group': 1})
        # As in production: the company has a default bank account. ERPNext's get_payment_entry puts it on every payment,
        # also on cash, and reads it with the caller's rights. The order worker has none for bank details.
        checking = make('Account', account_name='Synthetic Checking', parent_account=parent,
                        company=company.name, account_type='Bank', account_currency='USD')
        bank = make('Bank Account', account_name='Synthetic Checking ' + run_id, bank=make('Bank', bank_name='Synthetic Bank ' + run_id).name,
                    is_company_account=1, is_default=1, company=company.name, account=checking.name)
        with self.assertRaises(frappe.PermissionError):
            as_order_worker(get_bank_account_details)(bank.name)
        tax_account = make('Account', account_name='Synthetic Municipal Tax', parent_account=liabilities,
                           company=company.name, account_type='Tax', account_currency='USD')
        start, stop = f'{year}-01-01', f'{year}-12-31'
        dates = dict(valid_from=start, valid_through=stop)
        site_key = f'synthetic-routine-{run_id}.invalid'
        policy = dict(**dates, enabled=True, version=1, policy_id='routine-fixture-v1',
                      erp_site=frappe.local.site, site_key=site_key, company=company.name,
                      selling_price_list=price.name, guest_customer=customer.name, max_order_total='20.00',
                      merchant_id='SYNTHETIC-ROUTINE', clearing_account=clearing.name, tax_policy_id='tax-fixture-v1',
                      posting_date_basis='same_utc_checkout_and_paid_day',
                      processors={'simulated': dict(merchant_id='SECOND-MERCHANT', clearing_account=second_clearing.name)},
                      zero_promotion=dict(enabled=True, review_reference='SYNTHETIC-PROMO-REVIEW',
                                          items=[item.name], coupon_codes=['approved-free'], max_discount='10.00'))
        tax = dict(**dates, enabled=True, version=2, policy_id='tax-fixture-v1', shipping_item=freight.name,
                   destinations={'synthetic-address': dict(**dates, evidence_id='synthetic-jurisdiction',
                       rates={}, rounding='line', shipping_methods=['flat_rate:17'], source_references=['synthetic-source'],
                       freight_review_reference='synthetic-freight-review',
                       retail_delivery_fee=dict(disposition='not_due', review_reference='synthetic-fee-review'),
                       classes={key: dict(rate_ids=[], zero_reason='synthetic-review')
                                         for key in ('grocery_food', 'shipping')})})
        tax_rate = dict(level='municipal', authority='Synthetic Municipality',
                        jurisdiction_id='synthetic-municipal', account_head=tax_account.name)
        tax['destinations']['synthetic-taxed-address'] = dict(tax['destinations']['synthetic-address'],
            classes={'grocery_food': {'rate_ids': ['8']}, 'shipping': {'rate_ids': [], 'zero_reason': 'synthetic-review'}},
            rates={'8': dict(tax_rate, rate_percent='5')})
        tax['destinations']['synthetic-taxed-freight'] = dict(tax['destinations']['synthetic-taxed-address'],
            classes={'grocery_food': {'rate_ids': ['8']}, 'shipping': {'rate_ids': ['8']}})
        secret = 'synthetic-routine-secret-for-tests-only'
        checkout_secret = 'synthetic-prepayment-secret-for-native-test'
        second_secret = 'synthetic-second-processor-evidence-key'
        cfg = dict(commerce_order_integration_enabled=True, commerce_routine_order=policy,
                   commerce_order_shipping_item=freight.name,
                   commerce_channel_tax_policy=tax, commerce_tax_item_class_map={item.name: 'grocery_food', freight.name: 'shipping'},
                   commerce_channel_tax_evidence_key=secret, commerce_checkout_tax_evidence_key=checkout_secret,
                   commerce_cash_accounting=dict(enabled=False, evidence_hmac=secret),
                   commerce_clover_capture_pilot=dict(enabled=True, evidence_hmac=secret,
                       merchant_id=policy['merchant_id'], company=company.name, clearing_account=clearing.name),
                   commerce_capture_processors={'simulated': dict(
                       enabled=True, merchant_id='SECOND-MERCHANT', environment='sandbox', reference_type='simulated_payment',
                       evidence_hmac=second_secret, company=company.name, clearing_account=second_clearing.name)})

        def sign(data):
            key = second_secret if data.get('processor') == 'simulated' else secret
            return hmac.digest(key.encode(), canonical(data), 'sha256').hex()

        with patch.dict(frappe.conf, cfg):
            for number, net, shipping, coupon in (
                ('9801', '10.00', '0.00', None),
                ('9802', '7.00', '0.00', 'approved-discount'),
                ('9803', '0.00', '2.00', 'approved-discount'),
                ('9804', '0.00', '0.00', 'approved-free'),
                ('9805', '0.00', '2.00', 'approved-discount'),
                ('9806', '0.00', '0.00', 'approved-gift'),
                ('9807', '0.00', '0.00', 'approved-gift'),
                ('9808', '10.00', '2.00', None),
                ('9809', '10.00', '0.00', None),
                ('9810', '10.00', '0.00', None),  # The same taxed order, to be paid in cash
                ('9811', '10.00', '0.00', None),  # Unseen jurisdiction resolved dynamically via standing routing (#342)
            ):
                # Cash is usually paid days after the order. The receipt still posts on the day it was received.
                day = max(start, add_days(today(), -3)) if number == '9810' else today()
                gift = number in ('9806', '9807')
                zero = number == '9804' or gift
                total = {'9801': '10.00', '9802': '7.35', '9803': '2.00', '9804': '0.00', '9805': '2.10',
                         '9806': '0.00', '9807': '0.00', '9808': '12.00', '9809': '10.35', '9810': '10.35',
                         '9811': '10.25'}[number]
                cash = number == '9810'
                dynamic_unseen = number == '9811'
                dynamic = number == '9809' or cash or dynamic_unseen
                taxed = number == '9802' or dynamic
                freight_taxed = number == '9805'
                merchandise_tax = '0.25' if dynamic_unseen else ('0.35' if taxed else '0.00')
                freight_tax = '0.10' if freight_taxed else '0.00'
                tax_amount = '0.10' if freight_taxed else merchandise_tax
                address = ('synthetic-taxed-freight' if freight_taxed else
                           'synthetic-taxed-address' if taxed else 'synthetic-address')
                payment = None if zero or cash else 'synthetic-charge-' + run_id + '-' + number
                event = dict(provider='woocommerce', site_key=site_key, external_order_id=number, revision=1,
                             event_id=hashlib.sha256(number.encode()).hexdigest(),
                             order_intake_mode='reviewed_mapping', payment_processor='no_payment_required' if zero else 'cash' if cash else 'simulated' if number == '9801' else 'clover',
                             currency='USD', total=total, external_customer_id=None, refunds=[], status='processing',
                             processor_payment_id=payment, source_created_gmt=day + 'T10:00:00',
                             commercial=dict(line_totals={'1': net}, line_subtotals={'1': '10.00'}, shipping=shipping,
                                             tax=tax_amount, destination='synthetic-destination'),
                             lines=[dict(line_id='1', erp_item_code=item.name, quantity=1)])
                if zero:
                    event['commercial_sha256'] = 'a' * 64
                    event['commercial']['zero_balance_discount'] = dict(line_subtotals={'1': '10.00'})
                quote = dict(schema_version=2, provider='woocommerce', site_key=site_key, source_order=number,
                             revision=1, source_event=event['event_id'], policy_id=tax['policy_id'], currency='USD',
                             channel='shipping', shipping_method='flat_rate:17', location_ref='synthetic-destination',
                             address_ref=address,
                             policy_sha256=hashlib.sha256(canonical(tax)).hexdigest(),
                             jurisdiction_evidence='synthetic-jurisdiction',
                             responsibility=dict(calculator='channel', collector='merchant', holder='merchant',
                                                 remitter='merchant', settlement_recipient='merchant', tax_in_settlement=True),
                             tax_total=tax_amount, calculated_total=total, payment_reference=payment,
                             paid_at_gmt=None if cash else day + 'T11:00:00', promotion_digest=event.get('commercial_sha256'),
                             promotion_codes=[coupon] if coupon else [], components=[], lines=[
                                dict(kind='merchandise', line_id='1', item_code=item.name, tax_class='grocery_food',
                                     quantity=1, subtotal='10.00', line_total=net, tax=merchandise_tax,
                                     rate_allocations={'8': merchandise_tax} if taxed else {},
                                     zero_reason='zero_net_amount' if net == '0.00' else 'synthetic-review'),
                                dict(kind='shipping', line_id='2', item_code=freight.name, tax_class='shipping',
                                     quantity=1, subtotal=shipping, line_total=shipping, tax=freight_tax,
                                     rate_allocations={'8': freight_tax} if freight_taxed else {},
                                     zero_reason='zero_net_amount' if shipping == '0.00' else 'synthetic-review')])
                if taxed or freight_taxed:
                    quote['components'] = [dict(**tax_rate, rate_id='8', merchandise_tax=merchandise_tax,
                                                shipping_tax=freight_tax, tax_amount=tax_amount)]
                if dynamic:
                    from rootedops_commerce.co_gis_policy import authority_id, rate_key
                    address_ref = 'c' * 64
                    rule = tax['destinations']['synthetic-address']
                    tax['item_classes'] = {item.name: 'grocery_food', freight.name: 'shipping'}
                    if dynamic_unseen:
                        state_id = authority_id('Colorado')
                        city_name = 'Synthetic Unseen Town'
                        city_id = authority_id(city_name)
                        rk = rate_key('municipal:' + city_id, 'Sales', '0.025')
                        tax['co_gis'] = dict(
                            rule=rule, item_classifications={item.name: 623}, authorities={},
                            dynamic_jurisdictions=dict(
                                enabled=True, version=1, review_reference='synthetic-standing-dynamic-v1',
                                collection_scope=dict(
                                    state='CO', allowed_levels=['state', 'county', 'municipal', 'special_district'],
                                    allowed_tax_types=['Sales', 'Grocery'], require_state_row=True,
                                ),
                                administration_metadata=dict(
                                    mode='upstream_or_cache',
                                    max_cache_age_days=14,
                                    default_by_level=dict(
                                        state='state_administered', county='state_administered',
                                        municipal='unmatched', special_district='state_administered',
                                    ),
                                    blocked_jurisdictions={},
                                ),
                                liability_routing=dict(
                                    by_route=dict(
                                        state_administered=dict(
                                            enabled=True,
                                            Sales=tax_account.name, Grocery=tax_account.name,
                                            remittance_channel='colorado_revenue_online',
                                        ),
                                    ),
                                ),
                            ),
                        )
                        quote['lines'][0]['rate_allocations'] = {'91': '0.25'}
                        quote.update(
                            address_ref=address_ref,
                            co_gis_rate_ids={rk: '91'},
                            co_gis_admin=dict(
                                version=1,
                                source='cdor_metadata_cache',
                                cache_sha256='f' * 64,
                                generated_at=day + 'T00:00:00Z',
                                valid_from=start,
                                valid_through=stop,
                                sources=dict(
                                    dr1002=dict(sha256='1' * 64, record_count=235),
                                    suts=dict(sha256='2' * 64, record_count=63),
                                ),
                                classifications={
                                    'municipal:' + city_id: dict(
                                        name=city_name, route='state_administered',
                                        effective_from=start, effective_through=stop,
                                        origin='cdor_metadata_cache',
                                    ),
                                },
                            ),
                            components=[dict(
                                rate_id='91', level='municipal', authority=city_name,
                                jurisdiction_id=city_id, account_head=tax_account.name,
                                merchandise_tax='0.25', shipping_tax='0.00', tax_amount='0.25',
                                rate_percent='2.500', tax_type='Sales', location_code='03-0097',
                                effective_date=day, administration_route='state_administered',
                                remittance_channel='colorado_revenue_online',
                            )],
                            policy_sha256=hashlib.sha256(canonical(tax)).hexdigest(),
                            co_gis=dict(version=1, provider='co-ttr', dataset='co-ttr-current-v1',
                                        address_ref=address_ref, day=day, determinations={'623': dict(
                                            location_code='03-0097', classification_id=623, total_rate='0.025',
                                            record_id='sha256:' + 'e' * 64, taxes=[
                                                dict(level='state', id=state_id, name='Colorado', answer='exempt',
                                                     tax_type='Sales', rate='0.029'),
                                                dict(level='municipal', id=city_id, name=city_name,
                                                     answer='taxable', tax_type='Sales', rate='0.025')])}),
                        )
                    else:
                        state_id, city_id = 'a' * 32, 'b' * 32
                        tax['co_gis'] = dict(rule=rule, item_classifications={item.name: 623}, authorities={
                            'state:' + state_id: dict(name='Colorado', tax_types={}),
                            'municipal:' + city_id: dict(name='Synthetic Municipality', tax_types={
                                'Grocery': dict(account_head=tax_account.name, rate_ids={'0.0346': '8'})}),
                        })
                        quote.update(address_ref=address_ref,
                                     components=[dict(**dict(tax_rate, jurisdiction_id=city_id), rate_id='8',
                                                      merchandise_tax='0.35', shipping_tax='0.00', tax_amount='0.35')],
                                     policy_sha256=hashlib.sha256(canonical(tax)).hexdigest(),
                                     co_gis=dict(version=1, provider='co-ttr', dataset='co-ttr-current-v1',
                                                 address_ref=address_ref, day=day, determinations={'623': dict(
                                                     location_code='00-0100', classification_id=623, total_rate='0.0346',
                                                     record_id='sha256:' + 'd' * 64, taxes=[
                                                         dict(level='state', id=state_id, name='Colorado', answer='exempt',
                                                              tax_type='Sales', rate='0.029'),
                                                         dict(level='municipal', id=city_id, name='Synthetic Municipality',
                                                              answer='taxable', tax_type='Grocery', rate='0.0346')])}))
                    # The policy does not list this Item; the signed ERP review supplies its classification.
                    from rootedops_commerce.item_tax_review import approve_item_tax
                    if not cash and not dynamic_unseen:  # The review of the previous order still applies.
                        # Reviewed at the start of the year, so it covers the order that is a few days old.
                        with patch('rootedops_commerce.item_tax_review.utc_day', return_value=start):
                            review = approve_item_tax(item.name, 'culinary_food', start, 'Synthetic checkout review')
                    tax['item_classes'].pop(item.name)
                    tax['co_gis']['item_classifications'].clear()
                    quote.update(policy_sha256=hashlib.sha256(canonical(tax)).hexdigest(), item_tax={item.name: dict(
                        review_id=review['name'], commercial_class='grocery_food', gis_classification=623)})
                    quote['lines'][0].update(zero_reason='rounded_zero', tax_outcome='positive_tax')
                    quote['lines'][1].update(tax_outcome='zero_taxable_base')
                    quote.update(merchant_id='synthetic-seller', rounding='line', fee_disposition='not_due')
                if number == '9808':
                    policy.pop('gift_only', None)
                    tax.update(prepayment_required=True, merchant_id='synthetic-seller', no_collection={'OR': {
                        **tax['destinations']['synthetic-address'], 'determination': 'reviewed_no_obligation',
                        'review_reference': 'synthetic-nexus-approval', 'covers_local_obligations': True,
                        'classes': {},
                    }})
                    quote.update(collection_status='no_collection', nexus_state='OR', merchant_id='synthetic-seller',
                                 rounding='line', fee_disposition='not_due',
                                 policy_sha256=hashlib.sha256(canonical(tax)).hexdigest())
                    quote['responsibility'].update(collector='none', holder='none', remitter='none',
                                                   tax_in_settlement=False)
                    for line in quote['lines']:
                        line.update(zero_reason='no_collection_obligation', tax_outcome='no_collection')
                if number == '9808' or dynamic:
                    excluded = {'revision', 'source_event', 'payment_reference', 'paid_at_gmt', 'promotion_digest'}
                    basis = {key: value for key, value in quote.items() if key not in excluded}
                    paid = int(datetime.fromisoformat(day + 'T11:00:00').replace(tzinfo=timezone.utc).timestamp())
                    prepayment = dict(version=2 if cash else 1, **({'tender': 'cash'} if cash else {}), site_key=site_key, merchant_id='synthetic-seller',
                                      order_id=int(number), policy_sha256=quote['policy_sha256'],
                                      snapshot_sha256='b' * 64, issued_at=paid - 1, expires_at=paid + 30,
                                      determination_sha256=hashlib.sha256(canonical(basis)).hexdigest())
                    quote['prepayment'] = dict(proof=prepayment,
                        signature=hmac.digest(checkout_secret.encode(), canonical(prepayment), 'sha256').hex())
                quote['quote_id'] = hashlib.sha256(canonical(quote)).hexdigest()
                rows = [dict(item_code=item.name, qty=1, rate=net)]
                if shipping != '0.00':
                    rows.append(dict(item_code=freight.name, qty=1, rate=shipping))
                draft = dict(company=company.name, customer=customer.name, selling_price_list=price.name,
                             currency='USD', conversion_rate=1, transaction_date=day, delivery_date=day,
                             ignore_pricing_rule=1, docstatus=0, items=rows,
                             taxes=[dict(charge_type='Actual', account_head=tax_account.name,
                                         description='Synthetic municipal tax', tax_amount=tax_amount)] if taxed or freight_taxed else [])
                packet = dict(event=dict(event, tax_quote=quote), reviewed_draft=draft,
                              channel_tax_signature=sign(quote), routine=True)
                if gift:
                    policy.update(gift_only=True, owner_distribution=dict(
                        review_reference='SYNTHETIC-WITHDRAWAL-REVIEW', coupon_code='approved-gift',
                        items=[item.name], max_discount='10.00',
                        destinations={address: 'synthetic-jurisdiction'}))
                    packet['gift_only'] = True
                    with patch.dict(policy['owner_distribution'], {'destinations': {}}):
                        with self.assertRaisesRegex(ValueError, 'reviewed owner-distribution policy'):
                            stage_order(packet)
                if zero and not gift:
                    with patch.dict(policy, {'zero_promotion': dict(policy['zero_promotion'], coupon_codes=['unrelated'])}):
                        with self.assertRaisesRegex(ValueError, 'reviewed promotional policy'):
                            stage_order(packet)
                if number == '9801':
                    from rootedops_commerce.routine_order import CommerceAdmissionLimitError

                    with patch.dict(policy, max_order_total='9.99'):
                        with self.assertRaises(CommerceAdmissionLimitError):
                            stage_order(packet)
                if dynamic and not cash:
                    from rootedops_commerce.order_service import CommerceTaxClassError

                    with patch('rootedops_commerce.item_tax_review.verify_checkout_review', side_effect=ValueError('differs')):
                        with self.assertRaises(CommerceTaxClassError):
                            stage_order(packet)
                if cash:
                    with self.assertRaisesRegex(ValueError, 'routine cash policy'):
                        stage_order(packet)
                    policy['cash'] = dict(enabled=True, review_reference='SYNTHETIC-CASH-REVIEW',
                                          cash_account=cash_box.name, max_order_total='20.00')
                    from rootedops_commerce.routine_order import CommerceAdmissionLimitError

                    with patch.dict(policy['cash'], max_order_total='10.34'):
                        with self.assertRaises(CommerceAdmissionLimitError):
                            stage_order(packet)
                result = stage_order(packet)
                if cash:
                    self.assertEqual(stage_order(packet)['sales_order'], result['sales_order'])
                    self.check_cash(packet, result, policy, company, cash_box, tax_account, sign)
                    continue
                self.assertEqual(frappe.db.get_value('Sales Order', result['sales_order'], 'docstatus'), 0)
                if zero:
                    proof = dict(event, routine_policy_id=policy['policy_id'], channel_tax_evidence=quote)
                    before = frappe.db.count('Payment Entry', {'company': company.name})
                    self.assertEqual(read_routine_zero_balance(proof, allow_missing=True),
                                     {'status': 'not_posted'})
                    first = attach(proof)
                    self.assertEqual(first['treatment'], 'owner_distribution' if gift else 'promotional_expense')
                    self.assertEqual(first, attach(proof))
                    self.assertEqual(first, read_routine_zero_balance(proof))
                    self.assertEqual(before, frappe.db.count('Payment Entry', {'company': company.name}))
                    if gift:
                        from rootedops_commerce.contract import mapping_key
                        from rootedops_commerce.routine_order import allow_shipment

                        state = frappe.get_doc('Commerce Order State',
                                               mapping_key('woocommerce', site_key, number))
                        order = frappe.get_doc('Sales Order', result['sales_order'])
                        next_policy = dict(policy, policy_id='routine-successor', tax_policy_id='tax-successor')
                        with patch.dict(frappe.conf, commerce_routine_order=next_policy,
                                        commerce_routine_order_history={}):
                            self.assertFalse(allow_shipment(state, order))
                        with patch.dict(frappe.conf, commerce_routine_order=next_policy,
                                        commerce_routine_order_history={policy['policy_id']: dict(policy)}):
                            self.assertTrue(allow_shipment(state, order))
                            with self.assertRaisesRegex(ValueError, 'Checkout evidence does not belong'):
                                read_routine_zero_balance(proof)
                else:
                    proof = dict(provider='woocommerce', site_key=site_key, external_order_id=number,
                                 routine_policy_id=policy['policy_id'], source_revision=1,
                                 channel_quote_id=quote['quote_id'], merchant_id=policy['merchant_id'],
                                 payment_id=payment, posting_date=day, processor='clover',
                                 provider_environment='sandbox', verification='verified_adapter', state='captured',
                                 processor_reference_type='clover_ecommerce_charge', refunded_amount='0.00',
                                 captured_amount=total, currency='USD')
                    if number == '9801':
                        proof.update(processor='simulated', merchant_id='SECOND-MERCHANT',
                                     processor_reference_type='simulated_payment')
                        for change in (dict(processor='unknown'), dict(merchant_id=policy['merchant_id']),
                                       dict(processor_reference_type='clover_ecommerce_charge'),
                                       dict(provider_environment='production')):
                            with self.assertRaises(ValueError):
                                reconcile_capture(json.dumps(proof | change), sign(proof | change))
                    self.assertEqual(read_routine_capture(json.dumps(proof), sign(proof), allow_missing=True),
                                     {'status': 'not_posted'})
                    first = reconcile_capture(json.dumps(proof), sign(proof))
                    self.assertEqual(first, reconcile_capture(json.dumps(proof), sign(proof)))
                    self.assertEqual(first, read_routine_capture(json.dumps(proof), sign(proof)))
                    invoice = frappe.get_doc('Sales Invoice', first['sales_invoice'])
                    self.assertEqual(float(invoice.grand_total), float(total))
                    captured = frappe.get_doc('Payment Entry', first['payment_entry'])
                    self.assertEqual((captured.paid_to, float(captured.received_amount), float(invoice.outstanding_amount)),
                                     (second_clearing.name if number == '9801' else clearing.name, float(total), 0.0))
                    self.assertFalse(captured.bank_account or captured.bank or captured.bank_account_no)
                    if taxed or freight_taxed:
                        self.assertEqual([(row.account_head, float(row.tax_amount)) for row in invoice.taxes],
                                         [(tax_account.name, float(tax_amount))])
                        entries = frappe.get_all('GL Entry', filters=dict(
                            voucher_type='Sales Invoice', voucher_no=invoice.name, account=tax_account.name,
                            is_cancelled=0), fields=['debit', 'credit'])
                        self.assertEqual(sum(float(row.credit) - float(row.debit) for row in entries),
                                         float(tax_amount))

    def check_cash(self, packet, staged, policy, company, cash_box, tax_account, sign):
        """The staged order stays an unpaid draft until exactly one signed operator receipt posts it."""
        event, count = packet['event'], lambda doctype: frappe.db.count(doctype, {'company': company.name})
        self.assertEqual(frappe.db.get_value('Sales Order', staged['sales_order'], 'docstatus'), 0)
        self.assertFalse(staged.get('sales_invoice') or staged.get('payment_entry'))
        now = datetime.now(timezone.utc)
        receipt = dict(provider='woocommerce', site_key=event['site_key'], external_order_id=event['external_order_id'],
                       processor='cash', state='received', verification='mp_operator_receipt',
                       receipt_id=str(uuid.uuid4()), amount=event['total'], currency='USD', received_at=now.isoformat(),
                       operator='synthetic-operator', sales_order=staged['sales_order'], source_revision=1,
                       routine_policy_id=policy['policy_id'])
        if os.environ.get('COMMERCE_POSTING_HTTP') == '1':
            from rootedops_commerce.tests import posting_http
            posting_http.keep(receipt, sign(receipt), dict(frappe.conf))  # posting_http.main continues in a new process
        before = count('Sales Invoice'), count('Payment Entry')
        with self.assertRaisesRegex(ValueError, 'not authenticated'):
            post_receipt(json.dumps(receipt), sign(dict(receipt, amount='1.00')))
        for change in (dict(amount='10.00'), dict(source_revision=2), dict(sales_order='SYNTHETIC-OTHER'),
                       dict(verification='woocommerce_status'), dict(state='processing'), dict(operator='system'),
                       dict(received_at=(now + timedelta(hours=1)).isoformat()), dict(routine_policy_id='other-policy')):
            with self.subTest(change), self.assertRaises(ValueError):
                post_receipt(json.dumps(dict(receipt, **change)), sign(dict(receipt, **change)))
        with patch.dict(policy['cash'], cash_account=tax_account.name), self.assertRaisesRegex(ValueError, 'cash account'):
            post_receipt(json.dumps(receipt), sign(receipt))
        self.assertEqual((count('Sales Invoice'), count('Payment Entry')), before)
        self.assertEqual(frappe.db.get_value('Sales Order', staged['sales_order'], 'docstatus'), 0)

        self.assertEqual(read_receipt(json.dumps(receipt), sign(receipt), allow_missing=True), {'status': 'not_posted'})
        # A missing permission refuses the receipt without any financial effect, is named, and is repaired in place.
        for doctype, flag in (('Account', 'read'), ('Commerce External Receipt', 'create'), ('Sales Order', 'submit'),
                              ('Sales Order', 'write'), ('Sales Invoice', 'write'), ('Sales Invoice', 'submit'),
                              ('Payment Entry', 'write'), ('Payment Entry', 'submit'), ('Company', 'select')):
            with self.subTest(doctype=doctype, flag=flag):
                with lacking(doctype, flag):
                    self.assertEqual(worker_access()['missing'], [f'{doctype}:{flag}'])
                    self.assertEqual(read_receipt(json.dumps(receipt), sign(receipt), allow_missing=True), {'status': 'not_posted'})
                    if doctype == 'Company':
                        continue  # Named above. Earlier ERPNext 16 releases do not enforce it while posting.
                    frappe.db.savepoint('refused')
                    with self.assertRaises(frappe.PermissionError):
                        post_receipt(json.dumps(receipt), sign(receipt))
                    frappe.db.rollback(save_point='refused')
                self.assertEqual((count('Sales Invoice'), count('Payment Entry')), before)
                self.assertEqual(frappe.db.get_value('Sales Order', staged['sales_order'], 'docstatus'), 0)
        self.assertEqual(worker_access(), dict(ready=True, missing=[], user_permissions_on=[], dedicated_role=True))
        # The customer pays after the policies were renewed.
        renewed = dict(policy, policy_id='routine-renewed', tax_policy_id='tax-renewed')
        later = dict(receipt, routine_policy_id='routine-renewed')
        with patch.dict(frappe.conf, commerce_routine_order=renewed, commerce_routine_order_history={}):
            with self.assertRaisesRegex(ValueError, 'Retained routine'):
                post_receipt(json.dumps(later), sign(later))
        with patch.dict(frappe.conf, commerce_routine_order=renewed,
                        commerce_routine_order_history={policy['policy_id']: dict(policy)}):
            first = post_receipt(json.dumps(later), sign(later))
        self.assertEqual(first, post_receipt(json.dumps(receipt), sign(receipt)))
        self.assertEqual(first, read_receipt(json.dumps(receipt), sign(receipt)))
        self.assertEqual((count('Sales Invoice'), count('Payment Entry')), (before[0] + 1, before[1] + 1))
        invoice, payment = (frappe.get_doc('Sales Invoice', first['sales_invoice']),
                            frappe.get_doc('Payment Entry', first['payment_entry']))
        # The UTC day of the receipt, but never before the order, which this fixture dates in the site's timezone.
        ordered = str(frappe.db.get_value('Sales Order', staged['sales_order'], 'transaction_date'))
        day = max(ordered, now.date().isoformat())
        self.assertEqual((float(invoice.grand_total), float(invoice.outstanding_amount), str(invoice.posting_date),
                          str(payment.posting_date)), (10.35, 0.0, day, day))
        self.assertEqual([(row.account_head, float(row.tax_amount)) for row in invoice.taxes], [(tax_account.name, 0.35)])
        self.assertEqual((payment.paid_to, float(payment.received_amount), payment.reference_no),
                         (cash_box.name, 10.35, 'mp-cash:' + receipt['receipt_id']))
        self.assertFalse(payment.bank_account or payment.bank or payment.bank_account_no)  # cash is not in the default bank
        other = dict(receipt, receipt_id=str(uuid.uuid4()))
        with self.assertRaisesRegex(ValueError, 'financial effects'):
            post_receipt(json.dumps(other), sign(other))
        self.assertEqual(count('Payment Entry'), before[1] + 1)

    def test_dynamic_co_gis_pickup_and_local_delivery_without_rule_evidence_id(self):
        """Production co_gis.rule omits evidence_id; pickup & local delivery must stage and post GL cleanly."""
        def make(doctype, **fields):
            return frappe.get_doc(dict(doctype=doctype, **fields)).insert()

        day = today()
        year = date.fromisoformat(day).year
        if not frappe.db.exists('Fiscal Year', {'year_start_date': ('<=', day),
                                                'year_end_date': ('>=', day), 'disabled': 0}):
            make('Fiscal Year', year=f'Synthetic CO {year}', year_start_date=f'{year}-01-01',
                 year_end_date=f'{year}-12-31')
        if not frappe.db.exists('Warehouse Type', 'Transit'):
            fields = {'name': 'Transit'}
            autoname = frappe.get_meta('Warehouse Type').autoname or ''
            if autoname.startswith('field:'):
                fields[autoname.split(':', 1)[1]] = 'Transit'
            make('Warehouse Type', **fields)
        if not frappe.db.exists('Party Type', 'Customer'):
            make('Party Type', party_type='Customer', account_type='Receivable')
        if not frappe.db.exists('Item Group', 'All Item Groups'):
            make('Item Group', item_group_name='All Item Groups', is_group=1)
        if not frappe.db.exists('UOM', 'Nos'):
            make('UOM', uom_name='Nos', must_be_whole_number=1)

        run_id = frappe.generate_hash(length=5)
        company = make('Company', company_name='Synthetic CO Company ' + run_id, abbr=run_id.upper(),
                       default_currency='USD', country='United States', chart_of_accounts='Standard')
        customer = make('Customer', customer_name='Synthetic CO Guest ' + run_id, customer_type='Individual')
        price = make('Price List', price_list_name='Synthetic CO USD ' + run_id, currency='USD', selling=1, enabled=1)
        item = make('Item', item_code='SYN-CO-FOOD-' + run_id, item_name='Synthetic CO Grocery',
                    item_group='All Item Groups', stock_uom='Nos', is_stock_item=0)
        freight = make('Item', item_code='SYN-CO-FREIGHT-' + run_id, item_name='Synthetic CO Freight',
                       item_group='All Item Groups', stock_uom='Nos', is_stock_item=0)
        parent_asset = frappe.db.get_value('Account', {'company': company.name, 'root_type': 'Asset', 'is_group': 1})
        clearing = make('Account', account_name='Synthetic CO Clearing', parent_account=parent_asset,
                        company=company.name, account_type='Bank', account_currency='USD')
        liabilities = frappe.db.get_value('Account', {'company': company.name, 'root_type': 'Liability', 'is_group': 1})
        tax_account = make('Account', account_name='Synthetic Johnstown Tax', parent_account=liabilities,
                           company=company.name, account_type='Tax', account_currency='USD')

        start, stop = f'{year}-01-01', f'{year}-12-31'
        dates = dict(valid_from=start, valid_through=stop)
        site_key = f'synthetic-co-{run_id}.invalid'
        state_id, county_id, city_id = 'a' * 32, 'b' * 32, 'c' * 32
        pickup_origin = dict(country='US', state='CO', postcode='80534', city='Johnstown',
                             address_1='10 Fixture Origin', address_2='')
        origin_ref = hashlib.sha256(json.dumps([
            pickup_origin[k].strip().upper()
            for k in ('country', 'state', 'postcode', 'city', 'address_1', 'address_2')
        ]).encode()).hexdigest()
        delivery_ref = 'e' * 64

        policy = dict(**dates, enabled=True, version=1, policy_id='routine-co-274-v1',
                      erp_site=frappe.local.site, site_key=site_key, company=company.name,
                      selling_price_list=price.name, guest_customer=customer.name, max_order_total='500.00',
                      merchant_id='SYNTHETIC-CO', clearing_account=clearing.name, tax_policy_id='tax-co-274-v1',
                      posting_date_basis='same_utc_checkout_and_paid_day')

        # Intentionally omit evidence_id from co_gis.rule to match production configuration (issue #274)
        co_gis_rule = dict(**dates, rates={}, classes={}, rounding='line',
                           shipping_methods=['pickup_location:0', 'free_shipping:3'],
                           source_references=['synthetic-co-gis'],
                           freight_review_reference='synthetic-freight-review',
                           retail_delivery_fee=dict(disposition='not_due', review_reference='synthetic-rdf-2026'))
        tax = dict(**dates, enabled=True, version=2, policy_id='tax-co-274-v1', shipping_item=freight.name,
                   merchant_id='synthetic-seller', prepayment_required=True,
                   destinations={},
                   item_classes={item.name: 'grocery_food', freight.name: 'shipping'},
                   pickup={'pickup_location:0': dict(co_gis=True, origin=pickup_origin)},
                   co_gis=dict(
                       rule=co_gis_rule,
                       item_classifications={item.name: 623},
                       authorities={
                           'state:' + state_id: dict(name='Colorado', tax_types={}),
                           'county:' + county_id: dict(name='Weld', tax_types={}),
                           'municipal:' + city_id: dict(name='Johnstown', tax_types={
                               'Sales': dict(account_head=tax_account.name, rate_ids={'0.035': '21'})}),
                       }))
        secret = 'synthetic-co-secret-for-tests-only'
        checkout_secret = 'synthetic-co-prepayment-secret-for-tests'
        cfg = dict(commerce_order_integration_enabled=True, commerce_routine_order=policy,
                   commerce_order_shipping_item=freight.name,
                   commerce_channel_tax_policy=tax,
                   commerce_tax_item_class_map={item.name: 'grocery_food', freight.name: 'shipping'},
                   commerce_channel_tax_evidence_key=secret,
                   commerce_checkout_tax_evidence_key=checkout_secret,
                   commerce_clover_capture_pilot=dict(enabled=True, evidence_hmac=secret,
                       merchant_id=policy['merchant_id'], company=company.name, clearing_account=clearing.name))

        def sign(data):
            return hmac.digest(secret.encode(), canonical(data), 'sha256').hex()

        with patch.dict(frappe.conf, cfg):
            for number, channel, method, addr_ref in (
                ('9950', 'pickup', 'pickup_location:0', origin_ref),
                ('9951', 'shipping', 'free_shipping:3', delivery_ref),
            ):
                payment = 'synthetic-co-charge-' + run_id + '-' + number
                co_gis_evidence = dict(
                    version=1, provider='co-ttr', dataset='co-ttr-current-v1',
                    address_ref=addr_ref, day=day,
                    determinations={'623': dict(
                        location_code='03-0075', classification_id=623, total_rate='0.035',
                        record_id='sha256:' + 'f' * 64,
                        taxes=[
                            dict(level='state', id=state_id, name='Colorado', answer='exempt',
                                 tax_type='Sales', rate='0.029'),
                            dict(level='county', id=county_id, name='Weld', answer='taxable',
                                 tax_type='Sales', rate='0'),
                            dict(level='municipal', id=city_id, name='Johnstown', answer='taxable',
                                 tax_type='Sales', rate='0.035'),
                        ])})
                derived_id = dynamic_evidence_id(co_gis_evidence)
                event = dict(provider='woocommerce', site_key=site_key, external_order_id=number, revision=1,
                             event_id=hashlib.sha256((run_id + number).encode()).hexdigest(),
                             order_intake_mode='reviewed_mapping', payment_processor='clover',
                             currency='USD', total='10.30', external_customer_id=None, refunds=[],
                             status='processing', processor_payment_id=payment,
                             source_created_gmt=day + 'T10:00:00',
                             commercial=dict(line_totals={'1': '9.95'}, line_subtotals={'1': '9.95'},
                                             shipping='0.00', tax='0.35', destination='synthetic-co-dest'),
                             lines=[dict(line_id='1', erp_item_code=item.name, quantity=1)])
                quote = dict(schema_version=2, provider='woocommerce', site_key=site_key, source_order=number,
                             revision=1, source_event=event['event_id'], policy_id=tax['policy_id'], currency='USD',
                             channel=channel, shipping_method=method, location_ref='synthetic-co-dest',
                             address_ref=addr_ref,
                             policy_sha256=hashlib.sha256(canonical(tax)).hexdigest(),
                             jurisdiction_evidence=derived_id,
                             merchant_id='synthetic-seller', rounding='line', fee_disposition='not_due',
                             co_gis=co_gis_evidence,
                             responsibility=dict(calculator='channel', collector='merchant', holder='merchant',
                                                 remitter='merchant', settlement_recipient='merchant',
                                                 tax_in_settlement=True),
                             tax_total='0.35', calculated_total='10.30', payment_reference=payment,
                             paid_at_gmt=day + 'T11:00:00', promotion_digest=None, promotion_codes=[],
                             components=[dict(level='municipal', authority='Johnstown', jurisdiction_id=city_id,
                                              account_head=tax_account.name, rate_id='21',
                                              merchandise_tax='0.35', shipping_tax='0.00', tax_amount='0.35')],
                             lines=[
                                 dict(kind='merchandise', line_id='1', item_code=item.name, tax_class='grocery_food',
                                      quantity=1, subtotal='9.95', line_total='9.95', tax='0.35',
                                      rate_allocations={'21': '0.35'}, zero_reason='rounded_zero',
                                      tax_outcome='positive_tax'),
                                 dict(kind='shipping', line_id='2', item_code=freight.name, tax_class='shipping',
                                      quantity=1, subtotal='0.00', line_total='0.00', tax='0.00',
                                      rate_allocations={}, zero_reason='zero_net_amount',
                                      tax_outcome='zero_taxable_base'),
                             ])
                excluded = {'revision', 'source_event', 'payment_reference', 'paid_at_gmt', 'promotion_digest'}
                basis = {key: value for key, value in quote.items() if key not in excluded}
                paid = int(datetime.fromisoformat(quote['paid_at_gmt']).replace(tzinfo=timezone.utc).timestamp())
                prepayment = dict(version=1, site_key=site_key, merchant_id='synthetic-seller',
                                  order_id=int(number), policy_sha256=quote['policy_sha256'],
                                  snapshot_sha256='b' * 64, issued_at=paid - 1, expires_at=paid + 30,
                                  determination_sha256=hashlib.sha256(canonical(basis)).hexdigest())
                quote['prepayment'] = dict(
                    proof=prepayment,
                    signature=hmac.digest(checkout_secret.encode(), canonical(prepayment), 'sha256').hex())
                quote['quote_id'] = hashlib.sha256(canonical(quote)).hexdigest()
                draft = dict(company=company.name, customer=customer.name, selling_price_list=price.name,
                             currency='USD', conversion_rate=1, transaction_date=day, delivery_date=day,
                             ignore_pricing_rule=1, docstatus=0,
                             items=[dict(item_code=item.name, qty=1, rate='9.95')],
                             taxes=[dict(charge_type='Actual', account_head=tax_account.name,
                                         description='Johnstown municipal tax', tax_amount='0.35')])
                packet = dict(event=dict(event, tax_quote=quote), reviewed_draft=draft,
                              channel_tax_signature=sign(quote), routine=True)

                # Tampered jurisdiction_evidence must fail closed at ERP staging
                bad_quote = dict(quote, jurisdiction_evidence='co-ttr:' + '0' * 64)
                bad_quote['quote_id'] = hashlib.sha256(canonical(bad_quote)).hexdigest()
                bad_packet = dict(event=dict(event, tax_quote=bad_quote), reviewed_draft=draft,
                                  channel_tax_signature=sign(bad_quote), routine=True)
                with self.assertRaises(ValueError):
                    stage_order(bad_packet)

                staged = stage_order(packet)
                self.assertEqual(frappe.db.get_value('Sales Order', staged['sales_order'], 'docstatus'), 0)

                cap_proof = dict(provider='woocommerce', site_key=site_key, external_order_id=number,
                                 routine_policy_id=policy['policy_id'], source_revision=1,
                                 channel_quote_id=quote['quote_id'], merchant_id=policy['merchant_id'],
                                 payment_id=payment, posting_date=day, processor='clover',
                                 provider_environment='sandbox', verification='verified_adapter', state='captured',
                                 processor_reference_type='clover_ecommerce_charge', refunded_amount='0.00',
                                 captured_amount='10.30', currency='USD')
                reconciled = reconcile_capture(json.dumps(cap_proof), sign(cap_proof))
                self.assertEqual(reconciled, reconcile_capture(json.dumps(cap_proof), sign(cap_proof)))
                self.assertEqual(reconciled, read_routine_capture(json.dumps(cap_proof), sign(cap_proof)))
                invoice = frappe.get_doc('Sales Invoice', reconciled['sales_invoice'])
                self.assertEqual(float(invoice.grand_total), 10.30)
                self.assertEqual([(row.account_head, float(row.tax_amount)) for row in invoice.taxes],
                                 [(tax_account.name, 0.35)])
                entries = frappe.get_all('GL Entry', filters=dict(
                    voucher_type='Sales Invoice', voucher_no=invoice.name, account=tax_account.name,
                    is_cancelled=0), fields=['debit', 'credit'])
                self.assertEqual(sum(float(row.credit) - float(row.debit) for row in entries), 0.35)
