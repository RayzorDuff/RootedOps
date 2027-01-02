"""One contract, run against every processor adapter: two simulated ones, Clover and the Stripe candidate."""
import copy
import hashlib
import hmac
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
for folder in ('integrations/commerce', 'erpnext/apps/rootedops_commerce'):
    sys.path.insert(0, str(ROOT / folder))

import payment_attempts as attempts
from clover_sandbox import CloverSandboxEvidence, CloverUnavailable
from orders import match_capture
from payment_processors import (
    CAPABILITIES, ProcessorAdapter, ProcessorDirectory, ProcessorUnavailable, UnsupportedCapability,
)
from rootedops_commerce.settlement_contract import settlement_plan
from stripe_evidence import StripeEvidence

SITE = 'synthetic'
TEST_KEY = 'rk_test_' + 'x' * 24


class Alpha(ProcessorAdapter):
    """Simulated processor: one record, integer cents, its own status words."""
    processor, environment, merchant = 'alpha', 'sandbox', 'ALPHA-1'
    capabilities = frozenset({'evidence'})

    def __init__(self, record):
        self.record = record

    def evidence(self, order, *, reviewed_order):
        row = self.record
        if row is None:
            raise ProcessorUnavailable(True)
        if (row['mid'], row['ref'], row['phase']) != (self.merchant, reviewed_order['number'], 'SETTLED'):
            raise ValueError('Not a settled payment of this order')
        return self.normal(order, row['txn'], f"{row['cents'] / 100:.2f}", f"{row['returned'] / 100:.2f}", row['iso'])

    def normal(self, order, payment, captured, refunded, currency):
        result = dict(verification='verified_adapter', processor=self.processor, state='captured', site_key=SITE,
                      merchant_id=self.merchant, provider_environment=self.environment,
                      external_order_id=order['external_order_id'], payment_id=payment,
                      processor_reference_type=self.processor + '_payment', currency=currency,
                      captured_amount=captured, refunded_amount=refunded)
        match_capture(order, result, self.processor)
        return result


class Beta(Alpha):
    """Simulated processor of another shape: decimal strings and a list of movements."""
    processor, merchant = 'beta', 'store/22'

    def evidence(self, order, *, reviewed_order):
        if self.record is None:
            raise ProcessorUnavailable(True)
        if self.record['store'] != self.merchant or self.record['note'] != reviewed_order['number']:
            raise ValueError('Payment of another store or order')
        moves = {kind: value for kind, value in self.record['moves']}
        if 'sale' not in moves:
            raise ValueError('No sale movement')
        return self.normal(order, self.record['uuid'], moves['sale'], moves.get('return', '0.00'), 'USD')


def order(processor, payment, **change):
    return dict(dict(site_key=SITE, external_order_id='10', payment_processor=processor, processor_payment_id=payment,
                     currency='USD', total='15.00', refunds=[]), **change)


