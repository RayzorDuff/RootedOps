#!/usr/bin/env python3
"""Project one order-admission role's settings from the private RootedOps dotenv.

Roles are separate capabilities. A role file contains only the names allowed for
that role, so the webhook receiver never holds ERP, Clover or operator secrets,
and the operator API never holds payment or ERP posting credentials.
"""
import argparse
import os
from pathlib import Path
import re
import stat
import tempfile

ROLES = {
    # Authenticated Woo webhook intake into the durable inbox only.
    'receiver': {
        'required': {'COMMERCE_LIVE_INBOX_DSN', 'COMMERCE_LIVE_WEBHOOK_SECRET'},
        'optional': set(),
    },
    # Routine admission: inbox, MP, ERP, read-only Clover verification and evidence keys.
    'worker': {
        'required': {'COMMERCE_LIVE_INBOX_DSN', 'COMMERCE_LIVE_MP_DSN', 'ERP_AUTHORIZATION',
                     'COMMERCE_CAPTURE_EVIDENCE_KEY', 'COMMERCE_CHANNEL_TAX_EVIDENCE_KEY',
                     'CLOVER_LIVE_MERCHANT_ID', 'CLOVER_LIVE_PRIVATE_KEY'},
        'optional': {'CLOVER_LIVE_PLATFORM_TOKEN', 'COMMERCE_JURISDICTION_EVIDENCE_KEY',
                     'COMMERCE_SHIPMENT_EVIDENCE_KEY', 'COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY',
                     'COMMERCE_ERP_LOCAL_TLS', 'COMMERCE_ORDER_ERP_AUTHORIZATION', 'WOO_MP_AUTHORIZATION',
                     # Signs recorded cash receipts for ERPNext. Used only with routine_order_policy.cash.
                     'COMMERCE_CASH_EVIDENCE_KEY'},
    },
    'checkout-tax': {
        'required': {'COMMERCE_CHECKOUT_TAX_TOKEN', 'COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY'},
        # The read-only ERPNext identity supplies current product identity and classification.
        'optional': {'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION', 'COMMERCE_CATALOG_ERP_ORIGIN',
                     'COMMERCE_JURISDICTION_EVIDENCE_KEY', 'COMMERCE_CHECKOUT_RESOLVER_TOKEN',
                     'COMMERCE_CO_TTR_API_TOKEN', 'COMMERCE_CHECKOUT_CATALOG_RUNTIME',
                     'COMMERCE_CO_ADMIN_METADATA_CACHE',
                     'COMMERCE_TAX_METADATA_URL', 'COMMERCE_TAX_METADATA_TOKEN'},
    },
    # Reviewed stock publication (scripts/commerce_stock_publish_local.py): restricted MP DSN only.
    'stock': {
        'required': {'COMMERCE_STOCK_MP_DSN'},
        'optional': set(),
    },
    'gift-worker': {
        'required': {'COMMERCE_LIVE_INBOX_DSN', 'COMMERCE_LIVE_MP_DSN', 'ERP_AUTHORIZATION',
                     'COMMERCE_CHANNEL_TAX_EVIDENCE_KEY'},
        # The last two are used only with shipment_delivery_enabled.
        'optional': {'COMMERCE_ORDER_ERP_AUTHORIZATION', 'COMMERCE_SHIPMENT_EVIDENCE_KEY', 'WOO_MP_AUTHORIZATION'},
    },
    # Appsmith-facing status, guided decisions, and bounded requeue. No payment or ERP posting credential.
    'operator': {
        'required': {'COMMERCE_OPERATOR_INBOX_DSN', 'COMMERCE_OPERATOR_MP_DSN', 'COMMERCE_ORDER_OPERATOR_TOKEN'},
        # Private bridge address reachable by the Appsmith container; default is loopback.
        # Decision mutations require server-verified identity: either actor-bound tokens
        # (COMMERCE_ORDER_ACTOR_TOKENS_FILE) or proxy-signed identity assertions
        # (COMMERCE_ORDER_DECISION_TOKEN + COMMERCE_OPERATOR_IDENTITY_KEY).
        'optional': {
            'COMMERCE_OPERATOR_BIND',
            'COMMERCE_ORDER_DECISION_TOKEN',
            'COMMERCE_ORDER_DECISION_PRINCIPAL',
            'COMMERCE_OPERATOR_IDENTITY_KEY',
            'COMMERCE_ORDER_ACTOR_TOKENS_FILE',
        },
    },
    # Catalog tax reconciliation coordinator: MP catalog worker role + ERP/Woo readback + participant auth.
    'catalog-tax': {
        'required': {'COMMERCE_CATALOG_MP_DSN', 'ERP_AUTHORIZATION', 'WOO_AUTHORIZATION',
                     'COMMERCE_CATALOG_PARTICIPANT_ERP_TOKEN', 'COMMERCE_CATALOG_PARTICIPANT_WORKER_TOKEN',
                     'COMMERCE_CATALOG_PARTICIPANT_WOO_TOKEN', 'COMMERCE_CATALOG_PARTICIPANT_CHECKOUT_TOKEN'},
        'optional': {'COMMERCE_CATALOG_TLS_CA_FILE', 'COMMERCE_CATALOG_TLS_CLIENT_CERT',
                     'COMMERCE_CATALOG_TLS_CLIENT_KEY'},
    },
    # Individual private catalog participant service (erp, worker, woo, checkout).
    'catalog-participant': {
        'required': {'COMMERCE_CATALOG_PARTICIPANT_TOKEN', 'COMMERCE_CATALOG_MP_DSN',
                     'ERP_AUTHORIZATION', 'WOO_AUTHORIZATION'},
        'optional': {'COMMERCE_CATALOG_TLS_CERT', 'COMMERCE_CATALOG_TLS_KEY',
                     'COMMERCE_CATALOG_TLS_CLIENT_CA'},
    },
    # On-demand catalog request endpoint for n8n (MP 099): restricted MP catalog worker login,
    # ERP and Woo catalog credentials, explicit HTTPS origins and its own bearer token.
    'catalog-requests': {
        'required': {'COMMERCE_CATALOG_MP_DSN', 'ERP_AUTHORIZATION', 'WOO_AUTHORIZATION',
                     'COMMERCE_CATALOG_ERP_ORIGIN', 'COMMERCE_CATALOG_WOO_ORIGIN',
                     'COMMERCE_CATALOG_REQUESTS_TOKEN'},
        # Dedicated least-privilege ERPNext identity (profile catalog-requests); preferred when set.
        'optional': {'COMMERCE_CATALOG_SITE_KEY', 'COMMERCE_CATALOG_ERP_AUTHORIZATION'},
    },
    # On-demand ERPNext Item Group refresh for n8n: read-only ERP credential, no WooCommerce credential.
    'catalog-metadata': {
        'required': {'COMMERCE_CATALOG_MP_DSN', 'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION',
                     'COMMERCE_CATALOG_ERP_ORIGIN', 'COMMERCE_CATALOG_METADATA_TOKEN'},
        'optional': {'COMMERCE_CATALOG_SITE_KEY'},
    },
    # On-demand Colorado DR 1002/SUTS municipal administration metadata refresh for n8n (#342):
    # no ERP, Woo, Clover, or DB credentials — only its private bridge URL and bearer token.
    'tax-metadata': {
        'required': {'COMMERCE_TAX_METADATA_TOKEN', 'COMMERCE_TAX_METADATA_URL'},
        'optional': {'COMMERCE_CO_ADMIN_METADATA_CACHE', 'COMMERCE_TAX_METADATA_MAX_AGE_HOURS',
                     'COMMERCE_TAX_METADATA_WARN_EXPIRY_DAYS'},
    },
    # Actual postage reconciliation worker: restricted MP postage role + ERP accounting + proof key.
    'postage': {
        'required': {'MP_POSTAGE_DSN', 'ERP_AUTHORIZATION', 'COMMERCE_POSTAGE_EVIDENCE_KEY'},
        'optional': set(),
    },
    # Customer fulfillment event synchronizer: read-only MP + authenticated WooCommerce REST API.
    # WooCommerce and its existing WordPress mailer own customer email transport and sender identity.
    'notifications': {
        'required': {'COMMERCE_LIVE_MP_DSN', 'COMMERCE_WOO_FULFILLMENT_AUTHORIZATION'},
        # The key signs completion of orders that need no payment and can never sign a paid order.
        # The DSN is a login of its own; without it this role shares the order worker's login.
        # Clover reads are projected only together with the paid completion key.
        # The token admits n8n to the on-demand endpoint (commerce_worker_endpoint.py); the timer ignores it.
        'optional': {'COMMERCE_NOTIFICATIONS_TOKEN', 'DANK_MP_ZERO_BALANCE_KEY', 'COMMERCE_NOTIFICATIONS_MP_DSN', 'DANK_MP_PAID_COMPLETION_KEY',
                     'DANK_MP_CASH_COMPLETION_KEY', 'CLOVER_LIVE_MERCHANT_ID', 'CLOVER_LIVE_PRIVATE_KEY', 'CLOVER_LIVE_PLATFORM_TOKEN'},
    },
    # WordPress background work and missed order webhooks: read-only inbox login, no API credential.
    'woo-scheduler': {
        'required': {'COMMERCE_OPERATOR_INBOX_DSN'},
        'optional': set(),
    },
}
FORBIDDEN_VALUES = ('INJECT', 'CHANGE_ME', 'your_')


