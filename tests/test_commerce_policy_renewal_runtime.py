"""A renewed 2027 candidate must work in the real checkout and ERP validators, not only in the audit."""
from datetime import datetime, timezone
import copy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from test_commerce_checkout_tax import (  # noqa: E402  (also puts the runtime packages on sys.path)
    KEY_ENV, META, SECRET, fixtures)
from checkout_tax import digest, issue, policy_for_paid_order, timestamp  # noqa: E402
from draft_mapping import compile_draft  # noqa: E402
from orders import OrderReview, normalize_order, woo_source  # noqa: E402
import commerce_policy_renewal as renewal  # noqa: E402
from rootedops_commerce.tax_contract import validate_channel_evidence  # noqa: E402


class RenewedPolicyRuntimeTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {KEY_ENV: SECRET})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.order, self.config, _, self.draft = fixtures()
        for rule in self.config['channel_tax_policy']['destinations'].values():
            rule['valid_from'], rule['valid_through'] = '2026-12-01', '2026-12-31'
        candidate, _ = renewal.build_staged_renewal(
            self.config, new_tax_policy_id='synthetic-checkout-2027', tax_valid_from='2027-01-01',
            tax_valid_through='2027-12-31', tax_review_reference='review-tax-2027',
            destination_review_reference='review-destination-2027', rdf_review_reference='review-rdf-2027')
        self.renewed = candidate

    def on(self, day, config):
        order = copy.deepcopy(self.order)
        order.update(date_created_gmt=day + 'T11:59:58', date_modified_gmt=day + 'T11:59:59')
        return order, issue(json.dumps(order).encode(), config, SECRET, timestamp(day + 'T12:00:00'))

    def admit(self, order, proof, day, policy):
        paid = dict(order, status='processing', payment_method='clover_payments', transaction_id='synthetic-clover',
                    date_paid_gmt=day + 'T12:00:01',
                    meta_data=order['meta_data'] + [dict(key=META, value=json.dumps(proof))])
        _, identity = woo_source(json.dumps(paid).encode(), policy['site_key'], 'synthetic-webhook')
        event = normalize_order(paid, identity, self.config['mappings'], {'clover_payments': 'clover'},
                                reviewed_mapping=True, pilot_items={'FOOD'}, clover_capture_pilot=True,
                                channel_tax_policy=policy, production=True)
        draft, quote = compile_draft(event, self.draft)
        return validate_channel_evidence(quote, event, draft, policy, policy['item_classes'], checkout_key=SECRET)

    def test_new_year_checkout_uses_only_the_renewed_policy(self):
        with self.assertRaises(OrderReview):
            self.on('2027-01-02', self.config)
        order, proof = self.on('2027-01-02', self.renewed)
        self.assertEqual(self.admit(order, proof, '2027-01-02', self.renewed['channel_tax_policy']),
                         [dict(account_head='Synthetic Payable', tax_amount='0.50')])
        with self.assertRaises(OrderReview):
            self.on('2026-12-31', self.renewed)

    def test_an_order_paid_before_the_change_is_still_admitted_from_history(self):
        order, proof = self.on('2026-12-31', self.config)
        current = self.renewed['channel_tax_policy']
        paid = dict(order, meta_data=[dict(key=META, value=json.dumps(proof))])
        previous = policy_for_paid_order(paid, current, self.renewed['channel_tax_policy_history'])
        self.assertEqual(digest(previous), digest(self.config['channel_tax_policy']))
        self.assertTrue(self.admit(order, proof, '2026-12-31', previous))


if __name__ == '__main__':
    unittest.main()
