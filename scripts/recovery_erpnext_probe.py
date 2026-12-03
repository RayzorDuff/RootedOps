#!/usr/bin/env python3
"""ERP synthetic-user login/Desk/metadata/logout probe, literal loopback only."""
import argparse
import http.cookiejar
import json
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
from recovery_http_acceptance import NoRedirect
from recovery_orchestrator import Blocked, read, write


def probe(base, credentials):
    url = urllib.parse.urlsplit(base)
    if (url.scheme != 'http' or url.hostname not in ('127.0.0.1', '::1')
            or url.username or url.password or url.query or url.fragment or url.path not in ('', '/')):
        raise Blocked('erp_loopback_required')
    if credentials.get('synthetic_user') is not True:
        raise Blocked('synthetic_erp_fixture_required')
    cookies = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                        urllib.request.HTTPCookieProcessor(cookies))
    def request(path, data=None):
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(base.rstrip('/') + path, data=body,
                                     headers={'Content-Type': 'application/json', 'Accept': 'application/json'})
        with opener.open(req, timeout=30) as response:
            return response.read()
    logged_in = False
    try:
        login = json.loads(request('/api/method/login', {'usr':credentials['user'], 'pwd':credentials['password']}))
        logged_in = True
        actor = json.loads(request('/api/method/frappe.auth.get_logged_user'))
        if actor.get('message') != credentials['user'] or login.get('message') != 'Logged In':
            raise Blocked('erp_authenticated_identity_failed')
        if not request('/app'):
            raise Blocked('erp_desk_empty')
        meta = json.loads(request('/api/method/frappe.desk.form.load.getdoctype?doctype=Sales%20Order'))
        docs = meta.get('docs', [])
        if not any(d.get('name') == 'Sales Order' and d.get('doctype') == 'DocType' and d.get('fields') for d in docs):
            raise Blocked('erp_sales_order_metadata_failed')
        request('/api/method/logout', {}); logged_in = False
        try:
            actor = json.loads(request('/api/method/frappe.auth.get_logged_user'))
            revoked = actor.get('message') == 'Guest'
        except urllib.error.HTTPError as exc:
            revoked = exc.code in (401, 403)
        if not revoked:
            raise Blocked('erp_session_not_revoked')
        return {'authenticated_login':True, 'desk_access':True,
                'sales_order_metadata':True, 'logout_revoked':True}
    finally:
        if logged_in:
            # A cleanup failure is a failed probe; never hide leaked sessions.
            request('/api/method/logout', {})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base-url', required=True)
    p.add_argument('--credentials', type=Path, required=True)
    p.add_argument('--context', required=True)
    p.add_argument('--receipt', type=Path, required=True)
    a = p.parse_args()
    assertions = probe(a.base_url, read(a.credentials))
    write(a.receipt, {'status':'passed', 'category':'synthetic-mutation', 'external_operations':False,
                     'context':json.loads(a.context), 'assertions':assertions}, exclusive=True)


if __name__ == '__main__': main()
