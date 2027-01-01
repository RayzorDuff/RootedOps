"""Qualification candidate: read-only Stripe evidence under the processor contract.

Not used by any worker. It refuses live mode until the qualification in
docs/engineering/acceptance/payment-processor-qualification.md is accepted. The field checks follow Stripe's published
Charge and balance transaction objects and the official WooCommerce Stripe extension 11.3.0, which stores the charge
ID as the Woo transaction and the displayed order number in the charge metadata. Neither was observed on an account.
"""
from decimal import Decimal
import hmac
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from orders import match_capture
from payment_processors import ProcessorAdapter, ProcessorUnavailable

BASE = 'https://api.stripe.com/v1/'
CHARGE = re.compile(r'ch_[A-Za-z0-9]{8,120}')
ACCOUNT = re.compile(r'acct_[A-Za-z0-9]{8,60}')
TOLERANCE = 300


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Ambiguous provider JSON')
    return result


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('Stripe redirect refused')


def get(path, key):
    """One fixed-host GET. There is no request here that can move money."""
    request = Request(BASE + path, headers={'Authorization': 'Bearer ' + key, 'Accept': 'application/json'}, method='GET')
    try:
        with build_opener(_NoRedirect).open(request, timeout=30) as response:
            body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            raise ValueError('Oversize response')
        return json.loads(body, object_pairs_hook=_unique)
    except HTTPError as error:
        raise ProcessorUnavailable(error.code in (408, 409, 429) or error.code >= 500) from None
    except (URLError, TimeoutError, OSError):
        raise ProcessorUnavailable(True) from None
    except ValueError:
        raise ProcessorUnavailable(False) from None


def minor(value):
    if type(value) is not int or value < 0:
        raise ValueError('Nonnegative integer minor units required')
    return format(Decimal(value) / 100, '.2f')


class StripeEvidence(ProcessorAdapter):
    processor = 'stripe'
    capabilities = frozenset({'evidence', 'event', 'settlement_lines'})

    def __init__(self, *, site_key, merchant_id, api_key, webhook_secret=None, production=False, transport=get):
        if production is not False:
            raise ValueError('Stripe is not qualified for live payments')
        if not site_key or not isinstance(merchant_id, str) or not ACCOUNT.fullmatch(merchant_id):
            raise ValueError('Reviewed site and Stripe account required')
        if not isinstance(api_key, str) or not re.fullmatch(r'[rs]k_test_[A-Za-z0-9]{16,}', api_key):
            raise ValueError('Stripe test key required')
        self.site, self.merchant, self.environment = site_key, merchant_id, 'sandbox'
        self._key, self._secret, self._get = api_key, webhook_secret, transport

    def evidence(self, order, *, reviewed_order):
        charge_id, number = order.get('processor_payment_id'), reviewed_order.get('number')
        if order['site_key'] != self.site or order['payment_processor'] != 'stripe':
            raise ValueError('Site/processor binding mismatch')
        if not isinstance(charge_id, str) or not CHARGE.fullmatch(charge_id):
            raise ValueError('Exact Stripe charge required')
        if (str(reviewed_order.get('id')) != str(order['external_order_id'])
                or not isinstance(number, str) or not number.strip()):
            raise ValueError('Reviewed Woo display-number crosswalk required')
        if order['currency'] != 'USD':
            raise ValueError('Reviewed currency required')
        # A charge does not name its own account, so ask which account the key belongs to.
        account = self._get('account', self._key)
        charge = self._get('charges/' + charge_id, self._key)
        if not isinstance(account, dict) or account.get('id') != self.merchant:
            raise ValueError('Stripe account mismatch')
        if (not isinstance(charge, dict) or charge.get('object') != 'charge' or charge.get('id') != charge_id
                or charge.get('livemode') is not False):
            raise ValueError('Exact Stripe test charge required')
        if (charge.get('status') != 'succeeded' or charge.get('paid') is not True or charge.get('captured') is not True):
            raise ValueError('Captured charge required; an authorization is not a payment')
        if charge.get('disputed') is not False:
            raise ValueError('Disputed charge requires review')
        if (charge.get('metadata') or {}).get('order_id') != number:
            raise ValueError('Charge/order reference mismatch')
        if charge.get('currency') != 'usd' or charge.get('on_behalf_of') or charge.get('transfer_data'):
            raise ValueError('Charge currency or settlement merchant mismatch')
        amount, captured, refunded = (minor(charge.get(name)) for name in ('amount', 'amount_captured', 'amount_refunded'))
        if amount != captured:
            raise ValueError('Partial capture requires review')
        result = dict(
            verification='verified_adapter', processor='stripe', state='captured', site_key=self.site,
            merchant_id=self.merchant, provider_environment=self.environment,
            external_order_id=order['external_order_id'], external_order_number=number, payment_id=charge_id,
            processor_reference_type='stripe_charge', currency='USD', captured_amount=captured, refunded_amount=refunded)
        match_capture(order, result, 'stripe')
        return result

    def event(self, raw, headers, now):
        """Authenticate a webhook. Events repeat and arrive in any order, so only the named payment is returned."""
        if not isinstance(self._secret, str) or len(self._secret) < 16:
            raise ValueError('Stripe webhook secret required')
        parts = [item.split('=', 1) for item in str(headers.get('Stripe-Signature', '')).split(',') if '=' in item]
        stamps = [value for name, value in parts if name.strip() == 't']
        if len(stamps) != 1 or not re.fullmatch('[0-9]{1,12}', stamps[0]) or abs(now - int(stamps[0])) > TOLERANCE:
            raise ValueError('Stripe event time is invalid')
        expected = hmac.digest(self._secret.encode(), stamps[0].encode() + b'.' + raw, 'sha256').hex()
        if not any(name.strip() == 'v1' and value.isascii() and hmac.compare_digest(value, expected) for name, value in parts):
            raise ValueError('Stripe event is not authenticated')
        event = json.loads(raw, object_pairs_hook=_unique)
        subject = event['data']['object']
        charge = {'charge': subject.get('id'), 'refund': subject.get('charge'), 'dispute': subject.get('charge'),
                  'payment_intent': subject.get('latest_charge')}.get(subject.get('object'))
        if event.get('livemode') is not False or not isinstance(event.get('id'), str):
            raise ValueError('Stripe test event required')
        return dict(event_id=event['id'], read_payment_id=charge if isinstance(charge, str) else None)

    def settlement_lines(self, transactions, references):
        """Balance transactions of one payout as funding lines. `references` maps a charge to its ERP voucher."""
        lines = []
        for row in transactions:
            kind = {'charge': 'capture', 'refund': 'refund_clearing'}.get(row.get('type'))
            if kind is None or row.get('currency') != 'usd' or type(row.get('amount')) is not int:
                raise ValueError('Payout line needs review')
            amount, fee = row['amount'] if kind == 'capture' else -row['amount'], row.get('fee')
            if type(fee) is not int or fee < 0 or row.get('net') != row['amount'] - fee or amount <= 0:
                raise ValueError('Payout line does not add up')
            channel, voucher = references[row['source']]
            lines.append(dict(kind=kind, reference=row['id'], channel=channel, erp_reference=voucher, amount=minor(amount)))
            if fee:
                lines.append(dict(kind='processing_fee', reference=row['id'] + ':fee', amount=minor(fee)))
        return lines
