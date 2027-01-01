"""Opt-in operational order drafts and explicit existing financial-document links.

Never submit documents or move stock based on a storefront status. Frappe POST
provides the transaction; callers must retry unique-key conflicts idempotently.
"""
from copy import deepcopy
import hashlib
import json
from decimal import Decimal
import frappe

from rootedops_commerce.diagnostics import commerce_rpc
from rootedops_commerce.capture_processors import LEGACY, RESERVED, admitted
from rootedops_commerce.contract import mapping_key
from rootedops_commerce import live_order, native_pricing


# Dedicated order worker integration role (RootedOps config/erpnext-integration-identities/order-worker.json).
# Its document permissions are granted explicitly, so the worker needs no ERPNext sales or accounting role.
ORDER_WORKER_ROLE = 'RootedOps Order Worker'


def _authorized(financial=False, *, worker=True):
    if not frappe.conf.get('commerce_order_integration_enabled'):raise ValueError('Order integration disabled')
    roles={'System Manager','Accounts Manager'} if financial else {'System Manager','Sales Manager'}
    if worker:roles.add(ORDER_WORKER_ROLE)
    if not roles & set(frappe.get_roles()):frappe.throw('Commerce role required',frappe.PermissionError)


class CommerceTaxClassError(ValueError):
    """An authoritative item class needs operator review."""


def validate_draft(values,event, *, source_event=None, shipping_exception_method=None):
    allowed={'customer','company','currency','conversion_rate','transaction_date','delivery_date',
             'selling_price_list','items','taxes','ignore_pricing_rule','remarks','docstatus'}
    if set(values)-allowed or values.get('docstatus')!=0:raise ValueError('Only reviewed draft fields accepted')
    if values['currency']!=event['currency']:raise ValueError('Currency mismatch')
    expected={r['erp_item_code']:0 for r in event['lines']}
    for line in event['lines']:expected[line['erp_item_code']]+=int(line['quantity'])
    actual={}
    for row in values['items']:
        if set(row)-{'item_code','qty','rate','delivery_date'}:raise ValueError('Unsupported order line')
        qty=Decimal(str(row['qty']));rate=Decimal(str(row['rate']))
        if not qty.is_finite() or not rate.is_finite() or qty<=0 or rate<0:raise ValueError('Invalid quantity/rate')
        actual[row['item_code']]=actual.get(row['item_code'],0)+qty
    if actual!=expected:raise ValueError('Operational/commercial line mismatch')
    for row in values.get('taxes',[]):
        if set(row)-{'charge_type','account_head','description','tax_amount'} or row['charge_type']!='Actual':
            raise ValueError('Explicit actual tax/shipping accounts required')
    quote = event.get('tax_quote')
    if quote is None:
        if getattr(frappe, 'conf', {}).get('commerce_tax_quote_required'):
            raise ValueError('Approved jurisdiction tax quote required')
    elif isinstance(quote, dict) and quote.get('schema_version') == 2:
        from rootedops_commerce.tax_contract import channel_policy_for_quote, validate_channel_evidence, validate_erp_taxes

        policy = channel_policy_for_quote(quote, frappe.conf.get('commerce_channel_tax_policy') or {},
                                          frappe.conf.get('commerce_channel_tax_policy_history'))
        class_map = dict(frappe.conf.get('commerce_tax_item_class_map') or {})
        channel_event = source_event or event
        taxable_items = {line['erp_item_code'] for line in channel_event['lines']}
        item_tax = quote.get('item_tax') or {}
        from rootedops_commerce.item_tax_review import validate_policy_review, verify_checkout_review

        for item in taxable_items:
            if item in item_tax:
                try:
                    class_map[item] = verify_checkout_review(item, item_tax[item], values['transaction_date'])
                except (KeyError, TypeError, ValueError) as error:
                    raise CommerceTaxClassError(str(error)) from error
            elif 'item_reviews' in policy.get('co_gis', {}):
                class_map[item] = validate_policy_review(policy, item, values['transaction_date'])
        if Decimal(str(channel_event['commercial']['shipping'])):
            taxable_items.add(frappe.conf.get('commerce_order_shipping_item'))
        if any(class_map.get(line.get('item_code')) != line.get('tax_class')
               for line in quote.get('lines', []) if line.get('item_code') in taxable_items):
            raise CommerceTaxClassError('Missing or mismatched authoritative Item classification')
        expected_taxes = validate_channel_evidence(
            quote, channel_event, values, policy, class_map,
            checkout_key=frappe.conf.get('commerce_checkout_tax_evidence_key'),
            shipping_exception_method=shipping_exception_method,
        )
        validate_erp_taxes(expected_taxes, values.get('taxes', []))
        for component in expected_taxes:
            validate_liability_account(component['account_head'], values['company'])
    else:
        from rootedops_commerce.tax_contract import validate_quote, validate_erp_taxes
        if not isinstance(quote, dict):
            raise ValueError('Tax quote must be structured')
        if quote.get('source_order') != str(event['external_order_id']):
            raise ValueError('Tax quote external order identity mismatch')
        # An arbitrary external caller cannot self-certify the provider or
        # classify groceries. Both must be explicitly approved in ERPNext.
        approved_provider = frappe.conf.get('commerce_tax_provider')
        if not approved_provider or quote.get('provider') != approved_provider:
            raise ValueError('Unapproved tax quote provider')
        class_map = frappe.conf.get('commerce_tax_item_class_map') or {}
        if not isinstance(class_map, dict):
            raise ValueError('Approved item tax classifications required')
        for line in quote.get('lines', []):
            if not isinstance(line, dict) or class_map.get(line.get('item_code')) != line.get('tax_class'):
                raise CommerceTaxClassError('Missing or mismatched authoritative item tax class')
        expected_taxes = validate_quote(quote, values['items'], values['currency'],
                                        event['total'], shipping_item=frappe.conf.get('commerce_order_shipping_item'))
        validate_erp_taxes(expected_taxes, values.get('taxes', []))
        # Providers are responsible for determining jurisdiction, nexus and
        # taxability, NOT for choosing our ledger accounts. Exact account
        # assignments must be approved in ERPNext site configuration.
        accounts = frappe.conf.get('commerce_tax_account_map') or {}
        if not isinstance(accounts, dict):
            raise ValueError('ERPNext trusted tax account mapping is required')
        for component in quote['components']:
            key = component['authority'] + '|' + component['jurisdiction_id']
            account = component['account_head']
            if accounts.get(key) != account:
                raise ValueError('Unapproved jurisdiction-to-liability-account mapping')
            validate_liability_account(account, values['company'])
    net=sum(Decimal(str(x['qty']))*Decimal(str(x['rate'])) for x in values['items'])
    net+=sum(Decimal(str(x['tax_amount'])) for x in values.get('taxes',[]))
    if not net.is_finite() or net!=Decimal(event['total']):raise ValueError('Reviewed order total mismatch')



