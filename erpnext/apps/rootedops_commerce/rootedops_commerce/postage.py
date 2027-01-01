"""Authenticated actual postage/refund receipts, separate from shipping revenue.

Create draft Journal Entries for accounting review. No stock or sales edits.
"""
from decimal import Decimal
import hashlib
import hmac
import json
import frappe
from rootedops_commerce.contract import mapping_key
from rootedops_commerce.external_receipt import canonical, lock_receipt, finish
from rootedops_commerce.live_order import ERP_SITE, WOO_SITE
from rootedops_commerce.clover_payment import STAGING

ACTUAL_PROVENANCE = frozenset({'production', 'manual_actual'})


def amount(value):
    n=Decimal(str(value))
    if not n.is_finite() or n<0 or n!=n.quantize(Decimal('.01')):
        raise ValueError('Positive exact postage amount required')
    return n


def entries(kind, value, expense, funding):
    n=amount(value)
    if n==0:raise ValueError('Zero-cost receipt does not need journal rows')
    if kind not in ('postage','refund') or not expense or not funding or expense==funding:
        raise ValueError('Reviewed expense/funding accounts and postage/refund kind required')
    debit,credit=(expense,funding) if kind=='postage' else (funding,expense)
    return [dict(account=debit,debit_in_account_currency=float(n)),
            dict(account=credit,credit_in_account_currency=float(n))]


def authorize_scope(config, data):
    """Verify explicit production or staging scope and return (classification, review_reference)."""
    if frappe.local.site == ERP_SITE:
        policy = config.get('production_policy') or {}
        if policy.get('version') != 1 or policy.get('enabled') is not True or data['site_key'] != WOO_SITE:
            raise ValueError('Production postage requires an explicitly reviewed business classification and scope')
        approvals = policy.get('approved_references') or {}
        if data['reference'] in approvals:
            approval = approvals.get(data['reference']) or {}
            classification = approval.get('classification')
            if (classification not in ('business_postage', 'owner_distribution')
                    or approval.get('order_id') != data['external_order_id']
                    or approval.get('box_id') != data.get('box_id')
                    or not approval.get('box_id')):
                raise ValueError('Production postage requires an explicitly reviewed business classification and scope')
            if classification == 'owner_distribution' and not str(approval.get('review_reference') or '').strip():
                raise ValueError('Owner distribution postage requires a reviewed reference')
            return classification, str(approval.get('review_reference') or '').strip() or None
        if policy.get('ordinary_business_enabled') is True:
            # Deferred until linked Sales Order / zero-balance state is inspected below;
            # personal gifts and zero-balance orders are NEVER auto-classified as business expense.
            return 'ordinary_deferred', None
        raise ValueError('Production postage requires an explicitly reviewed business classification and scope')
    if STAGING.get(frappe.local.site) != data.get('site_key') or not STAGING.get(frappe.local.site):
        raise ValueError('Postage accounting requires matched isolated staging sites or approved production scope')
    return 'business_postage', None


def _resolve_production_classification(config, state, order, classification, review_reference):
    if classification != 'ordinary_deferred':
        return classification, review_reference
    policy = config.get('production_policy') or {}
    zb_key = hashlib.sha256(canonical(['woo_zero_balance', state.name])).hexdigest()
    has_zb_receipt = bool(frappe.db.exists('Commerce External Receipt', zb_key))
    is_zero = Decimal(str(getattr(order, 'grand_total', 0) or 0)) == 0 or has_zb_receipt
    if not is_zero:
        if not getattr(state, 'sales_invoice', None):
            raise ValueError('Ordinary business postage requires a linked submitted Sales Invoice')
        return 'business_postage', policy.get('ordinary_review_reference') or 'ordinary_commercial_order'
    # Never automatically classify personal gifts / zero-balance orders as promotional business expenses.
    if policy.get('allow_reviewed_zero_balance_owner_distribution') is True and has_zb_receipt:
        zb_receipt = frappe.get_doc('Commerce External Receipt', zb_key)
        zb_receipt.check_permission('read')
        packet = frappe.parse_json(zb_receipt.result)
        if packet.get('treatment') == 'owner_distribution' and str(packet.get('review_reference') or '').strip():
            return 'owner_distribution', packet['review_reference']
    raise ValueError('Zero-balance or gift postage requires explicit accounting review')


