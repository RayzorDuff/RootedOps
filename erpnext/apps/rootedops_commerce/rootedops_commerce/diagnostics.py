"""Sanitized failure responses for machine-to-machine commerce RPCs."""
from functools import wraps
import json
import re
from uuid import uuid4

import frappe


def commerce_rpc(function):
    """Let direct Python callers keep native exceptions and transaction ownership."""

    @wraps(function)
    def invoke(*args, **kwargs):
        if not getattr(getattr(frappe, 'local', None), 'request', None):
            return function(*args, **kwargs)
        try:
            return function(*args, **kwargs)
        except Exception as error:
            error_type = type(error).__name__
            status = getattr(error, 'http_status_code', 500)
            if isinstance(error, (ValueError, KeyError)) and status == 500:
                status = 422
            if type(status) is not int or not 400 <= status <= 599:
                status = 500
            # Code locations and the refused document type and permission only. Error text, other
            # traceback locals and the Frappe message context can contain credentials or PII.
            # A fault in the explanation must never replace the sanitized answer.
            try:
                from rootedops_commerce.posting_trial import explain
                refusal = explain(error)
            except Exception:
                refusal = {}
        del args, kwargs
        request_id = frappe.get_request_header('X-Request-ID') or ''
        if not re.fullmatch(r'[0-9a-f]{32}', request_id):
            request_id = uuid4().hex
        frappe.db.rollback()
        frappe.clear_messages()
        diagnostic = dict(
            operation=function.__name__,
            exc_type=error_type,
            correlation=request_id,
            status=status,
            retryable=(status >= 500 or status in (408, 429)),
            error_category=(
                'admission_limit' if error_type == 'CommerceAdmissionLimitError'
                else 'permission' if status in (401, 403)
                else 'validation' if 400 <= status < 500
                else 'transient'
            ),
        )
        if diagnostic['error_category'] == 'permission':
            # The caller's own rights by name, so that a repair does not start with a guess.
            try:
                from rootedops_commerce.posting_trial import restricted_by
                from rootedops_commerce.worker_access import missing
                diagnostic['missing_permissions'] = missing()
                if refusal.get('document_type'):
                    # Also when the role holds it: then a rule about this one document refused.
                    named = f"{refusal['document_type']}:{refusal['permission']}"
                    diagnostic['missing_permissions'] = [named] + [n for n in diagnostic['missing_permissions'] if n != named]
                refusal['user_permissions_on'] = restricted_by()
            except Exception:
                diagnostic['missing_permissions'] = None
            frappe.clear_messages()
        # Frappe writes only errors to its files in production, so a warning would be lost.
        frappe.logger('rootedops_commerce').error('%s', json.dumps(dict(diagnostic, refusal=refusal)))
        from werkzeug.wrappers import Response
        return Response(json.dumps(diagnostic), status=status, mimetype='application/json',
                        headers={'X-Request-ID': request_id, 'Cache-Control': 'no-store'})

    return invoke