class Contract:
    """Every adapter passes the same tests. `spoil` lists records that are not a payment."""

    def read(self, **change):
        return self.adapter().evidence(order(self.processor, self.payment, **change),
                                       reviewed_order={'id': '10', 'number': 'WEB010'})

    def test_capture_has_one_normal_form(self):
        result = self.read()
        self.assertEqual({key: result[key] for key in (
            'verification', 'processor', 'state', 'provider_environment', 'payment_id', 'currency',
            'captured_amount', 'refunded_amount', 'external_order_id')}, dict(
            verification='verified_adapter', processor=self.processor, state='captured', provider_environment='sandbox',
            payment_id=self.payment, currency='USD', captured_amount='15.00', refunded_amount='0.00',
            external_order_id='10'))
        self.assertTrue(result['merchant_id'] and result['processor_reference_type'])
        self.assertEqual(result, self.read())

    def test_anything_but_an_exact_capture_is_refused(self):
        for spoil in self.spoil:
            with self.subTest(spoil=spoil):
                before = copy.deepcopy(self.record)
                self.record.update(spoil)
                with self.assertRaises(ValueError):
                    self.read()
                self.record.clear()
                self.record.update(before)
        for change in (dict(total='15.01'), dict(currency='CAD'), dict(payment_processor='other'),
                       dict(refunds=[{'amount': '1.00'}])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read(**change)

    def test_partial_refund_matches_the_order(self):
        self.record.update(self.refund_five)
        self.assertEqual(self.read(refunds=[{'amount': '5.00'}])['refunded_amount'], '5.00')
        with self.assertRaises(ValueError):
            self.read()

    def test_no_answer_is_not_an_answer(self):
        with self.assertRaises(ProcessorUnavailable) as caught:
            self.unavailable().evidence(order(self.processor, self.payment), reviewed_order={'id': '10', 'number': 'WEB010'})
        self.assertTrue(caught.exception.retryable)

    def test_undeclared_capabilities_fail_explicitly(self):
        adapter = self.adapter()
        self.assertLessEqual(adapter.capabilities, CAPABILITIES)
        calls = dict(event=(b'', {}, 0), settlement_lines=([], {}), request_payment=({},), void=('x',),
                     refund=('x', '1.00', 'key'))
        for name in set(calls) - adapter.capabilities:
            with self.subTest(name=name), self.assertRaises(UnsupportedCapability):
                getattr(adapter, name)(*calls[name])


class AlphaContract(Contract, unittest.TestCase):
    processor, payment = 'alpha', 'A-1'
    spoil = [dict(phase='HELD'), dict(phase='REFUSED'), dict(mid='ALPHA-2'), dict(ref='WEB011'), dict(cents=1499)]
    refund_five = dict(returned=500)

    def setUp(self):
        self.record = dict(txn='A-1', mid='ALPHA-1', ref='WEB010', phase='SETTLED', cents=1500, returned=0, iso='USD')

    def adapter(self):
        return Alpha(self.record)

    def unavailable(self):
        return Alpha(None)


class BetaContract(Contract, unittest.TestCase):
    processor, payment = 'beta', 'b-uuid-1'
    spoil = [dict(moves=[('hold', '15.00')]), dict(store='store/23'), dict(note='10'), dict(moves=[('sale', '14.99')])]
    refund_five = dict(moves=[('sale', '15.00'), ('return', '5.00')])

    def setUp(self):
        self.record = dict(uuid='b-uuid-1', store='store/22', note='WEB010', moves=[('sale', '15.00')])

    def adapter(self):
        return Beta(self.record)

    def unavailable(self):
        return Beta(None)


class CloverContract(Contract, unittest.TestCase):
    processor, payment = 'clover', 'CHARGE0001'
    spoil = [dict(captured=False), dict(status='failed'), dict(livemode=True), dict(external_reference_id='10'),
             dict(amount_captured=1499)]
    refund_five = dict(amount_refunded=500)

    def setUp(self):
        self.record = dict(object='charge', id='CHARGE0001', livemode=False, external_reference_id='WEB010',
                           status='succeeded', paid=True, captured=True, currency='usd', amount=1500,
                           amount_captured=1500, amount_refunded=0)

    def adapter(self, transport=None):
        return CloverSandboxEvidence(site_key=SITE, merchant_id='SYNTHETIC', private_key='k' * 32, enabled=True,
                                     transport=transport or (lambda *_: copy.deepcopy(self.record)))

    def unavailable(self):
        def fail(*_):
            raise CloverUnavailable(True)
        return self.adapter(fail)


class StripeContract(Contract, unittest.TestCase):
    processor, payment = 'stripe', 'ch_synthetic0001'
    spoil = [dict(captured=False), dict(status='failed', paid=False), dict(livemode=True), dict(disputed=True),
             dict(metadata={'order_id': '10'}), dict(metadata=None), dict(amount_captured=1499), dict(currency='cad'),
             dict(on_behalf_of='acct_someoneelse'), dict(object='payment_intent'), dict(amount_refunded=None)]
    refund_five = dict(amount_refunded=500)

    def setUp(self):
        self.record = dict(object='charge', id='ch_synthetic0001', livemode=False, status='succeeded', paid=True,
                           captured=True, disputed=False, currency='usd', amount=1500, amount_captured=1500,
                           amount_refunded=0, metadata={'order_id': 'WEB010'},
                           payment_method_details={'type': 'card_present', 'card_present': {'last4': 'omit'}})
        self.account = 'acct_synthetic1'

    def adapter(self, transport=None):
        def read(path, key):
            return {'id': self.account} if path == 'account' else copy.deepcopy(self.record)
        return StripeEvidence(site_key=SITE, merchant_id='acct_synthetic1', api_key=TEST_KEY,
                              webhook_secret='whsec_synthetic_secret', transport=transport or read)

    def unavailable(self):
        def fail(*_):
            raise ProcessorUnavailable(True)
        return self.adapter(fail)

    def test_key_of_another_account_is_refused_and_card_data_is_dropped(self):
        self.assertNotIn('omit', json.dumps(self.read()))
        self.account = 'acct_synthetic2'
        with self.assertRaises(ValueError):
            self.read()

    def test_live_use_is_not_possible(self):
        for change in (dict(production=True), dict(api_key='rk_live_' + 'x' * 24)):
            with self.assertRaises(ValueError):
                StripeEvidence(**dict(dict(site_key=SITE, merchant_id='acct_synthetic1', api_key=TEST_KEY), **change))

    def signed(self, body, at=1000):
        raw = json.dumps(body).encode()
        mac = hmac.new(b'whsec_synthetic_secret', f'{at}.'.encode() + raw, hashlib.sha256).hexdigest()
        return raw, {'Stripe-Signature': f't={at},v1=bad,v1={mac}'}

    def test_event_only_names_the_payment_to_read(self):
        body = dict(id='evt_1', livemode=False, type='charge.refunded',
                    data={'object': {'object': 'charge', 'id': self.payment, 'amount_refunded': 1}})
        raw, headers = self.signed(body)
        self.assertEqual(self.adapter().event(raw, headers, 1001), dict(event_id='evt_1', read_payment_id=self.payment))
        for bad in ((raw + b' ', headers, 1001), (raw, headers, 1301), (raw, {}, 1001)):
            with self.assertRaises(ValueError):
                self.adapter().event(*bad)
        raw, headers = self.signed(dict(body, livemode=True))
        with self.assertRaises(ValueError):
            self.adapter().event(raw, headers, 1001)

    def test_payout_fits_the_existing_settlement_contract(self):
        rows = [dict(id='txn_1', type='charge', currency='usd', amount=1500, fee=70, net=1430, source='ch_1'),
                dict(id='txn_2', type='refund', currency='usd', amount=-500, fee=0, net=-500, source='re_1')]
        lines = self.adapter().settlement_lines(rows, {'ch_1': ('market', 'Payment Entry:PE-1'),
                                                       're_1': ('market', 'Journal Entry:JE-1')})
        batch = dict(merchant='acct_synthetic1', environment='sandbox', currency='USD', source='verified_funding_api',
                     source_sha256='a' * 64, reference='po_1', kind='deposit', gross='15.00', net='9.30', records=lines,
                     bank=dict(reference='BANK-1', date='2026-12-30', kind='deposit', amount='9.30'))
        plan = settlement_plan(batch, dict(merchant='acct_synthetic1', environment='sandbox', currency='USD',
                                           company='Synthetic', bank='Bank', fees='Fees',
                                           clearing_by_channel={'market': 'Second Clearing'}))
        self.assertEqual({row['account']: (row['debit_in_account_currency'], row['credit_in_account_currency'])
                          for row in plan['accounts']},
                         {'Bank': ('9.30', '0'), 'Fees': ('0.70', '0'), 'Second Clearing': ('0', '10.00')})
        with self.assertRaises(ValueError):
            self.adapter().settlement_lines([dict(rows[0], type='adjustment')], {'ch_1': ('market', 'x')})


def account(processor, merchant, mode):
    return dict(processor=processor, environment='sandbox', merchant_id=merchant, mode=mode)


def route(name, tender='card_online', channel='woocommerce'):
    return dict(sales_channel=channel, site_key=SITE, tender=tender, account=name)


class SwitchingProcessors(unittest.TestCase):
    def setUp(self):
        self.old, self.new = Alpha(None), Beta(None)
        self.adapters = {'old': self.old, 'new': self.new}

    def directory(self, old, new, routes):
        return ProcessorDirectory(dict(accounts={'old': account('alpha', 'ALPHA-1', old),
                                                 'new': account('beta', 'store/22', new)}, routes=routes), self.adapters)

    def test_switch_and_rollback_leave_recorded_payments_with_their_account(self):
        before = self.directory('active', 'disabled', [route('old')])
        during = self.directory('active', 'active', [route('old'), route('new', 'card_present')])
        after = self.directory('historical', 'active', [route('new'), route('new', 'card_present')])
        rolled_back = self.directory('active', 'historical', [route('old')])
        self.assertEqual([item.for_new_sale('woocommerce', SITE, 'card_online')
                          for item in (before, during, after, rolled_back)], [self.old, self.old, self.new, self.old])
        self.assertIs(during.for_new_sale('woocommerce', SITE, 'card_present'), self.new)
        for item in (before, during, after, rolled_back):
            self.assertIs(item.for_payment('alpha', 'sandbox', 'ALPHA-1'), self.old)
        for item in (during, after, rolled_back):
            self.assertIs(item.for_payment('beta', 'sandbox', 'store/22'), self.new)

    def test_no_account_is_ever_substituted(self):
        item = self.directory('disabled', 'active', [route('new')])
        for call in (lambda: item.for_payment('alpha', 'sandbox', 'ALPHA-1'),
                     lambda: item.for_payment('beta', 'sandbox', 'store/23'),
                     lambda: item.for_payment('beta', 'production', 'store/22'),
                     lambda: item.for_new_sale('woocommerce', SITE, 'card_present'),
                     lambda: item.for_new_sale('other-channel', SITE, 'card_online')):
            with self.assertRaises(UnsupportedCapability):
                call()

    def test_unsafe_configuration_is_refused(self):
        for old, new, routes in (('active', 'active', [route('old'), route('new')]),
                                 ('historical', 'active', [route('old')]), ('active', 'active', [route('missing')]),
                                 ('paused', 'active', [route('new')])):
            with self.subTest(routes=routes), self.assertRaises(ValueError):
                self.directory(old, new, routes)
        self.adapters['new'] = self.old
        with self.assertRaises(ValueError):
            self.directory('active', 'active', [route('new')])

    def test_two_merchant_accounts_of_one_processor_need_a_name(self):
        second = Alpha(None)
        second.merchant = 'ALPHA-2'
        item = ProcessorDirectory(dict(accounts={'a': account('alpha', 'ALPHA-1', 'historical'),
                                                 'b': account('alpha', 'ALPHA-2', 'active')}, routes=[route('b')]),
                                  {'a': self.old, 'b': second})
        self.assertIs(item.for_payment('alpha', 'sandbox', 'ALPHA-1'), self.old)
        with self.assertRaises(ValueError):
            item.for_payment('alpha', 'sandbox')

    def test_neutral_code_names_no_processor(self):
        for path in ('integrations/commerce/payment_processors.py', 'integrations/commerce/payment_attempts.py',
                     'erpnext/apps/rootedops_commerce/rootedops_commerce/settlement_contract.py'):
            code = '\n'.join((ROOT / path).read_text().splitlines()[1:]).lower()
            for name in ('clover', 'stripe', 'moov'):
                self.assertNotIn(name, code, path)


class CollectingAtTheDoor(unittest.TestCase):
    """A synthetic cash-on-delivery order whose customer asks to pay by card."""

    def setUp(self):
        self.due = dict(status='processing', total='15.00', currency='USD', order_revision='7', tax_sha256='t' * 64)
        self.order = order('cash', None)

    def attempt(self, name, tender='card', **change):
        card = tender == 'card'
        return dict(dict(attempt_id=name, tender=tender, processor='alpha' if card else None,
                         environment='sandbox' if card else None, merchant_id='ALPHA-1' if card else None,
                         amount='15.00', currency='USD', order_revision='7', tax_sha256='t' * 64, operator='driver'), **change)

    def evidence(self, payment='A-1', amount=1500):
        record = dict(txn=payment, mid='ALPHA-1', ref='WEB010', phase='SETTLED', cents=amount, returned=0, iso='USD')
        return Alpha(record).evidence(order('alpha', payment, total=f'{amount / 100:.2f}'),
                                      reviewed_order={'id': '10', 'number': 'WEB010'})

    def start(self, rows, *args, **change):
        return attempts.start(rows, self.attempt(*args, **change), self.due)

    def test_cash_order_paid_once_by_card(self):
        rows = self.start([], 'one')
        self.assertEqual((attempts.state(rows), attempts.may_hand_over(rows)), ('pending', False))
        self.assertEqual(self.start(rows, 'one'), rows)
        rows = attempts.captured(rows, 'one', self.order, self.evidence())
        self.assertTrue(attempts.may_hand_over(rows))
        self.assertEqual(attempts.captured(rows, 'one', self.order, self.evidence()), rows)
        self.assertEqual(attempts.closed(rows, 'one', 'declined', processor_read=True), rows)
        self.assertEqual(attempts.lost(rows, 'one'), rows)
        for tender in ('card', 'cash'):
            with self.assertRaises(attempts.AttemptRefused):
                self.start(rows, 'two', tender)
        self.assertEqual(self.order['payment_processor'], 'cash')

    def test_lost_answer_blocks_cash_until_the_processor_answers(self):
        rows = attempts.lost(self.start([], 'one'), 'one')
        with self.assertRaises(attempts.AttemptRefused):
            self.start(rows, 'two', 'cash')
        with self.assertRaises(ValueError):
            attempts.closed(rows, 'one', 'declined', processor_read=False)
        rows = attempts.closed(rows, 'one', 'declined', processor_read=True)
        rows = attempts.received(self.start(rows, 'two', 'cash'), 'two', 'receipt-1')
        self.assertTrue(attempts.may_hand_over(rows))
        self.assertEqual(attempts.received(rows, 'two', 'receipt-1'), rows)
        # The first card payment appears after all.
        rows = attempts.captured(rows, 'one', self.order, self.evidence())
        self.assertEqual((attempts.state(rows), attempts.may_hand_over(rows)), ('review', False))

    def test_second_payment_of_one_attempt_goes_to_review(self):
        rows = attempts.captured(self.start([], 'one'), 'one', self.order, self.evidence())
        rows = attempts.captured(rows, 'one', self.order, self.evidence('A-2'))
        self.assertEqual((rows[0]['payment_id'], rows[0]['second_payment_id']), ('A-1', 'A-2'))
        self.assertEqual(attempts.state(rows), 'review')

    def test_changed_order_tax_amount_or_reused_id_is_refused(self):
        for change in (dict(order_revision='6'), dict(tax_sha256='u' * 64), dict(amount='14.00'), dict(currency='CAD')):
            with self.subTest(change=change), self.assertRaises(attempts.AttemptRefused):
                self.start([], 'one', **change)
        rows = self.start([], 'one')
        with self.assertRaises(attempts.AttemptRefused):
            self.start(rows, 'one', operator='someone-else')
        for status, tax in (('cancelled', 't' * 64), ('processing', None)):
            self.due.update(status=status, tax_sha256=tax)
            with self.assertRaises(attempts.AttemptRefused):
                self.start([], 'one')
        with self.assertRaises(ValueError):
            self.start([], 'one', operator=' ')

    def test_evidence_of_another_account_or_amount_is_refused(self):
        rows = self.start([], 'one')
        for evidence in (dict(self.evidence(), merchant_id='ALPHA-2'), dict(self.evidence(), processor='beta'),
                         dict(self.evidence(), verification='device_screen'), dict(self.evidence(), state='authorized'),
                         self.evidence(amount=1400)):
            with self.assertRaises(ValueError):
                attempts.captured(rows, 'one', self.order, evidence)


if __name__ == '__main__':
    unittest.main()
