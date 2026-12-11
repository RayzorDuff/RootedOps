"""Accounts Manager can draft a balanced Journal Entry on an isolated site."""
from decimal import Decimal
import json
import hashlib

import frappe

from rootedops_commerce.clover_payment import STAGING
from rootedops_commerce.external_receipt import finish, lock_receipt
from rootedops_commerce.settlement_contract import approval, settlement_plan
from rootedops_commerce.tax_contract import _money


@frappe.whitelist(methods=['POST'])
def draft_settlement(payload):
    if not {'System Manager', 'Accounts Manager'} & set(frappe.get_roles()):
        frappe.throw('Commerce finance role required', frappe.PermissionError)
    config = frappe.conf.get('commerce_clover_settlement_pilot') or {}
    if frappe.local.site not in STAGING or config.get('enabled') is not True:
        raise ValueError('Isolated Clover settlement draft pilot required')
    batch = frappe.parse_json(payload)
    plan = settlement_plan(batch, config)
    if config.get('review_sha256') != approval(batch, plan):
        raise ValueError('Funding, bank evidence or accounting review changed')
    identity = [plan['environment'], plan['merchant'], plan['reference']]
    receipt = lock_receipt('clover_funding', identity, {'batch': batch, 'plan': plan})
    if receipt.result:
        prior = json.loads(receipt.result)
        journal = frappe.get_doc('Journal Entry', prior['journal_entry'])
        journal.check_permission('read')
        expected = _amounts(plan['accounts'])
        actual = _amounts(journal.accounts)
        if (prior.get('revision') != _revision(journal) or journal.docstatus != 0 or journal.company != plan['company'] or actual != expected
                or str(journal.posting_date) != plan['posting_date'] or journal.cheque_no != plan['bank_reference']):
            raise ValueError('Existing settlement draft needs reconciliation')
        return prior
    bank_key = lock_receipt('clover_bank_line', [plan['company'], config['bank'], plan['bank_reference']], identity)
    lines = [lock_receipt('clover_funding_line', identity[:2] + [key], identity) for key in plan['funding_ids']]
    lines.extend(_validate_clearing(plan, identity))
    if bank_key.result or any(line.result for line in lines):
        raise ValueError('Bank or funding reference already reconciled')
    if plan['environment'] == 'live':
        _verify_bank(batch, config)
    if frappe.db.exists('Journal Entry', {'company': plan['company'], 'cheque_no': plan['bank_reference'],
                                          'docstatus': ['!=', 2]}):
        raise ValueError('Existing bank journal requires reconciliation')
    company = frappe.get_doc('Company', plan['company'])
    company.check_permission('read')
    if company.default_currency != plan['currency']:
        raise ValueError('Cross-currency Clover settlement requires review')
    bank = config['bank']
    fees = config['fees']
    clearing = set(config['clearing_by_channel'].values())
    if len({bank, fees}) != 2 or {bank, fees} & clearing:
        raise ValueError('Bank, clearing and processing expense must be different Accounts')
    for row in plan['accounts']:
        account = frappe.get_doc('Account', row['account'])
        account.check_permission('read')
        if (account.company != plan['company'] or account.account_currency != plan['currency']
                or account.root_type == 'Income'
                or account.account_type in ('Receivable', 'Payable')
                or account.disabled or account.is_group
                or account.name == bank and account.account_type != 'Bank'
                or account.name == fees and account.root_type != 'Expense'
                or account.name in clearing and account.root_type != 'Asset'):
            raise ValueError('Settlement Account/company/currency mismatch')
    journal = frappe.get_doc(dict(doctype='Journal Entry', voucher_type='Bank Entry',
        company=plan['company'], posting_date=plan['posting_date'], cheque_no=plan['bank_reference'],
        cheque_date=plan['posting_date'], user_remark='Clover funding ' + plan['reference'],
        accounts=plan['accounts'])).insert()
    journal.reload()
    if journal.docstatus != 0 or _amounts(journal.accounts) != _amounts(plan['accounts']):
        raise ValueError('Native Journal Entry differs from approved funding amounts')
    result = dict(status='draft', revision=_revision(journal), journal_entry=journal.name, settlement_reference=plan['reference'])
    for row in [bank_key, *lines, receipt]:
        finish(row, result)
    return result


def _validate_clearing(plan, identity):
    receipts = []
    for match in plan['clearing_vouchers']:
        doctype, separator, name = match['voucher'].partition(':')
        if not separator or not name or doctype not in ('Payment Entry', 'Sales Invoice', 'Journal Entry', 'POS Invoice'):
            raise ValueError('Approved ERP clearing voucher reference required')
        doc = frappe.get_doc(doctype, name)
        doc.check_permission('read')
        if (doc.docstatus != 1 or doc.company != plan['company']
                or str(doc.posting_date) > plan['posting_date']):
            raise ValueError('Posted clearing voucher must precede the funding deposit')
        rows = frappe.get_all('GL Entry', filters=dict(company=plan['company'], account=match['account'],
            voucher_type=doctype, voucher_no=name, is_cancelled=0), fields=['debit', 'credit'])
        total = sum(_money(row.debit) - _money(row.credit) for row in rows)
        if not rows or not total or total != Decimal(match['amount']):
            raise ValueError('Funding lines do not tie to the posted clearing voucher')
        receipts.append(lock_receipt('clover_clearing_voucher',
            [plan['company'], match['account'], doctype, name], identity))
    return receipts


