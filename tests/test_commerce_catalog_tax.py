from collections import Counter
from copy import deepcopy
from decimal import Decimal
import unittest

from test_commerce_checkout_tax import DAY
from catalog_tax import apply_woo_change, compile_policy, inspect_cohort, readiness_projection
from checkout_co_gis import item_determinations


def fixtures():
    mapping = dict(ecommerce_id=81, revision=1, lifecycle_state='active', source_key='synthetic',
                   provider='woocommerce', site_key='ledger.invalid', erp_item_code='ERP-F',
                   product_id=17, variation_id=None, sku='SKU-F')
    review = dict(name='a' * 64, item='ERP-F', commercial_class='grocery_food',
                  gis_classification=623, effective_from=DAY)
    erp = dict()
    erp['81'] = dict(mapping, item='ERP-F', review=review, geographic={'status': 'review_required'})
    woo = {'17': dict(id=17, sku='SKU-F', type='simple', tax_status='taxable', tax_class='')}
    policy = dict(site_key='ledger.invalid', item_classes={'SHIPPING': 'shipping'}, freight_policies={'keep': 'value'},
                  co_gis=dict(authorities={'some': 'reviewed authorities'}, item_classifications={}))
    return mapping, erp, woo, policy


class CatalogTaxTest(unittest.TestCase):
    def test_compiles_exact_erp_review_and_rejects_partial_activation(self):
        mapping, erp, woo, base = fixtures()
        findings, unmatched = inspect_cohort([mapping], erp, woo, {'17': 623}, DAY)
        self.assertEqual(unmatched, [])
        original = deepcopy(base)
        plan = compile_policy(base, [mapping], findings)
        self.assertTrue(plan['ready'])
        self.assertEqual(base, original)
        self.assertEqual(plan['policy']['co_gis']['item_reviews'], {'ERP-F': 'a' * 64})
        self.assertEqual(plan['policy']['co_gis']['authorities'], base['co_gis']['authorities'])
        self.assertEqual(plan['policy']['freight_policies'], base['freight_policies'])
        digest = plan['policy_sha256']
        self.assertEqual(readiness_projection(findings['81'], {'checkout': digest}, plan, mapping)['issue'],
                         'policy_pending')
        all_active = dict.fromkeys(('checkout', 'worker', 'erp', 'woo'), digest)
        self.assertIsNone(readiness_projection(findings['81'], all_active, plan, mapping)['issue'])
        erp['81']['product_id'] = 2
        mismatch, _ = inspect_cohort([mapping], erp, woo, {}, DAY)
        self.assertFalse(compile_policy(base, [mapping], mismatch)['ready'])

    def test_missing_review_and_tax_projection(self):
        mapping, erp, woo, _ = fixtures()
        woo['17']['tax_status'] = 'none'
        report, _ = inspect_cohort([mapping], erp, woo, {}, DAY)
        change = report['81']['woo_change']
        writes = []
        def write(parent, identity, payload):
            writes.append(payload)
            woo[identity].update(payload)

        self.assertEqual(apply_woo_change(change, lambda p, i: woo[i], write), 'verified')
        self.assertEqual(apply_woo_change(change, lambda p, i: woo[i], write), 'already_verified')
        self.assertEqual(writes, [dict(tax_status='taxable', tax_class='')])
        erp['81']['review'] = None
        ignored, _ = inspect_cohort([mapping], erp, woo, {}, DAY)
        self.assertEqual(ignored['81']['issue'], 'erp_review_required')
        self.assertIsNone(ignored['81']['woo_change'])

    def test_gis_determination_needs_erp_item_and_no_woo_identity(self):
        mapping, erp, woo, base = fixtures()
        findings, _ = inspect_cohort([mapping], erp, woo, {}, DAY)
        policy = compile_policy(base, [mapping], findings)['policy']
        calls = Counter()
        def lookup(address, day, code):
            calls[code] += 1
            return dict(matched_address_ref='approved-address', effective_date=day,
                        classification_id=code, location_code='00-123', record_id='sanitized-provider-id',
                        total_rate=Decimal('0'), taxes=[])
        result = item_determinations(policy, {}, 'approved-address', DAY, ['ERP-F', 'ERP-F'], lookup)
        self.assertEqual(set(result['determinations']), {'623'})
        self.assertEqual(calls, {623: 1})