@frappe.whitelist(methods=['POST'])
def record(payload,signature):
    config=frappe.conf.get('commerce_mp_postage') or {}
    secret=config.get('evidence_key') or ''
    data=frappe.parse_json(payload)
    if config.get('enabled') is not True or len(secret)<32:
        raise ValueError('Postage reconciliation is disabled')
    if config.get('auto_submit') is True and not str(config.get('auto_submit_policy_reference') or '').strip():
        raise ValueError('Automated postage journal submission is prohibited without a reviewed auto_submit_policy_reference')
    if not {'System Manager','Accounts Manager'} & set(frappe.get_roles()):
        frappe.throw('Commerce accounting role required',frappe.PermissionError)
    expected=hmac.digest(secret.encode(),canonical(data),'sha256').hex()
    if not isinstance(signature,str) or not hmac.compare_digest(expected,signature):
        raise ValueError('Postage evidence is not authenticated')
    if (data.get('provider')!='woocommerce' or data.get('currency')!='USD'
            or not data.get('reference') or not data.get('carrier_reference')
            or data.get('kind') not in ('postage','refund')):
        raise ValueError('Immutable carrier cost evidence required')
    if data.get('carrier_environment') not in ACTUAL_PROVENANCE:
        raise ValueError('Immutable production or manual_actual carrier provenance required')
    classification, review_ref = authorize_scope(config, data)
    state=frappe.get_doc('Commerce Order State',mapping_key(data['provider'],data['site_key'],data['external_order_id']),for_update=True)
    state.check_permission('read')
    order=frappe.get_doc('Sales Order',state.sales_order)
    order.check_permission('read')
    if order.company!=config.get('company') or order.docstatus!=1:
        raise ValueError('Submitted linked order and reviewed accounting company required')
    classification, review_ref = _resolve_production_classification(config, state, order, classification, review_ref)
    n=amount(data['amount'])
    funding = config.get('funding_account')
    if classification == 'owner_distribution':
        expense = config.get('owner_distribution_account')
        if not expense:
            raise ValueError('Reviewed owner distribution Equity account required for owner-distribution postage')
    else:
        expense = config.get('expense_account')
    for idx, name in enumerate((expense, funding)):
        account=frappe.get_doc('Account',name)
        account.check_permission('read')
        if account.company!=order.company or account.is_group or account.disabled or account.account_currency!='USD':
            raise ValueError('Enabled USD posting account in the same company required')
        if idx == 0 and classification == 'owner_distribution' and getattr(account, 'root_type', None) not in ('Equity', None):
            raise ValueError('Owner distribution postage must post to an Equity/drawing account, never an expense account')
    if data['kind']=='refund':
        original=data['reference'].removesuffix(':refund')
        if original==data['reference']:raise ValueError('Refund must reference original purchase UUID')
        key=hashlib.sha256(canonical(['mp_postage',[data['site_key'],original]])).hexdigest()
        previous=frappe.get_doc('Commerce External Receipt',key)
        previous.check_permission('read')
        result=json.loads(previous.result)
        if (result['amount']!=str(n) or result['company']!=order.company
                or result.get('expense_account')!=expense or result.get('funding_account')!=funding
                or result.get('carrier_environment')!=data['carrier_environment']
                or (frappe.local.site == ERP_SITE and (
                    result.get('external_order_id') != data['external_order_id']
                    or result.get('box_id') != data.get('box_id')
                    or result.get('kind') != 'postage'
                ))):
            raise ValueError('Refund does not match acknowledged original postage')
    receipt=lock_receipt('mp_postage',[data['site_key'],data['reference']],data)
    if receipt.result:return json.loads(receipt.result)
    scope = {key: data.get(key) for key in ('external_order_id', 'box_id', 'kind')}
    if n==0:
        return finish(receipt,dict(reference=data['reference'],docstatus=0,status='no_cost',amount=str(n),
                                   carrier_environment=data['carrier_environment'],
                                   company=order.company,expense_account=expense,funding_account=funding, **scope))
    je=frappe.new_doc('Journal Entry')
    je.company=order.company
    je.posting_date=frappe.utils.today()
    remark_suffix = f"; owner_distribution [{review_ref}] (verify inventory valuation & use-tax review)" if classification == 'owner_distribution' else ''
    je.user_remark='MushroomProcess actual '+data['kind']+' '+data['reference']+'; carrier '+data['carrier_reference']+' ['+data['carrier_environment']+']'+remark_suffix
    for row in entries(data['kind'],data['amount'],expense,funding):
        if config.get('cost_center') and classification != 'owner_distribution':
            row['cost_center']=config['cost_center']
        je.append('accounts',row)
    je.insert()
    auto_submit_ref = str(config.get('auto_submit_policy_reference') or '').strip()
    should_submit = (
        config.get('auto_submit') is True
        and bool(auto_submit_ref)
        and classification == 'business_postage'
    )
    if should_submit:
        je.submit()
        docstatus, status = 1, 'submitted'
    else:
        docstatus, status = 0, 'draft_for_review'
    extra_meta = {'classification': classification} if classification == 'owner_distribution' else {}
    if classification == 'owner_distribution' and review_ref:
        extra_meta['review_reference'] = review_ref
    if should_submit:
        extra_meta['auto_submit_policy_reference'] = auto_submit_ref
    return finish(receipt,dict(reference=data['reference'],journal_entry=je.name,docstatus=docstatus,
                              status=status,amount=str(n),carrier_environment=data['carrier_environment'],
                              company=order.company,expense_account=expense,funding_account=funding, **scope, **extra_meta))