def _amounts(rows):
    return sorted((row.get('account'), _money(row.get('debit_in_account_currency') or 0),
                   _money(row.get('credit_in_account_currency') or 0)) for row in rows)


def _revision(journal):
    return hashlib.sha256(frappe.as_json(journal.as_dict()).encode()).hexdigest()


def _verify_bank(batch, config):
    evidence = batch['bank']
    name = evidence.get('transaction')
    if not isinstance(name, str) or not name.strip():
        raise ValueError('Existing ERP Bank Transaction required')
    bank = frappe.get_doc('Bank Transaction', name, for_update=True)
    bank.check_permission('read')
    account = frappe.get_doc('Bank Account', bank.bank_account)
    account.check_permission('read')
    deposit = batch['kind'] == 'deposit'
    amount = _money(evidence['amount'])
    if (bank.docstatus != 1 or bank.status != 'Unreconciled' or bank.payment_entries
            or account.account != config['bank'] or bank.currency != batch['currency']
            or bank.transaction_id != evidence['reference'] or str(bank.date) != evidence['date']
            or _money(bank.unallocated_amount) != amount
            or _money(bank.deposit) != (amount if deposit else 0)
            or _money(bank.withdrawal) != (0 if deposit else amount)):
        raise ValueError('Bank evidence differs or was already allocated')


def draft_deposit_reversal(batch, reversal):
    """Private staging call for one exact returned deposit, including reversed fees."""
    from datetime import date
    from rootedops_commerce.settlement_contract import field
    if not {'System Manager', 'Accounts Manager'} & set(frappe.get_roles()):
        frappe.throw('Commerce finance role required', frappe.PermissionError)
    config = frappe.conf.get('commerce_clover_settlement_pilot') or {}
    if frappe.local.site not in STAGING or config.get('enabled') is not True:
        raise ValueError('Isolated pilot required')
    plan = settlement_plan(batch, config)
    evidence = reversal['bank']
    ref = field(evidence['reference'])
    day = date.fromisoformat(evidence['date']).isoformat()
    if (batch['kind'] != 'deposit' or evidence['kind'] != 'returned_deposit'
            or reversal['existing_matches'] != [] or ref == plan['bank_reference']
            or day < plan['posting_date'] or _money(evidence['amount']) != _money(batch['net'])
            or config.get('reversal_sha256') != approval(reversal, dict(batch=batch, plan=plan))):
        raise ValueError('Exact approved returned deposit required')
    identity = [plan['environment'], plan['merchant'], plan['reference']]
    original = lock_receipt('clover_funding', identity, {'batch': batch, 'plan': plan})
    if not original.result:
        raise ValueError('Original funding receipt required')
    name = json.loads(original.result)['journal_entry']
    posted = frappe.get_doc('Journal Entry', name, for_update=True)
    posted.check_permission('read')
    if (posted.docstatus != 1 or posted.company != plan['company']
            or posted.cheque_no != plan['bank_reference'] or posted.voucher_type != 'Bank Entry'
            or str(posted.posting_date) != plan['posting_date']
            or _amounts(posted.accounts) != _amounts(plan['accounts'])
            or _revision(posted) != reversal['posted_revision']):
        raise ValueError('Posted settlement differs from approved original')
    receipt = lock_receipt('clover_returned_deposit', [plan['company'], name], reversal)
    if receipt.result:
        result = json.loads(receipt.result)
        existing = frappe.get_doc('Journal Entry', result['journal_entry'])
        existing.check_permission('read')
        if existing.docstatus != 0 or _revision(existing) != result['revision']:
            raise ValueError('Returned deposit draft changed')
        return result
    bank = lock_receipt('clover_bank_line', [plan['company'], config['bank'], ref], identity)
    if bank.result or frappe.db.exists('Journal Entry', {'company': plan['company'], 'cheque_no': ref}):
        raise ValueError('Reversal bank reference already used')
    if plan['environment'] == 'live':
        _verify_bank(dict(kind='returned_deposit', currency=plan['currency'], bank=evidence), config)
    rows = [dict(account=r['account'], debit_in_account_currency=r['credit_in_account_currency'],
                 credit_in_account_currency=r['debit_in_account_currency']) for r in plan['accounts']]
    journal = frappe.get_doc(dict(doctype='Journal Entry', voucher_type='Bank Entry',
        company=plan['company'], posting_date=day, cheque_no=ref, cheque_date=day,
        user_remark='Returned Clover deposit ' + name, accounts=rows)).insert()
    journal.reload()
    if journal.docstatus != 0 or _amounts(journal.accounts) != _amounts(rows):
        raise ValueError('Unexpected reversal lines')
    result = dict(status='draft', original=name, journal_entry=journal.name, revision=_revision(journal))
    finish(bank, result)
    return finish(receipt, result)
