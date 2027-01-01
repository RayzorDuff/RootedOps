"""Post one staged cash order over HTTP as the order worker, with the applications that production has installed.

test_routine_order.py stages the order and keep() commits it, so that it is an order from an earlier day of work, as in
production. main() then runs outside the server, like the worker: first with a rule about one document that no role check
can see, then without it. Disposable CI sites only.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

import frappe

PACKET, KEY, SECRET = Path('/tmp/posting-packet.json'), 'posting-ci', 'synthetic-secret'
CORRELATION = '0123456789abcdef0123456789abcdef'


def keep(receipt, signature, conf):
    from rootedops_commerce.tests.order_worker import USER
    assert conf['allow_tests']
    user = frappe.get_doc('User', USER)
    user.api_key, user.api_secret = KEY, SECRET
    user.save(ignore_permissions=True)
    path = Path(frappe.get_site_path('site_config.json'))
    site = json.loads(path.read_text()) | {k: v for k, v in conf.items() if k.startswith('commerce_')}
    path.write_text(json.dumps(site, default=str))
    PACKET.write_text(json.dumps(dict(payload=json.dumps(receipt), signature=signature)))
    frappe.db.commit()
    # Leave before the test framework removes its fixtures.
    print('POSTING_FIXTURE_KEPT', flush=True)
    os._exit(0)


def main(site):
    import requests
    from rootedops_commerce import posting_trial
    from rootedops_commerce.tests.order_worker import USER
    packet = json.loads(PACKET.read_text())
    data = json.loads(packet['payload'])
    order = data['sales_order']

    def call(method, body):
        answer = requests.post('http://127.0.0.1:8099/api/method/rootedops_commerce.' + method, json=body, timeout=120, headers={
            'Host': site, 'Authorization': f'token {KEY}:{SECRET}', 'X-Request-ID': CORRELATION})
        return answer.status_code, answer.json()

    def attempt():
        # As an operator runs it: the file on standard input of a separate process.
        run = subprocess.run([sys.executable, '-', site, data['external_order_id']], input=Path(posting_trial.__file__).read_text(),
                             text=True, capture_output=True)
        assert run.returncode == 0, run.stderr[-2000:]
        report = json.loads(run.stdout)
        print('trial', json.dumps(report))
        assert report['rolled_back'] is True and state() == nothing, (report, state())
        for private in (data['amount'], SECRET, customer):
            assert private not in run.stdout, private
        return report

    def state():
        frappe.db.rollback()
        return (frappe.db.get_value('Sales Order', order, 'docstatus'), frappe.db.count('Sales Invoice Item', dict(sales_order=order, docstatus=1)),
                frappe.db.count('Payment Entry', dict(reference_no='mp-cash:' + data['receipt_id'], docstatus=1)))

    frappe.init(site=site)
    frappe.connect()
    try:
        nothing, customer = (0, 0, 0), frappe.db.get_value('Sales Order', order, 'customer')
        assert state() == nothing, state()
        print('apps', frappe.get_installed_apps())
        # The production symptom: every role permission is present and reading works, but posting is refused.
        other = frappe.get_all('Account', filters=dict(is_group=0, name=['!=', frappe.conf.commerce_routine_order['cash']['cash_account']]), pluck='name', limit=1)[0]
        rule = frappe.get_doc(dict(doctype='User Permission', user=USER, allow='Account', for_value=other, apply_to_all_doctypes=0,
                                   applicable_for='Payment Entry')).insert(ignore_permissions=True)
        frappe.db.commit()
        status, access = call('worker_access.check', {})
        assert (status, access['message']['missing'], access['message']['ready']) == (200, [], False), access
        assert access['message']['user_permissions_on'] == ['Account'], access
        assert call('routine_cash.read_receipt', dict(packet, allow_missing=True)) == (200, {'message': {'status': 'not_posted'}})
        status, refused = call('routine_cash.post_receipt', packet)
        assert (status, refused['exc_type'], refused['missing_permissions']) == (403, 'PermissionError', ['Payment Entry:create']), refused
        assert state() == nothing, state()
        lines = [line for path in (Path('../logs/rootedops_commerce.log'), Path(site, 'logs/rootedops_commerce.log')) if path.is_file()
                 for line in path.read_text().splitlines() if CORRELATION in line]
        assert lines, 'The refusal is not in the log'
        logged = json.loads(lines[0][lines[0].index('{'):])
        assert (logged['refusal']['document_type'], logged['refusal']['level']) == ('Payment Entry', 'document'), logged
        assert customer not in lines[0] and data['amount'] not in lines[0]
        report = attempt()
        assert (report['posted'], report['document_type'], report['permission'], report['level'], report['user_permissions_on']) == (
            False, 'Payment Entry', 'create', 'document', ['Account']), report
        # Removing exactly that rule is the repair. No permission is added.
        frappe.delete_doc('User Permission', rule.name, ignore_permissions=True)
        frappe.db.commit()
        assert call('worker_access.check', {})[1]['message']['ready'] is True
        assert attempt()['posted'] is True
        status, first = call('routine_cash.post_receipt', packet)
        assert status == 200, first
        assert call('routine_cash.post_receipt', packet) == (200, first) == call('routine_cash.read_receipt', packet)
        assert state() == (1, 1, 1), state()
        paid = frappe.get_doc('Payment Entry', first['message']['payment_entry'])
        assert (paid.paid_to, paid.bank_account) == (frappe.conf.commerce_routine_order['cash']['cash_account'], None), paid.as_dict()
        assert frappe.db.count('Bank Account', dict(is_company_account=1, is_default=1, company=paid.company)) == 1
        print('CASH_POSTING_HTTP_OK')
    finally:
        frappe.destroy()


if __name__ == '__main__':
    main(sys.argv[1])
