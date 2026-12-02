#!/usr/bin/env python3
"""Read-only loopback HTTP acceptance adapter; never follows redirects."""
import argparse
import json
import os
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
from recovery_orchestrator import write


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check(urls, readiness=False):
    if not urls:
        return 1, {'status': 'failed', 'checks': 0}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    passed = 0
    for url in urls:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', '::1') or parsed.username or parsed.password or parsed.query or parsed.fragment:
            return 1, {'status': 'failed', 'classification': 'non_loopback_or_sensitive_url', 'checks': passed}
        try:
            with opener.open(url, timeout=5) as response:
                code = response.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        except (urllib.error.URLError, TimeoutError, OSError):
            return (75 if readiness else 1), {'status': 'failed', 'classification': 'service_unavailable', 'checks': passed}
        if code != 200:
            return (75 if readiness and code in (502, 503, 504) else 1), {
                'status': 'failed', 'classification': 'http_response_not_200', 'checks': passed}
        passed += 1
    return 0, {'status': 'passed', 'checks': passed,
               'scope': 'Loopback HTTP 200 only; authentication/security/business workflows unproven'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', action='append', required=True)
    parser.add_argument('--readiness', action='store_true')
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    code, result = check(args.url, args.readiness)
    write(args.receipt, result, exclusive=True)
    raise SystemExit(code)
