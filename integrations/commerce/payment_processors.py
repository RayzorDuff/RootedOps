"""The contract between commerce and any card processor.

An adapter reads one processor and returns normalized evidence. Order, accounting, stock and tax code use only that
evidence, so they never name a processor's own statuses or objects. A capability that an adapter does not declare
fails explicitly. Nothing here charges, refunds or stores card data, and nothing here is enabled by being imported.
"""
import re

CAPABILITIES = frozenset({
    'evidence',          # authenticated read of one captured payment, with its refunds
    'event',             # authenticate a provider event; it only says which payment to read again
    'settlement_lines',  # payout detail as lines for rootedops_commerce.settlement_contract
    'request_payment', 'void', 'refund',  # these move money; no adapter here provides them
})
MODES = ('active', 'historical', 'disabled')
TENDERS = ('card_online', 'card_present')
NAME = re.compile(r'[a-z][a-z0-9_]{1,31}')


class UnsupportedCapability(ValueError):
    """The processor adapter does not provide this. The caller must not guess a substitute."""


class ProcessorUnavailable(RuntimeError):
    """The processor could not be asked. The payment is unknown, neither paid nor unpaid."""

    def __init__(self, retryable, message='Processor lookup failed; reconciliation remains unverified'):
        self.retryable = retryable
        super().__init__(message)


class ProcessorAdapter:
    """One processor, merchant account and environment. Subclasses declare what they really provide."""
    processor = merchant = environment = None
    capabilities = frozenset()

    def _unsupported(self, capability):
        raise UnsupportedCapability(f'{self.processor or "This processor"} does not provide {capability}')

    def evidence(self, order, *, reviewed_order):
        self._unsupported('evidence')

    def event(self, raw, headers, now):
        self._unsupported('event')

    def settlement_lines(self, transactions, references):
        self._unsupported('settlement_lines')

    def request_payment(self, attempt):
        self._unsupported('request_payment')

    def void(self, payment_id):
        self._unsupported('void')

    def refund(self, payment_id, amount, key):
        self._unsupported('refund')


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


class ProcessorDirectory:
    """Which merchant account takes new sales, and which one answers for a payment already taken.

    The two questions are separate. Changing the account for new sales never changes where an earlier payment is
    verified, refunded, disputed or settled. Accounts are kept as `historical` until nothing refers to them.
    """

    def __init__(self, config, adapters):
        if not isinstance(config, dict) or set(config) != {'accounts', 'routes'}:
            raise ValueError('Processor configuration needs accounts and routes')
        self._accounts, self._adapters, identities = {}, {}, set()
        for name, row in config['accounts'].items():
            if (not isinstance(row, dict) or set(row) != {'processor', 'environment', 'merchant_id', 'mode'}
                    or not isinstance(row['processor'], str) or not NAME.fullmatch(row['processor'])
                    or row['environment'] not in ('sandbox', 'production')
                    or not _text(row['merchant_id']) or row['mode'] not in MODES):
                raise ValueError(f'Processor account {name} is incomplete')
            identity = (row['processor'], row['environment'], row['merchant_id'])
            if identity in identities:
                raise ValueError(f'Processor account {name} repeats another account')
            identities.add(identity)
            self._accounts[name] = dict(row)
            if row['mode'] == 'disabled':
                continue
            adapter = adapters.get(name)
            if (adapter is None or (adapter.processor, adapter.environment, adapter.merchant) != identity
                    or not set(adapter.capabilities) <= CAPABILITIES or 'evidence' not in adapter.capabilities):
                raise ValueError(f'Processor account {name} has no matching adapter')
            self._adapters[name] = adapter
        self._routes = {}
        for row in config['routes']:
            if (not isinstance(row, dict) or set(row) != {'sales_channel', 'site_key', 'tender', 'account'}
                    or not _text(row['sales_channel']) or not _text(row['site_key']) or row['tender'] not in TENDERS):
                raise ValueError('Processor route is incomplete')
            key = (row['sales_channel'], row['site_key'], row['tender'])
            if key in self._routes:
                raise ValueError('Two processor accounts would collect the same sale')
            if self._accounts.get(row['account'], {}).get('mode') != 'active':
                raise ValueError('New sales need an active processor account')
            self._routes[key] = row['account']

    def for_new_sale(self, sales_channel, site_key, tender):
        name = self._routes.get((sales_channel, site_key, tender))
        if name is None:
            raise UnsupportedCapability('No processor account is approved for this sale')
        return self._adapters[name]

    def for_payment(self, processor, environment, merchant_id=None):
        """The account that took a recorded payment. Another account is never used in its place."""
        found = [name for name, row in self._accounts.items()
                 if row['processor'] == processor and row['environment'] == environment
                 and (merchant_id is None or row['merchant_id'] == merchant_id)]
        if len(found) > 1:
            raise ValueError('The payment must name its merchant account')
        if not found or found[0] not in self._adapters:
            raise UnsupportedCapability('The account that took this payment is not available')
        return self._adapters[found[0]]
