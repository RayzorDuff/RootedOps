"""The signed Woo action carries a scoped digest and stable ID, without profile data."""
import json
import os
import re
import subprocess
import sys
from uuid import uuid4
from urllib.parse import urlsplit

from orders import authenticate

PROVIDER = 'woocommerce-customer'
ACTION = 'woocommerce_rootedops_customer_profile_saved'
LEGACY_ACTION = 'rootedops_customer_profile_saved'


def normalize_signal(raw, signature, secrets, site):
    receipt = authenticate(raw, signature, secrets)
    body = json.loads(raw)
    if (not isinstance(body, dict) or set(body) != {'action', 'arg'}
            or body['action'] not in (ACTION, LEGACY_ACTION)):
        raise ValueError('Unknown customer action')
    event = body['arg']
    if not isinstance(event, dict) or set(event) != {'id', 'scope', 'event', 'digest'}:
        raise ValueError('Invalid customer signal')
    if (type(event['id']) is not int or not 0 < event['id'] < 2**63
            or event['scope'] not in ('registered', 'account', 'billing', 'shipping')
            or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', event['event'])
            or not re.fullmatch(r'[0-9a-f]{64}', event['digest'])):
        raise ValueError('Invalid customer signal')
    return dict(event, site_key=site, event_id=receipt, provider=PROVIDER,
                external_order_id=str(event['id']), revision=0)


class ERPRequestError(RuntimeError):
    def __init__(self, *, endpoint, operation, status, classification, correlation, retryable, missing=()):
        self.classification = classification
        self.retryable = retryable
        self.missing = tuple(missing)  # ERPNext permissions such as 'Sales Invoice:submit'
        super().__init__(f'ERP operation={operation} endpoint={endpoint} status={status} '
                         f'classification={classification} correlation={correlation} retryable={retryable}'
                         + (f' missing={",".join(self.missing)}' if self.missing else ''))


def request_erp_customer(url, authorization, method, payload):
    """Shared ERP HTTPS transport. Keep credentials and payload out of argv."""
    parsed = urlsplit(url)
    match = re.fullmatch(r'/api/method/(rootedops_commerce\.[a-z_]+\.[a-z_]+)', parsed.path)
    if parsed.scheme != 'https' or method != 'POST':
        raise ValueError('ERP method delivery requires an HTTPS POST')
    if any(ord(char) < 32 for char in authorization):
        raise ValueError('Invalid ERP authorization header')
    endpoint = match[1] if match else 'erp_method'
    operation = endpoint.rsplit('.', 1)[-1]
    if operation == 'stage_order' and json.loads(payload['payload']).get('preflight') is True:
        operation = 'order_preflight'
    correlation = uuid4().hex
    config = ('header = ' + json.dumps('Authorization: ' + authorization) + '\n'
              + 'header = ' + json.dumps('X-Request-ID: ' + correlation) + '\n'
              + 'data-binary = ' + json.dumps(json.dumps(payload)) + '\n')
    local_origin = []
    if (os.environ.get('COMMERCE_ERP_LOCAL_TLS') == '1'
            and parsed.netloc == 'erp.danks.store'):
        # Preserve the canonical TLS name and certificate verification at the origin.
        local_origin = ['--resolve', 'erp.danks.store:443:127.0.0.1',
                        '--noproxy', 'erp.danks.store']
    ca_file = os.environ.get('COMMERCE_ISOLATED_CA_FILE', '')
    if ca_file and (parsed.hostname or '').endswith('.test'):
        # Isolated acceptance target (isolated_target.py): its private CA, never for production names.
        local_origin += ['--cacert', ca_file]
    result = subprocess.run(
        ['curl', '--disable', '--config', '-', '--silent', '--max-time', '60',
         '--proto', '=https', *local_origin, '--header', 'Content-Type: application/json',
         '--write-out', '\n%{http_code}', url],
        input=config, text=True, capture_output=True, check=False,
    )
    body, _, code = result.stdout.rpartition('\n')
    status = int(code) if re.fullmatch(r'[0-9]{3}', code) and code != '000' else None
    classification = 'transport'
    retryable = True
    missing = ()
    if not result.returncode and status and 200 <= status < 300:
        try:
            response = json.loads(body)
            if isinstance(response, dict):
                return response
        except ValueError:
            pass
        classification = 'invalid_response'
    elif status:
        retryable = status in (408, 429) or status >= 500
        classification = 'http_error'
        try:
            exception = json.loads(body)
        except ValueError:
            exception = None
        if isinstance(exception, dict):
            classifications = {'PermissionError': 'permission', 'CommercePricingError': 'native_pricing',
                               'CommerceTaxClassError': 'tax_class',
                               'CommerceAdmissionLimitError': 'admission_limit'}
            classification = classifications.get(str(exception.get('exc_type')), classification)
            if classification != 'http_error':
                retryable = False
            if classification == 'permission' and isinstance(exception.get('missing_permissions'), list):
                missing = [name for name in exception['missing_permissions']
                           if isinstance(name, str) and re.fullmatch(r'[A-Za-z][A-Za-z ]{1,60}:[a-z]{4,8}', name)]
    error = ERPRequestError(endpoint=endpoint, operation=operation, status=status,
                            classification=classification, correlation=correlation, retryable=retryable, missing=missing)
    print(error, file=sys.stderr)
    raise error


def deliver_customer(inbox, erp_base, authorization, request, *, site):
    claim = inbox.claim(provider=PROVIDER, site=site, lease_seconds=300)
    if not claim:
        return False
    try:
        payload = {field: claim['payload'][field] for field in ('site_key', 'id', 'scope', 'digest')}
        receipt = claim['erp_receipt']
        if receipt is None:
            result = request(
                erp_base + '/api/method/rootedops_commerce.customer_sync.consume_signal',
                authorization, 'POST', {'payload': json.dumps(payload)},
            )['message']
            receipt = {'status': result['status']}
            if receipt['status'] == 'awaiting_registration':
                inbox.fail(claim, 'mapping_review')
                return True
            inbox.record(claim, 'erp', receipt)
        inbox.record(claim, 'mp', {'status': 'not_applicable'})
        inbox.finish(claim)
    except Exception:
        inbox.fail(claim, 'target_error')
    return True
