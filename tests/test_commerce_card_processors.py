import copy
import json
import os
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'integrations' / 'commerce'), str(ROOT / 'tests')]
import card_processors  # noqa: E402
import production_order  # noqa: E402
from orders import OrderReview, normalize_order  # noqa: E402
from payment_processors import ProcessorAdapter, ProcessorUnavailable  # noqa: E402
from test_commerce_cycle_gates import policies  # noqa: E402

KEY = 'COMMERCE_CAPTURE_EVIDENCE_KEY_SIMULATED'
ENV = {'COMMERCE_CAPTURE_EVIDENCE_KEY': 'c' * 40, KEY: 's' * 40, 'ERP_AUTHORIZATION': 'token a:b',
       'CLOVER_LIVE_MERCHANT_ID': 'M', 'CLOVER_LIVE_PRIVATE_KEY': 'k'}
ENTRY = dict(gateway='simulated_cards', merchant_id='acct_second')
ORDER = ('woocommerce', production_order.SITE, '71')


class Simulated(ProcessorAdapter):
    processor, environment, capabilities = 'simulated', 'production', frozenset({'evidence'})

    def __init__(self, site, merchant, environ):
        self.site, self.merchant = site, merchant


class Database:
    def __init__(self, accepted=None, snapshot=None):
        self.accepted, self.snapshot, self.statements = accepted, snapshot, []

    def connect(self):
        return nullcontext(self)

    def execute(self, sql, *args):
        self.statements.append(sql)
        value = self.accepted if 'to_regprocedure' not in sql else self.accepted and 'present'
        return MagicMock(fetchone=lambda: (value,))

    def admitted_snapshot(self, db, key):
        return self.snapshot


def load(entry=None, environ=ENV, name='simulated'):
    return card_processors.load({'processors': {name: entry or ENTRY}}, 'synthetic', environ)


@patch.dict(card_processors.QUALIFIED, {'simulated': Simulated}, clear=True)
class ConfigurationTests(unittest.TestCase):
    def test_nothing_changes_without_configuration(self):
        database = Database(['simulated'])
        self.assertEqual(card_processors.load({}, 'synthetic', {}), {})
        self.assertEqual(card_processors.matched_by_inventory(database, {}), frozenset())
        self.assertEqual(card_processors.for_order({}, frozenset(), database, ORDER), {})
        self.assertEqual(database.statements, [])

    def test_incomplete_or_shared_settings_are_refused(self):
        self.assertEqual(load()['simulated']['secret'], 's' * 40)
        for entry in (dict(ENTRY, gateway='clover_payments'), dict(ENTRY, gateway='cod'), dict(ENTRY, gateway=''),
                      dict(ENTRY, merchant_id=' '), dict(ENTRY, extra=1), {'gateway': 'x'}):
            with self.subTest(entry), self.assertRaisesRegex(ValueError, 'its own gateway'):
                load(entry)
        for name in ('clover', 'cash', 'Simulated'):
            with self.subTest(name), self.assertRaises(ValueError):
                load(name=name)
        for secret in ('', 'short', 'c' * 40):
            with self.subTest(secret), self.assertRaisesRegex(ValueError, 'evidence key'):
                load(environ=dict(ENV, **{KEY: secret}))

    def test_an_adapter_for_another_account_or_environment_is_refused(self):
        for field, value in (('merchant', 'other'), ('environment', 'sandbox'), ('processor', 'other')):
            adapter = Simulated('synthetic', 'acct_second', {})
            setattr(adapter, field, value)
            with self.subTest(field), patch.dict(card_processors.QUALIFIED, simulated=lambda *args: adapter), \
                    self.assertRaisesRegex(ValueError, 'adapter differs'):
                load()

    def test_inventory_must_accept_the_processor(self):
        for accepted, expected in ((None, set()), (['clover'], set()), (['clover', 'simulated'], {'simulated'})):
            with self.subTest(accepted):
                self.assertEqual(card_processors.matched_by_inventory(Database(accepted), load()), expected)

    def test_a_changed_tender_stays_held(self):
        ready = frozenset({'simulated'})
        for prior, ready_now, allowed in (
                (None, ready, True), ('manual_unpaid', ready, True), ('simulated', ready, True),
                ('simulated', frozenset(), True), (None, frozenset(), False),
                ('cash', ready, False), ('clover', ready, False), ('no_payment_required', ready, False)):
            with self.subTest(prior=prior, ready=bool(ready_now)):
                database = Database(snapshot=prior and {'payment_processor': prior})
                self.assertEqual(bool(card_processors.for_order(load(), ready_now, database, ORDER)), allowed)


class NoProcessorIsQualified(unittest.TestCase):
    def test_stripe_cannot_be_switched_on(self):
        self.assertEqual(card_processors.QUALIFIED, {})
        config = policies()
        config['routine_order_policy']['processors'] = {'stripe': dict(gateway='stripe', merchant_id='acct_x')}
        inbox, mp = MagicMock(), MagicMock()
        with patch.dict(os.environ, ENV), self.assertRaisesRegex(ValueError, 'not qualified'):
            production_order.cycle(inbox, mp, config)
        self.assertEqual((inbox.mock_calls, mp.mock_calls), ([], []))


