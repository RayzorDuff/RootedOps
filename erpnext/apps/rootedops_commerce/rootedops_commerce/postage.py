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
    if frappe.local.site == ERP_SITE:
        policy = config.get('production_policy') or {}
        approvals = policy.get('approved_references') or {}
        approval = approvals.get(data['reference']) or {}
        if (policy.get('version') != 1 or policy.get('enabled') is not True
                or data['site_key'] != WOO_SITE
                or approval.get('classification') != 'business_postage'
                or approval.get('order_id') != data['external_order_id']
                or approval.get('box_id') != data.get('box_id')
                or not approval.get('box_id')):
            raise ValueError('Production postage requires an explicitly reviewed business classification and scope')
        return
    if STAGING.get(frappe.local.site) != data.get('site_key') or not STAGING.get(frappe.local.site):
        raise ValueError('Postage accounting requires matched isolated staging sites or approved production scope')


@frappe.whitelist(methods=['POST'])
def record(payload,signature):
    config=frappe.conf.get('commerce_mp_postage') or {}
    secret=config.get('evidence_key') or ''
    data=frappe.parse_json(payload)
    if config.get('enabled') is not True or len(secret)<32:
        raise ValueError('Postage reconciliation is disabled')
    if config.get('auto_submit') is True:
        raise ValueError('Automated postage journal submission is prohibited')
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
    authorize_scope(config, data)
    state=frappe.get_doc('Commerce Order State',mapping_key(data['provider'],data['site_key'],data['external_order_id']),for_update=True)
    state.check_permission('read')
    order=frappe.get_doc('Sales Order',state.sales_order)
    order.check_permission('read')
    if order.company!=config.get('company') or order.docstatus!=1:
        raise ValueError('Submitted linked order and reviewed accounting company required')
    n=amount(data['amount'])
    expense,funding=config.get('expense_account'),config.get('funding_account')
    for name in (expense,funding):
        account=frappe.get_doc('Account',name)
        account.check_permission('read')
        if account.company!=order.company or account.is_group or account.disabled or account.account_currency!='USD':
            raise ValueError('Enabled USD posting account in the same company required')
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
    je.user_remark='MushroomProcess actual '+data['kind']+' '+data['reference']+'; carrier '+data['carrier_reference']+' ['+data['carrier_environment']+']'
    for row in entries(data['kind'],data['amount'],expense,funding):
        if config.get('cost_center'):row['cost_center']=config['cost_center']
        je.append('accounts',row)
    je.insert()  # Deliberately draft; approval/submission remains ERP accounting work.
    return finish(receipt,dict(reference=data['reference'],journal_entry=je.name,docstatus=0,
                              status='draft_for_review',amount=str(n),carrier_environment=data['carrier_environment'],
                              company=order.company,expense_account=expense,funding_account=funding, **scope))