def validate_liability_account(account, company):
    ledger = frappe.get_doc('Account', account)
    if (ledger.company != company or ledger.is_group or ledger.disabled or
            ledger.root_type != 'Liability' or ledger.account_type not in ('Tax', 'Current Liability') or
            'payroll' in (ledger.account_name or '').lower()):
        raise ValueError('Invalid tax liability account for order company')


def _pilot_customer(event, values, *, live=None, routine=False):
    allowed = {'erp-test.danks.store': 'shop-test.danks.store',
               'erp-test2.danks.store': 'shop-test2.danks.store'}
    if live is None:
        live = live_order.authorize(event) if frappe.local.site == live_order.ERP_SITE else False
    if live and (not event.get('source_created_gmt') or event.get('order_intake_mode') != 'reviewed_mapping'):
        raise ValueError('Production order needs the signed launch timestamp and reviewed mapping')
    if (event['provider'] != 'woocommerce' or not (live or routine) and allowed.get(frappe.local.site) != event['site_key']
            or 'external_customer_id' not in event):
        raise ValueError('Unpaid Woo pilot requires the matching staging ERP site and customer identity')
    capture_enabled = live or routine or (frappe.conf.get('commerce_clover_capture_pilot') or {}).get('enabled') is True
    processor = event.get('payment_processor')
    accepted = processor == LEGACY
    if routine and processor and processor not in RESERVED:
        # stage_scope then checks the routine policy again, with the signed checkout evidence.
        from rootedops_commerce.routine_order import policy_for
        accepted = admitted(processor, policy_for(event['site_key']))
    card = event.get('order_intake_mode') == 'reviewed_mapping' and accepted and capture_enabled
    cash = (event.get('order_intake_mode') == 'reviewed_mapping'
            and event.get('payment_processor') == 'cash'
            and (routine or (frappe.conf.get('commerce_cash_accounting') or {}).get('enabled') is True)
            and event['status'] in ('pending', 'on-hold', 'processing', 'completed', 'cancelled')
            and not event.get('processor_payment_id') and not event.get('refunds'))
    zero_balance = event.get('payment_processor') == 'no_payment_required'
    if zero_balance and not routine:
        from rootedops_commerce.zero_balance import reviewed_zero_balance
        reviewed_zero_balance(event)
    if not card and not cash and not zero_balance and (event['status'] not in ('pending', 'on-hold', 'cancelled')
                       or event.get('payment_processor') != 'manual_unpaid'
                       or event.get('processor_payment_id') or event.get('refunds')):
        raise ValueError('Only approved unpaid or verified card orders can be staged')
    if event['external_customer_id'] is None and not values.get('customer'):
        raise ValueError('Explicit reviewed guest Customer required')


