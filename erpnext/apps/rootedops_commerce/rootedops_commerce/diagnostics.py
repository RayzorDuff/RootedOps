"""Sanitized failure responses for machine-to-machine commerce RPCs."""
from functools import wraps
import json
import re
from traceback import walk_tb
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
            # Capture code locations only. Error text, traceback locals and the
            # Frappe request/message context can contain credentials or PII.
            frames = [(frame.f_code.co_name, line) for frame, line in walk_tb(error.__traceback__)]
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
                from rootedops_commerce.worker_access import missing
                diagnostic['missing_permissions'] = missing()
            except Exception:
                diagnostic['missing_permissions'] = None
            frappe.clear_messages()
        frappe.logger('rootedops_commerce').warning('%s', json.dumps(dict(diagnostic, frames=frames[-8:])))
        from werkzeug.wrappers import Response
        return Response(json.dumps(diagnostic), status=status, mimetype='application/json',
                        headers={'X-Request-ID': request_id, 'Cache-Control': 'no-store'})

    return invoke