class InvalidDSN(ValueError):
    pass


class MissingSetting(ValueError):
    pass


def dotenv_dsn(value):
    """Remove one dotenv layer only. Leave libpq quotes and escapes intact."""
    value = value.strip()
    if not value or '\x00' in value:
        raise InvalidDSN('Missing or malformed DSN')
    if value[0] not in ("'", '"'):
        return value
    quote = value[0]
    result = []
    i = 1
    while i < len(value):
        char = value[i]
        if char == quote:
            if i != len(value) - 1 or not result:
                break
            return ''.join(result)
        if quote == '"' and char == '\\' and value[i+1:i+2] in ('\\', '"', '$', "`"):
            i += 1
            char = value[i]
        result.append(char)
        i += 1
    raise InvalidDSN('Malformed DSN quoting')


def systemd_dsn(value):
    # Unquoted libpq escapes would otherwise be consumed by EnvironmentFile.
    if value.startswith(("'", '"')) or '\\' not in value:
        return value
    for char in ('\\', '"', '$', "`"):
        value = value.replace(char, chr(92) + char)
    return '"' + value + '"'


def project(source, destination, role):
    spec = ROLES[role]
    allowed = spec['required'] | spec['optional']
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    seen = {}
    with os.fdopen(fd) as file:
        mode = os.fstat(file.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) & 0o077:
            raise ValueError('Private regular RootedOps dotenv required')
        for line in file:
            name, separator, value = line.partition('=')
            name = name.strip()
            if not separator or name not in allowed:
                continue
            if name in seen:
                raise ValueError('Duplicate order worker setting ' + name)
            value = value.strip()
            if not value:
                if name in spec['optional']:
                    continue
                raise MissingSetting('Unset or placeholder order worker setting ' + name)
            if any(marker in value for marker in FORBIDDEN_VALUES) or '\n' in value:
                raise MissingSetting('Unset or placeholder order worker setting ' + name)
            if name.endswith('_DSN'):
                dotenv_dsn(value)
                value = systemd_dsn(value)
            seen[name] = value
    # Dedicated order worker identity (profile order-worker); it replaces the shared ERPNext key for this role only.
    if 'COMMERCE_ORDER_ERP_AUTHORIZATION' in seen:
        seen['ERP_AUTHORIZATION'] = seen.pop('COMMERCE_ORDER_ERP_AUTHORIZATION')
    missing = sorted(spec['required'] - set(seen))
    if missing:
        raise MissingSetting('Missing order worker settings: ' + ', '.join(missing))
    if role == 'operator':
        if len(seen['COMMERCE_ORDER_OPERATOR_TOKEN']) < 43:
            raise ValueError('Operator token must be high entropy')
        if 'COMMERCE_ORDER_DECISION_TOKEN' in seen and len(seen['COMMERCE_ORDER_DECISION_TOKEN']) < 43:
            raise ValueError('Operator decision token must be high entropy')
        if 'COMMERCE_OPERATOR_IDENTITY_KEY' in seen and len(seen['COMMERCE_OPERATOR_IDENTITY_KEY']) < 32:
            raise ValueError('Operator identity signing key must be high entropy')
        seen['COMMERCE_LIVE_INBOX_DSN'] = seen.pop('COMMERCE_OPERATOR_INBOX_DSN')
        seen['COMMERCE_LIVE_MP_DSN'] = seen.pop('COMMERCE_OPERATOR_MP_DSN')
    for name in ('COMMERCE_CATALOG_REQUESTS_TOKEN', 'COMMERCE_CATALOG_METADATA_TOKEN', 'COMMERCE_TAX_METADATA_TOKEN',
                 'COMMERCE_NOTIFICATIONS_TOKEN'):
        if name in seen and len(seen[name]) < 43:
            raise ValueError('Endpoint token must be high entropy')
    if role == 'notifications':
        seen['WOO_AUTHORIZATION'] = seen.pop('COMMERCE_WOO_FULFILLMENT_AUTHORIZATION')
        if 'COMMERCE_NOTIFICATIONS_MP_DSN' in seen:
            seen['COMMERCE_LIVE_MP_DSN'] = seen.pop('COMMERCE_NOTIFICATIONS_MP_DSN')
        if 'DANK_MP_ZERO_BALANCE_KEY' in seen:
            seen['ROOTEDOPS_ZERO_BALANCE_KEY'] = seen.pop('DANK_MP_ZERO_BALANCE_KEY')
            if not re.fullmatch('[0-9a-f]{64}', seen['ROOTEDOPS_ZERO_BALANCE_KEY']):
                raise ValueError('The zero-balance completion key must be 64 hexadecimal characters')
        if 'DANK_MP_CASH_COMPLETION_KEY' in seen:
            key = seen['ROOTEDOPS_CASH_COMPLETION_KEY'] = seen.pop('DANK_MP_CASH_COMPLETION_KEY')
            if (not re.fullmatch('[0-9a-f]{64}', key)
                    or key in (seen.get('ROOTEDOPS_ZERO_BALANCE_KEY'), seen.get('DANK_MP_PAID_COMPLETION_KEY'))):
                raise ValueError('The cash completion key must be its own 64 hexadecimal characters')
        clover = ('CLOVER_LIVE_MERCHANT_ID', 'CLOVER_LIVE_PRIVATE_KEY', 'CLOVER_LIVE_PLATFORM_TOKEN')
        if 'DANK_MP_PAID_COMPLETION_KEY' in seen:
            seen['ROOTEDOPS_PAID_COMPLETION_KEY'] = seen.pop('DANK_MP_PAID_COMPLETION_KEY')
            if (not re.fullmatch('[0-9a-f]{64}', seen['ROOTEDOPS_PAID_COMPLETION_KEY'])
                    or seen['ROOTEDOPS_PAID_COMPLETION_KEY'] == seen.get('ROOTEDOPS_ZERO_BALANCE_KEY')):
                raise ValueError('The paid completion key must be its own 64 hexadecimal characters')
            if any(name not in seen for name in clover):
                raise MissingSetting('Paid completion needs ' + ', '.join(clover))
        else:
            for name in clover:
                seen.pop(name, None)
    if role == 'receiver' and len(seen['COMMERCE_LIVE_WEBHOOK_SECRET']) < 32:
        raise ValueError('Webhook secret must be at least 32 characters')
    seen['COMMERCE_PRODUCTION_ORDER_PILOT'] = '1'
    fd, temporary = tempfile.mkstemp(dir=destination.parent)
    try:
        with os.fdopen(fd, 'w') as file:
            file.write(''.join(f'{name}={seen[name]}\n' for name in sorted(seen)))
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=sorted(ROLES))
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    project(args.source, args.destination, args.role)