class NormalizationTests(unittest.TestCase):
    def normalize(self, **extra):
        from test_commerce_guided_decisions import MAPPINGS, ITEM_CODE, SITE, make_woo_order
        from inbox import woo_source
        raw = json.dumps(make_woo_order(71, payment_method='simulated_cards', transaction_id='sim-1')).encode()
        order, identity = woo_source(raw, SITE, 'e' * 64)
        return normalize_order(order, identity, MAPPINGS, {'simulated_cards': 'simulated'},
                               pilot_items={ITEM_CODE}, reviewed_mapping=True, clover_capture_pilot=True, **extra)

    def test_only_an_admitted_processor_passes(self):
        with self.assertRaises(OrderReview) as held:
            self.normalize()
        self.assertEqual(held.exception.code, 'gateway_review')
        event = self.normalize(capture_processors=frozenset({'simulated'}))
        self.assertEqual((event['payment_processor'], event['processor_payment_id']), ('simulated', 'sim-1'))


@patch.dict(card_processors.QUALIFIED, {'simulated': Simulated}, clear=True)
class RoutineCycleTests(unittest.TestCase):
    def run_cycle(self, *, accepted, processor='simulated', failure=None):
        config = policies()
        config['routine_order_policy']['processors'] = {'simulated': ENTRY}
        inbox = MagicMock()
        inbox.routine_order_ids.return_value = ['71']
        inbox.latest_order_source.return_value = ({'id': 71, 'status': 'processing',
            'date_created_gmt': '2026-12-14T15:00:00'}, {'revision': 1, 'event_id': 'e'})
        inbox.approved_decision.return_value = None
        inbox.completed_woo_payment_source.return_value = (dict(
            payment_processor=processor, refunds=[], status='processing', event_id='e', revision=1,
            commercial={'order_date': '2026-12-14'},
            channel_tax_evidence={'paid_at_gmt': '2026-12-14T15:01:00'}), '71')
        inbox.note_routine_financial_result.side_effect = lambda *a, retryable=None: {True: 'retry', False: 'review'}.get(retryable)
        base = dict(gateways={'clover_payments': 'clover'})
        with patch.dict(os.environ, ENV), patch.object(production_order, 'ReviewedERP'), \
                patch.object(production_order, 'CloverSandboxEvidence') as clover, \
                patch.object(production_order, 'order_ledger', return_value={'mp_status': 'missing'}), \
                patch.object(production_order, 'pilot_config', side_effect=lambda *a, **k: copy.deepcopy(base)), \
                patch.object(production_order, 'deliver_one', return_value=True) as deliver, \
                patch.object(production_order, 'reconcile_capture', side_effect=failure,
                             return_value={'status': 'confirmed'}) as capture:
            clover.return_value.merchant = 'M'
            outcomes = production_order.cycle(inbox, Database(accepted), config)
        return outcomes, inbox, deliver.call_args.kwargs['pilot_configs'][production_order.SITE], capture, clover.return_value

    def test_the_orders_own_adapter_and_key_are_used(self):
        outcomes, inbox, config, capture, _ = self.run_cycle(accepted=['clover', 'simulated'])
        self.assertEqual(outcomes, [dict(order_id='71', worked=True, capture='confirmed')])
        self.assertEqual(config['gateways'], {'clover_payments': 'clover', 'simulated_cards': 'simulated'})
        self.assertEqual(config['capture_processors'], {'simulated'})
        self.assertEqual(inbox.routine_order_ids.call_args.kwargs['processors'], {'simulated'})
        self.assertIsInstance(capture.call_args.args[3], Simulated)
        self.assertEqual(capture.call_args.args[6], 's' * 40)

    def test_clover_orders_keep_clover(self):
        _, _, _, capture, clover = self.run_cycle(accepted=['clover', 'simulated'], processor='clover')
        self.assertIs(capture.call_args.args[3], clover)
        self.assertEqual(capture.call_args.args[6], 'c' * 40)

    def test_nothing_is_posted_while_inventory_cannot_match(self):
        outcomes, inbox, config, capture, _ = self.run_cycle(accepted=None)
        self.assertEqual(outcomes, [dict(processor='simulated', capture='inventory_cannot_match'),
                                    dict(order_id='71', worked=True)])
        self.assertNotIn('simulated_cards', config['gateways'])
        self.assertNotIn('capture_processors', config)
        self.assertNotIn('processors', inbox.routine_order_ids.call_args.kwargs)
        capture.assert_not_called()

    def test_an_unreachable_processor_is_retried(self):
        for retryable, expected in ((True, 'retry'), (False, 'review')):
            outcomes, *_ = self.run_cycle(accepted=['simulated'], failure=ProcessorUnavailable(retryable))
            self.assertEqual(outcomes[0]['capture'], expected)


if __name__ == '__main__':
    unittest.main()
