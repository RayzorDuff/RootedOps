"""Restricted server-side intake status and requeue for already-held orders."""

import hmac
import json
import re
from urllib.parse import quote


def mount_operator_admission(webhooks, inbox, mp, site, token, summarize, ledger, *, erp_origin=None):
    if not re.fullmatch(r'[A-Za-z0-9_-]{43,128}', token):
        raise ValueError('Use a dedicated high-entropy operator admission token')
    prefix = '/operator/admission/'

    def application(environ, start_response):
        path = environ.get('PATH_INFO', '')
        if not path.startswith(prefix):
            return webhooks(environ, start_response)
        status, response = '404 Not Found', {'error': 'not_found'}
        valid = hmac.compare_digest(environ.get('HTTP_AUTHORIZATION', '').encode(),
                                    ('Bearer ' + token).encode())
        match = re.fullmatch(r'([1-9][0-9]{0,18})(?:/retry/([a-f0-9]{64}))?', path[len(prefix):])
        if valid and match and int(match[1]) < 2**63 and not environ.get('QUERY_STRING'):
            key = ('woocommerce', site, match[1])
            method = environ.get('REQUEST_METHOD')
            try:
                if method == 'GET' and not match[2]:
                    report = summarize(inbox.order_status(key), ledger(mp, key))
                    # Only the configured operator route receives authenticated ERP links.
                    # Keep raw receipts, customer data and processor IDs private.
                    details = report.pop('ledger', {})
                    report['inventory'] = {k: details.get(k) for k in (
                        'held_units', 'shipped_units', 'reservation_confirmed', 'inventory_committed')}
                    report['erp_links'] = {k: bool(details.get(k)) for k in (
                        'sales_order', 'sales_invoice', 'payment_entry')}
                    if erp_origin:
                        report['erp_documents'] = {
                            key: erp_origin + '/app/' + key.replace('_', '-') + '/' + quote(details[key], safe='')
                            for key, present in report['erp_links'].items() if present
                        }
                    status, response = '200 OK', report
                elif method == 'POST' and match[2] and environ.get('CONTENT_LENGTH', '') in ('', '0'):
                    if inbox.requeue_held_order(key, match[2]) or inbox.requeue_routine_finance(key, match[2]):
                        status, response = '202 Accepted', {'state': 'pending'}
                    else:
                        status, response = '409 Conflict', {'error': 'receipt_requires_review'}
            except Exception:
                status, response = '503 Service Unavailable', {'error': 'admission_status_unavailable'}
        body = json.dumps(response, default=str).encode()
        start_response(status, [('Content-Type', 'application/json'), ('Cache-Control', 'no-store'),
                                ('Content-Length', str(len(body)))])
        return [body]

    return application