def _validate_pilot_commercial(values, event):
    if values.get('taxes') or event.get('tax_quote') is not None:
        raise ValueError('Unpaid fixture requires zero tax, fees, shipping and discounts')
    expected = {}
    for line in event['lines']:
        item = line['erp_item_code']
        expected[item] = expected.get(item, 0) + Decimal(event['line_amounts'][line['line_id']])
    actual = {}
    for row in values['items']:
        item = row['item_code']
        actual[item] = actual.get(item, 0) + Decimal(str(row['qty'])) * Decimal(str(row['rate']))
    if actual != expected:
        raise ValueError('Reviewed ERP Item amounts differ from the unpaid Woo fixture')


def _validate_mapped_commercial(values, event):
    from rootedops_commerce.tax_contract import _money
    commercial = event['commercial']
    shipping = _money(commercial['shipping'])
    expected = {}
    for line in event['lines']:
        item = line['erp_item_code']
        expected[item] = expected.get(item, 0) + _money(commercial['line_totals'][line['line_id']])
    lines = list(event['lines'])
    if shipping:
        item = frappe.conf.get('commerce_order_shipping_item')
        if not item or item in expected:
            raise ValueError('Separate reviewed nonstock shipping Item required')
        shipping_item = frappe.get_doc('Item', item)
        shipping_item.check_permission('read')
        if shipping_item.is_stock_item or shipping_item.disabled or shipping_item.has_variants:
            raise ValueError('Enabled nonstock shipping Item required')
        expected[item] = shipping
        lines.append({'erp_item_code': item, 'quantity': 1})
    actual = {}
    for row in values['items']:
        item = row['item_code']
        actual[item] = actual.get(item, 0) + _money(row['rate']) * Decimal(str(row['qty']))
    if actual != expected:
        raise ValueError('Mapped draft Item amounts differ from signed order')
    if sum(_money(row['tax_amount']) for row in values.get('taxes', [])) != _money(commercial['tax']):
        raise ValueError('Mapped tax differs from signed total')
    quote = event.get('tax_quote')
    if quote is None and (frappe.local.site == live_order.ERP_SITE
                          or not frappe.conf.get('commerce_mapped_zero_tax_fixture') or _money(commercial['tax'])):
        raise ValueError('Destination tax quote required')
    if quote is not None and quote.get('location_ref') != commercial['destination']:
        raise ValueError('Tax quote destination mismatch')
    return dict(event, lines=lines)


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def stage_order(payload):
    _authorized();data=frappe.parse_json(payload);event=data['event'];values=deepcopy(data['reviewed_draft'])
    customer_sync = frappe.conf.get('commerce_customer_sync') or {}
    mode = event.get('order_intake_mode')
    pilot = mode in ('unpaid_pilot', 'reviewed_mapping')
    quote = event.get('tax_quote')
    if isinstance(quote, dict) and quote.get('schema_version') == 2:
        import hmac
        from rootedops_commerce.external_receipt import canonical
        secret = frappe.conf.get('commerce_channel_tax_evidence_key') or ''
        signature = data.get('channel_tax_signature')
        if (not isinstance(secret, str) or len(secret) < 32 or not isinstance(signature, str)
                or not hmac.compare_digest(hmac.digest(secret.encode(), canonical(quote), 'sha256').hex(), signature)):
            raise ValueError('Authenticated channel tax evidence required')
    routine = data.get('routine') is True
    operator_decision = data.get('operator_decision')
    shipping_exception_method = None
    if routine:
        _authorized(financial=True)
        from rootedops_commerce.routine_order import stage_scope
        if not isinstance(quote, dict) or quote.get('schema_version') != 2:
            raise ValueError('Routine order requires authenticated checkout evidence')
        routine_policy = stage_scope(event, values, operator_decision=operator_decision)
        if (data.get('gift_only') is True) != (routine_policy.get('gift_only') is True):
            raise ValueError('Worker and ERP routine gift scope differ')
        if operator_decision is not None and (operator_decision.get('decision') or {}).get('treatment') == 'shipping_policy_exception':
            shipping_exception_method = quote.get('shipping_method')
    elif operator_decision is not None:
        raise ValueError('Guided operator decisions require routine policy validation')
    live = live_order.authorize(event) if not routine else frappe.local.site == live_order.ERP_SITE
    if event.get('payment_processor') == 'no_payment_required':
        _authorized(financial=True)
    if live and not pilot:
        raise ValueError('Production order requires reviewed mapping')
    if pilot:
        _pilot_customer(event, values, live=live, routine=routine)
    if pilot or (customer_sync.get('enabled') and customer_sync.get('production_erp_pilot') is not True
                 and event['provider'] == 'woocommerce'
                 and event['site_key'] == customer_sync.get('woo_site')):
        if 'external_customer_id' not in event:
            raise ValueError('Woo order must declare registered or guest checkout')
        if event['external_customer_id'] is not None:
            from rootedops_commerce.customer_sync import registered_customer
            customer = registered_customer(event['site_key'], event['external_customer_id'])
            if values.get('customer') and values['customer'] != customer:
                raise ValueError('Reviewed order customer differs from registered Woo link')
            values['customer'] = customer
    validation_event = _validate_mapped_commercial(values, event) if mode == 'reviewed_mapping' else event
    validate_draft(values, validation_event, source_event=event, shipping_exception_method=shipping_exception_method)
    if mode == 'unpaid_pilot':
        _validate_pilot_commercial(values, event)
    key=mapping_key(event['provider'],event['site_key'],event['external_order_id'])
    # Preserve pre-existing order fingerprints when no tax quote was supplied.
    # Once a quote is supplied, its immutable identity binds every replay.
    quote = event.get('tax_quote')
    if quote and quote.get('schema_version') == 2:
        # Lifecycle-only webhook revisions must not change the approved commercial basis.
        quote = {key: value for key, value in quote.items() if key not in ('revision', 'source_event', 'quote_id', 'resolution')}
    hash_input = values if quote is None else {'draft': values, 'tax_quote': quote}
    fingerprint=hashlib.sha256(json.dumps(
        hash_input,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    if event.get('payment_processor') == 'no_payment_required':
        hash_input = {'reviewed': hash_input, 'commercial_sha256': event['commercial_sha256']}
        fingerprint = hashlib.sha256(json.dumps(
            hash_input, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    fulfillment_map = None
    if pilot:
        fulfillment_map = {line['line_id']: {'item_code': line['erp_item_code'],
                           'quantity': line['quantity']} for line in event['lines']}
        if len(fulfillment_map) != len(event['lines']):
            raise ValueError('Duplicate fulfillment line IDs')
    preflight = data.get('preflight') is True
    if preflight and not (live or routine):
        raise ValueError('Production-only order validation')
    rows = native_pricing.item_rows(values, event) if mode == 'reviewed_mapping' else None
    native_values = dict(values, items=rows) if rows is not None else values
    if preflight and not frappe.db.exists('Commerce Order State', key):
        check_draft_records(values)
        candidate = frappe.get_doc(dict(native_values, doctype='Sales Order'))
        candidate.check_permission('create')
        candidate.set_missing_values(for_validate=True)
        candidate.calculate_taxes_and_totals()
        native_pricing.check_order(candidate, values, event, rows)
        return {'status': 'validated'}
    if frappe.db.exists('Commerce Order State',key):
        # Lock state before checking revision and writing ERP status/identities.
        frappe.db.sql('SELECT name FROM `tabCommerce Order State` WHERE name=%s FOR UPDATE',(key,))
        state=frappe.get_doc('Commerce Order State',key);state.check_permission('write')
        if state.draft_hash!=fingerprint:raise ValueError('Commercial drift requires review')
        if int(event['revision'])<state.revision:return {'status':'stale','sales_order':state.sales_order}
        if int(event['revision'])==state.revision and state.status!=event['status']:
            raise ValueError('Same-revision status conflict')
        order=frappe.get_doc('Sales Order',state.sales_order);order.check_permission('read')
        if order.docstatus==2:raise ValueError('Cancelled ERP order requires explicit reconciliation')
        native_pricing.check_order(order, values, event, rows)
        if preflight:
            return {'status': 'validated'}
        if fulfillment_map is not None:
            if state.fulfillment_line_map and json.loads(state.fulfillment_line_map) != fulfillment_map:
                raise ValueError('Fulfillment line identity drift')
            state.fulfillment_line_map = json.dumps(fulfillment_map, sort_keys=True)
        state.revision=int(event['revision']);state.status=event['status'];state.save()
    else:
        check_draft_records(values)
        # Reserve the unique source key before creating the ERP document.
        state=frappe.get_doc({'doctype':'Commerce Order State','source_key':key,'provider':event['provider'],
            'site_key':event['site_key'],'external_order_id':event['external_order_id'],'revision':int(event['revision']),
            'status':event['status'],'draft_hash':fingerprint}).insert()
        if event['status'] in ('cancelled','failed','refunded'):
            raise ValueError('Unseen terminal order requires review, not new demand')
        order = frappe.get_doc(dict(native_values, doctype='Sales Order')).insert()
        native_pricing.check_order(order, values, event, rows)
        if fulfillment_map is not None:
            state.fulfillment_line_map = json.dumps(fulfillment_map, sort_keys=True)
        state.sales_order=order.name;state.save()
    evidence = event.get('tax_quote')
    if evidence and evidence.get('schema_version') == 2:
        from rootedops_commerce.external_receipt import finish, lock_receipt
        receipt = lock_receipt('channel_tax', [key, event['revision']], evidence)
        if not receipt.result:
            receipt_data = dict(sales_order=order.name, checkout=evidence,
                                routine_policy_id=routine_policy['policy_id'] if routine else None)
            if operator_decision is not None:
                dec = operator_decision['decision']
                receipt_data['operator_decision'] = {
                    'decision_id': dec['decision_id'],
                    'policy_id': dec['policy_id'],
                    'treatment': dec['treatment'],
                    'actor': dec['actor'],
                }
            finish(receipt, receipt_data)
        elif routine and json.loads(receipt.result).get('routine_policy_id') != routine_policy['policy_id']:
            raise ValueError('Checkout receipt requires explicit policy transition review')
    if event.get('payment_processor') == 'no_payment_required':
        from rootedops_commerce.zero_balance import record_staged_digest
        record_staged_digest(state.name, event['commercial_sha256'])
    response = {'status':'staged','source_key':key,'sales_order':state.sales_order,
                'sales_invoice':state.sales_invoice,'payment_entry':state.payment_entry,
                'accounting_posted':False,'physical_fulfillment':False,
                'reconciliation_required':order.docstatus==1 and event['status'] in ('cancelled','failed','refunded')}
    if evidence and evidence.get('schema_version') == 2:
        response['tax_evidence'] = 'channel_checkout_validated'
    return response


def check_draft_records(values):
    customer = frappe.get_doc('Customer', values['customer'])
    customer.check_permission('read')
    if customer.disabled:
        raise ValueError('Enabled Customer required')
    for row in values['items']:
        item = frappe.get_doc('Item', row['item_code'])
        item.check_permission('read')
        if item.disabled or item.has_variants:
            raise ValueError('Enabled leaf Item required')


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def resolve_order(payload):
    """Read current durable references after an explicit accounting link, without replay."""
    _authorized();data=frappe.parse_json(payload)
    live_order.authorize(data)
    key=mapping_key(data['provider'],data['site_key'],data['external_order_id'])
    state=frappe.get_doc('Commerce Order State',key);state.check_permission('read')
    order=frappe.get_doc('Sales Order',state.sales_order);order.check_permission('read')
    if order.docstatus==2:raise ValueError('Cancelled ERP order requires explicit reconciliation')
    return {'source_key':key,'sales_order':state.sales_order,'sales_invoice':state.sales_invoice,
            'payment_entry':state.payment_entry,'accounting_posted':False,'physical_fulfillment':False}


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def attach_financial_documents(payload):
    """Accounts Manager links already submitted ERP documents; creates none."""
    _authorized(financial=True);data=frappe.parse_json(payload)
    live_order.authorize(data)
    return _attach_financial_documents(data)


def _attach_financial_documents(data):
    """Shared financial validation; caller must perform its source-specific admission."""
    _authorized(financial=True)
    key=mapping_key(data['provider'],data['site_key'],data['external_order_id'])
    frappe.db.sql('SELECT name FROM `tabCommerce Order State` WHERE name=%s FOR UPDATE',(key,))
    state=frappe.get_doc('Commerce Order State',key);state.check_permission('write')
    order=frappe.get_doc('Sales Order',state.sales_order);order.check_permission('read')
    invoice=frappe.get_doc('Sales Invoice',data['sales_invoice']);invoice.check_permission('read')
    payment=frappe.get_doc('Payment Entry',data['payment_entry']);payment.check_permission('read')
    if invoice.docstatus!=1 or invoice.is_return or payment.docstatus!=1 or payment.payment_type!='Receive':
        raise ValueError('Submitted non-return invoice and receipt required')
    if Decimal(str(order.grand_total)) <= 0 or Decimal(str(invoice.grand_total))!=Decimal(str(order.grand_total)):
        raise ValueError('Partial invoice needs separate explicit reconciliation')
    if invoice.customer!=order.customer or invoice.company!=order.company or invoice.currency!=order.currency:
        raise ValueError('Invoice party/company/currency mismatch')
    if not invoice.items or any(r.sales_order!=order.name for r in invoice.items):raise ValueError('Invoice does not exclusively reference this order')
    if payment.party_type!='Customer' or payment.party!=order.customer or payment.company!=order.company:
        raise ValueError('Payment party/company mismatch')
    if payment.paid_from_account_currency!=invoice.currency:raise ValueError('Payment currency mismatch')
    refs=[r for r in payment.references if r.reference_doctype=='Sales Invoice' and r.reference_name==invoice.name]
    if len(payment.references)!=1 or len(refs)!=1 or Decimal(str(refs[0].allocated_amount))!=Decimal(str(invoice.grand_total)):
        raise ValueError('Exact invoice allocation required; partial/multi-currency review is separate')
    if payment.paid_to_account_currency!=invoice.currency or Decimal(str(payment.received_amount))!=Decimal(str(invoice.grand_total)):
        raise ValueError('Net/foreign-currency receipts require separate settlement reconciliation')
    if state.sales_invoice and state.sales_invoice!=invoice.name or state.payment_entry and state.payment_entry!=payment.name:
        raise ValueError('Financial identity already linked')
    link_financial_document(key, 'Sales Invoice', invoice.name)
    link_financial_document(key, 'Payment Entry', payment.name)
    state.sales_invoice=invoice.name;state.payment_entry=payment.name;state.save()
    return {'source_key':key,'sales_order':order.name,'sales_invoice':invoice.name,'payment_entry':payment.name,'created':False}


def link_financial_document(source_key, doctype, name):
    reference_key = hashlib.sha256(json.dumps([doctype, name]).encode()).hexdigest()
    if frappe.db.exists('Commerce Financial Link', reference_key):
        link = frappe.get_doc('Commerce Financial Link', reference_key)
        link.check_permission('read')
        if link.source_order != source_key:
            raise ValueError('Financial document belongs to another source order')
    else:
        frappe.get_doc({'doctype': 'Commerce Financial Link', 'reference_key': reference_key,
                        'source_order': source_key, 'reference_doctype': doctype,
                        'reference_name': name}).insert()


def protect_order_submission(doc,method=None):
    """Historical imports are audit-only; terminal channel orders require review."""
    return _protect_order(doc.name)


def _protect_order(name):
    if frappe.db.exists('Commerce Migration Identity',{'target_doctype':'Sales Order','target_name':name}):
        frappe.throw('Historical commerce orders are audit-only and cannot be submitted')
    status=frappe.db.get_value('Commerce Order State',{'sales_order':name},'status')
    if status in ('cancelled','failed','refunded'):
        frappe.throw('Commerce order requires cancellation/refund review before submission')


def protect_invoice_submission(doc,method=None):
    for name in {r.sales_order for r in doc.items if r.sales_order}:
        _protect_order(name)
