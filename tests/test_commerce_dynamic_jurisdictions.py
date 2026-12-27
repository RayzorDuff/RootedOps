"""End-to-end synthetic regression and acceptance tests for dynamic Colorado tax jurisdiction resolution (#342)."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'erpnext/apps/rootedops_commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))

from test_commerce_checkout_tax import DAY, NOW, SECRET, TOKEN, fixtures
from checkout_catalog import ErpProducts
from checkout_co_gis import cart_rates, determine
from checkout_tax import KEY_ENV, META, application, digest, issue, policy_for_paid_order, timestamp
from co_ttr import ColoradoGIS, ColoradoGISError, PRODUCT_LABELS
import commerce_co_catalog_readiness as readiness
import commerce_policy_renewal as renewal
from destination_jurisdiction import address_identity, policy_digest
from draft_mapping import compile_draft
from orders import OrderReview, normalize_order, woo_source
from rootedops_commerce.co_gis_policy import (
    ENRICHED_COMPONENT_FIELDS,
    authority_id,
    dynamic_evidence_id,
    effective_rule,
    native_label,
    rate_key,
)
from rootedops_commerce.tax_contract import channel_policy_for_quote, validate_channel_evidence


def make_gis_response(address, day, kind, location_code, rows):
    """Build a provider-contract Colorado GIS determination from synthetic (level, name, tax_type, answer, rate) tuples."""
    _, ref = address_identity(address)
    taxes = []
    total = Decimal(0)
    for level, name, tax_type, answer, rate_str in rows:
        dec = Decimal(rate_str)
        if answer == 'taxable':
            total += dec
        taxes.append(dict(
            level=level,
            id=authority_id(name),
            name=name,
            tax_type=tax_type,
            answer=answer,
            rate=dec,
        ))
    record_hash = hashlib.sha256(
        json.dumps([ref, day, kind, location_code, [[r['level'], r['name'], r['tax_type'], r['answer'], str(r['rate'])] for r in taxes]],
                   sort_keys=True).encode()
    ).hexdigest()
    return dict(
        matched_address_ref=ref,
        effective_date=day,
        location_code=location_code,
        classification_id=kind,
        record_id='sha256:' + record_hash,
        total_rate=total,
        taxes=taxes,
    )


class SyntheticWooTaxTable:
    """Thread-safe synthetic equivalent of wp_woocommerce_tax_rates (rootedops-co-evidence)."""

    def __init__(self, start_id=50):
        self._lock = threading.Lock()
        self._next_id = start_id
        self.rows_by_label = {}
        self.rows_by_id = {}

    def register_pinned(self, rate_id, label, rate_percent):
        with self._lock:
            row = dict(rate_id=str(rate_id), label=label, rate_percent=str(rate_percent),
                       compound=False, tax_class='rootedops-co-evidence')
            self.rows_by_label[label] = row
            self.rows_by_id[str(rate_id)] = row
            return str(rate_id)

    def resolve_quoted(self, quoted_rates):
        """Mimic rootedops_dynamic_native_rates + rootedops_ensure_dynamic_co_tax_rate."""
        resolved = {}
        for key, spec in quoted_rates.items():
            if spec.get('dynamic') is True:
                label = spec['native_label']
                pct = str(spec['rate_percent'])
                with self._lock:
                    existing = self.rows_by_label.get(label)
                    if existing is None:
                        rid = str(self._next_id)
                        self._next_id += 1
                        existing = dict(rate_id=rid, label=label, rate_percent=pct,
                                        compound=False, tax_class='rootedops-co-evidence')
                        self.rows_by_label[label] = existing
                        self.rows_by_id[rid] = existing
                    elif Decimal(existing['rate_percent']) != Decimal(pct):
                        raise RuntimeError('Conflicting existing Woo tax rate row')
                    rid = existing['rate_id']
            else:
                rid = str(key)
                existing = self.rows_by_id[rid]
                if existing['label'] != spec['native_label'] or Decimal(existing['rate_percent']) != Decimal(spec['rate_percent']):
                    raise RuntimeError('Pinned Woo tax rate mismatch')
            resolved[rid] = dict(rate_percent=existing['rate_percent'], native_label=existing['label'])
        return resolved


def dynamic_policy_config(*, include_home_rule_suts=True, authorities=None,
                          overrides=None, blocked=None, by_level=None, by_jurisdiction=None,
                          excluded_freight=None, valid_through='2027-12-31'):
    order, config, rule, draft = fixtures()
    policy = config['channel_tax_policy']
    policy.update(valid_from='2026-01-01', valid_through=valid_through, destinations={})
    policy['item_classes'].update(KIT='cultivation_supply', SUPP='other_reviewed')
    config['mappings'].update({
        '5': dict(erp_item_code='KIT', sku='KIT', ecommerce_id=13),
        '6': dict(erp_item_code='SUPP', sku='SUPP', ecommerce_id=14),
    })
    co_rule = {
        **rule,
        'valid_from': '2026-01-01',
        'valid_through': valid_through,
        'rates': {},
        'classes': {},
        'shipping_methods': ['szbd-shipping-method:5', 'flat_rate:17', 'free_shipping:3', 'pickup_location:0'],
    }
    co_rule.pop('evidence_id', None)
    by_route = {
        'state_administered': dict(
            Sales='Colorado DOR Sales Tax Payable - SYN',
            Grocery='Colorado DOR Sales Tax Payable - SYN',
            remittance_channel='colorado_dor_suts',
        ),
    }
    if include_home_rule_suts:
        by_route['home_rule_suts'] = dict(
            Sales='Colorado Home-Rule SUTS Payable - SYN',
            Grocery='Colorado Home-Rule SUTS Payable - SYN',
            remittance_channel='colorado_suts_home_rule',
        )
    policy['co_gis'] = dict(
        item_classifications={'FOOD': 623, 'KIT': 1, 'SUPP': 235},
        authorities={} if authorities is None else authorities,
        rule=co_rule,
        optional_freight=dict(
            methods=['flat_rate:17', 'szbd-shipping-method:5'],
            pickup_offer_reference='synthetic-pickup-offer-review',
        ),
        dynamic_jurisdictions=dict(
            enabled=True,
            version=1,
            review_reference='synthetic-standing-co-tax-policy-v1',
            collection_scope=dict(
                state='CO',
                allowed_levels=['state', 'county', 'municipal', 'special_district'],
                allowed_tax_types=['Sales', 'Grocery'],
                require_state_row=True,
            ),
            administration_registry=dict(
                source_reference='Synthetic DR 1002 & SUTS Registry (2026-07-01)',
                valid_from='2026-07-01',
                valid_through=valid_through,
                default_by_level=dict(
                    state='state_administered',
                    county='state_administered',
                    municipal='state_administered',
                    special_district='state_administered',
                ),
                overrides=overrides or {},
                blocked_jurisdictions=blocked or {},
            ),
            liability_routing=dict(
                by_route=by_route,
                by_level=by_level or {},
                by_jurisdiction=by_jurisdiction or {},
            ),
            optional_freight=dict(
                allowed_routes=['state_administered'],
                review_reference='synthetic-state-administered-special-rule-18',
                excluded_jurisdictions=excluded_freight or [],
            ),
        ),
    )
    return order, config, draft


def build_woo_order(base_order, woo_table, quoted, *, address, method, line_specs,
                    shipping_total='0.00', coupons=(), day=DAY, order_id=5001,
                    pickup_origin=None, created_via='checkout', tender=None, status='pending'):
    """Apply WooCommerce line-level tax rounding using resolved native rate IDs."""
    order = deepcopy(base_order)
    method_id, instance_id = method.split(':', 1)
    order.update(
        id=order_id,
        status=status,
        created_via=created_via,
        date_created_gmt=day + 'T11:59:58',
        date_modified_gmt=day + 'T11:59:59',
        shipping=address,
        coupon_lines=list(coupons),
        discount_total=str(sum((Decimal(c['discount']) for c in coupons), Decimal('0.00')).quantize(Decimal('.01'))),
        discount_tax=str(sum((Decimal(c['discount_tax']) for c in coupons), Decimal('0.00')).quantize(Decimal('.01'))),
        shipping_total=shipping_total,
        shipping_tax='0.00',
        line_items=[],
        shipping_lines=[dict(id=90, method_id=method_id, instance_id=int(instance_id),
                             total=shipping_total, total_tax='0.00', taxes=[])],
        tax_lines=[],
        fee_lines=[],
        meta_data=[],
    )
    if pickup_origin is not None:
        order['pickup_origin'] = pickup_origin
    if tender is not None:
        order['tender'] = tender

    tax_totals = {}
    tax_meta = {}
    cart_tax = Decimal('0.00')
    merchandise_net = Decimal('0.00')
    for idx, spec in enumerate(line_specs, start=1):
        product_id = spec['product_id']
        net = Decimal(spec['total'])
        merchandise_net += net
        resolved_rates = woo_table.resolve_quoted(quoted[str(product_id)]) if net > 0 else {}
        line_taxes = []
        line_tax_sum = Decimal('0.00')
        for rid, rinfo in resolved_rates.items():
            amt = (net * Decimal(rinfo['rate_percent']) / Decimal(100)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            line_taxes.append(dict(id=int(rid), total=str(amt)))
            line_tax_sum += amt
            tax_totals[rid] = tax_totals.get(rid, Decimal('0.00')) + amt
            tax_meta[rid] = rinfo
        cart_tax += line_tax_sum
        order['line_items'].append(dict(
            id=idx,
            product_id=product_id,
            variation_id=0,
            sku=spec['sku'],
            quantity=spec['quantity'],
            subtotal=spec['subtotal'],
            total=spec['total'],
            total_tax=str(line_tax_sum.quantize(Decimal('.01'))),
            taxes=line_taxes,
        ))
    for rid, total_amt in sorted(tax_totals.items(), key=lambda pair: int(pair[0])):
        order['tax_lines'].append(dict(
            rate_id=int(rid),
            rate_percent=tax_meta[rid]['rate_percent'],
            label=tax_meta[rid]['native_label'],
            compound=False,
            tax_total=str(total_amt.quantize(Decimal('.01'))),
            shipping_tax_total='0.00',
        ))
    order['cart_tax'] = str(cart_tax.quantize(Decimal('.01')))
    order['total_tax'] = str(cart_tax.quantize(Decimal('.01')))
    order['total'] = str((merchandise_net + Decimal(shipping_total) + cart_tax).quantize(Decimal('.01')))
    return order


class DynamicJurisdictionResolutionTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {KEY_ENV: SECRET})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_full_pipeline(self, order, config, draft, provider, *, now=NOW, payment='card',
                           catalog=None, item_classes=None):
        policy = config['channel_tax_policy']
        before_digest = policy_digest(policy)
        proof = issue(json.dumps(order).encode(), config, SECRET, now, calculator=provider, catalog=catalog)
        # Dynamic jurisdiction/rate discovery must NEVER alter the standing business policy digest.
        self.assertEqual(policy_digest(policy), before_digest)
        self.assertEqual(proof['proof']['policy_sha256'], before_digest)

        native = {k: v for k, v in order.items() if k != 'tender'}
        day = order['date_created_gmt'][:10]
        if payment == 'cash':
            settled = dict(native, status='processing', payment_method='cod', transaction_id='',
                           date_paid_gmt=None, meta_data=[dict(key=META, value=json.dumps(proof))])
            gateways = {'cod': 'cash'}
            kwargs = dict(cash_receipt_pilot=True)
        elif payment == 'zero':
            settled = dict(native, status='processing', payment_method='', transaction_id='',
                           date_paid_gmt=day + 'T12:00:01', meta_data=[dict(key=META, value=json.dumps(proof))])
            gateways = {'': 'manual_unpaid'}
            kwargs = dict(clover_capture_pilot=True)
        else:
            settled = dict(native, status='processing', payment_method='clover_payments',
                           transaction_id='synthetic-clover-tx', date_paid_gmt=day + 'T12:00:01',
                           meta_data=[dict(key=META, value=json.dumps(proof))])
            gateways = {'clover_payments': 'clover'}
            kwargs = dict(clover_capture_pilot=True)

        _, identity = woo_source(json.dumps(settled).encode(), policy['site_key'], 'synthetic-webhook')
        event = normalize_order(
            settled, identity, config['mappings'], gateways,
            reviewed_mapping=True,
            pilot_items={m['erp_item_code'] for m in config['mappings'].values()},
            channel_tax_policy=policy, production=True, **kwargs,
        )
        erp_draft, quote = compile_draft(event, draft)
        classes = item_classes if item_classes is not None else policy['item_classes']
        erp_taxes = validate_channel_evidence(quote, event, erp_draft, policy, classes, checkout_key=SECRET)
        return proof, event, erp_draft, quote, erp_taxes

    def test_reproduces_milliken_missing_key_defect_and_resolves_dynamically_with_empty_registry(self):
        # Sanitized reproduction of #342: state Sales 0.029, county Sales 0, previously unseen municipal Sales 0.025
        # under approved local delivery method szbd-shipping-method:5 with an EMPTY authorities registry.
        unseen_town = dict(country='US', state='CO', postcode='80543', city='Unseen Town',
                           address_1='100 Synthetic Main St', address_2='')
        unseen_id = authority_id('Unseen Town')

        def provider(address, day, kind):
            if kind == 623:
                return make_gis_response(address, day, kind, '03-0097', [
                    ('state', 'Colorado', 'Sales', 'exempt', '0.029'),
                    ('county', 'Weld', 'Sales', 'taxable', '0'),
                    ('municipal', 'Unseen Town', 'Sales', 'taxable', '0.025'),
                ])
            return make_gis_response(address, day, kind, '03-0097', [
                ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                ('county', 'Weld', 'Sales', 'taxable', '0'),
                ('municipal', 'Unseen Town', 'Sales', 'taxable', '0.025'),
            ])

        # 1. Legacy static policy without dynamic_jurisdictions reproduces exact missing-key failures:
        #    (a) completely empty authorities fails on state;
        #    (b) state + county present (matching production) fails on municipal:<unseen_id>.
        base_order, static_cfg, _ = dynamic_policy_config(authorities={})
        static_cfg['channel_tax_policy']['co_gis'].pop('dynamic_jurisdictions')
        with self.assertRaises(OrderReview) as empty_failed:
            cart_rates(dict(address=unseen_town, method='szbd-shipping-method:5', products=[5]),
                       static_cfg, DAY, provider)
        self.assertEqual((empty_failed.exception.code, empty_failed.exception.reason),
                         ('colorado_gis_review', 'gis_policy_mapping_missing'))
        static_cfg['channel_tax_policy']['co_gis']['authorities'] = {
            'state:' + authority_id('Colorado'): dict(name='Colorado', tax_types=dict(
                Sales=dict(account_head='Colorado DOR Sales Tax Payable - SYN', rate_ids={'0.029': '7'}))),
            'county:' + authority_id('Weld'): dict(name='Weld', tax_types={}),
        }
        with self.assertRaises(OrderReview) as failed:
            cart_rates(dict(address=unseen_town, method='szbd-shipping-method:5', products=[5]),
                       static_cfg, DAY, provider)
        self.assertEqual(failed.exception.code, 'colorado_gis_review')
        self.assertEqual(failed.exception.reason, 'gis_policy_mapping_missing')
        self.assertIsInstance(failed.exception.__cause__, KeyError)
        self.assertEqual(failed.exception.__cause__.args[0], f'municipal:{unseen_id}')

        # 2. Standing dynamic policy with empty authorities={} succeeds on first use for BOTH card & admin cash.
        base_order, cfg, draft = dynamic_policy_config(authorities={})
        woo_table = SyntheticWooTaxTable()
        quoted = cart_rates(dict(address=unseen_town, method='szbd-shipping-method:5', products=[4, 5]),
                            cfg, DAY, provider)
        self.assertEqual(len(quoted['4']), 1)
        self.assertEqual(len(quoted['5']), 2)
        self.assertTrue(all(row.get('dynamic') is True for row in quoted['5'].values()))

        # Repeat lookup returns identical deterministic rate keys & reuses the exact same Woo rate IDs.
        quoted_repeat = cart_rates(dict(address=unseen_town, method='szbd-shipping-method:5', products=[4, 5]),
                                   cfg, DAY, provider)
        self.assertEqual(quoted, quoted_repeat)

        line_specs = [
            dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='10.00', total='10.00'),
            dict(product_id=5, sku='KIT', quantity=1, subtotal='20.00', total='20.00'),
        ]
        # Card checkout (v1 proof)
        card_order = build_woo_order(base_order, woo_table, quoted, address=unseen_town,
                                     method='szbd-shipping-method:5', line_specs=line_specs, order_id=5010)
        proof, _, _, quote, erp_taxes = self._run_full_pipeline(card_order, cfg, draft, provider, payment='card')
        # Food: 10.00 * 2.5% = 0.25; Kit: 20.00 * 2.9% (0.58) + 20.00 * 2.5% (0.50) = 1.08 -> total tax 1.33
        self.assertEqual(card_order['total_tax'], '1.33')
        self.assertEqual(erp_taxes, [dict(account_head='Colorado DOR Sales Tax Payable - SYN', tax_amount='1.33')])
        self.assertEqual(len(proof['co_gis_rate_ids']), 2)
        self.assertEqual(len(quote['components']), 2)
        for comp in quote['components']:
            self.assertEqual(comp['location_code'], '03-0097')
            self.assertEqual(comp['effective_date'], DAY)
            self.assertEqual(comp['administration_route'], 'state_administered')
            self.assertEqual(comp['remittance_channel'], 'colorado_dor_suts')

        # Admin cash (COD) order recalculation & release (v2 cash proof)
        cash_order = build_woo_order(base_order, woo_table, quoted, address=unseen_town,
                                     method='szbd-shipping-method:5', line_specs=line_specs,
                                     order_id=5011, created_via='admin', tender='cash', status='processing')
        cash_proof, _, _, cash_quote, cash_taxes = self._run_full_pipeline(cash_order, cfg, draft, provider, payment='cash')
        self.assertEqual((cash_proof['proof']['version'], cash_proof['proof']['tender']), (2, 'cash'))
        self.assertEqual(cash_taxes, [dict(account_head='Colorado DOR Sales Tax Payable - SYN', tax_amount='1.33')])
        self.assertEqual(len(woo_table.rows_by_id), 2)  # No duplicate rows created on repeat lookup!

    def test_unseen_county_special_districts_combinations_and_same_zip_different_boundaries(self):
        # Two addresses in the EXACT SAME ZIP code (80534) with completely different tax boundaries:
        # Address A: Incorporated town + unseen county rate + 2 unseen special districts (state+county+city+2 districts)
        # Address B: Unincorporated county with 0% county rate & no municipal/district taxes (exempt grocery -> $0 tax)
        addr_a = dict(country='US', state='CO', postcode='80534', city='Boundary City',
                      address_1='101 Inside Boundary Rd', address_2='')
        addr_b = dict(country='US', state='CO', postcode='80534', city='Boundary City',
                      address_1='902 Outside Unincorporated Rd', address_2='')
        ref_a = address_identity(addr_a)[1]
        home_rule_key = 'municipal:' + authority_id('Boundary Home Rule')

        def provider(address, day, kind):
            _, ref = address_identity(address)
            if ref == ref_a:
                if kind == 623:
                    return make_gis_response(address, day, kind, '07-0901', [
                        ('state', 'Colorado', 'Sales', 'exempt', '0.029'),
                        ('county', 'Synthetic County', 'Sales', 'exempt', '0.0115'),
                        ('municipal', 'Boundary Home Rule', 'Grocery', 'taxable', '0.02'),
                        ('special_district', 'Synthetic Transit District', 'Sales', 'exempt', '0.01'),
                        ('special_district', 'Synthetic Cultural District', 'Sales', 'exempt', '0.001'),
                    ])
                return make_gis_response(address, day, kind, '07-0901', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Synthetic County', 'Sales', 'taxable', '0.0115'),
                    ('municipal', 'Boundary Home Rule', 'Sales', 'taxable', '0.0385'),
                    ('special_district', 'Synthetic Transit District', 'Sales', 'taxable', '0.01'),
                    ('special_district', 'Synthetic Cultural District', 'Sales', 'taxable', '0.001'),
                ])
            # Address B (same ZIP, outside city & districts, 0% county)
            return make_gis_response(address, day, kind, '03-9999', [
                ('state', 'Colorado', 'Sales', 'exempt' if kind == 623 else 'taxable', '0.029'),
                ('county', 'Zero County', 'Sales', 'taxable', '0'),
            ])

        base_order, cfg, draft = dynamic_policy_config(
            authorities={},
            overrides={home_rule_key: dict(route='home_rule_suts', name='Boundary Home Rule')},
        )
        woo_table = SyntheticWooTaxTable()

        # Address A: 5 distinct jurisdictions on KIT (2.9 + 1.15 + 3.85 + 1.0 + 0.1 = 9.0%) + Grocery (2.0%)
        quoted_a = cart_rates(dict(address=addr_a, method='flat_rate:17', products=[4, 5]), cfg, DAY, provider)
        self.assertEqual(len(quoted_a['4']), 1)
        self.assertEqual(len(quoted_a['5']), 5)
        order_a = build_woo_order(base_order, woo_table, quoted_a, address=addr_a, method='flat_rate:17',
                                  line_specs=[
                                      dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='10.00', total='10.00'),
                                      dict(product_id=5, sku='KIT', quantity=1, subtotal='100.00', total='100.00'),
                                  ], order_id=5020)
        _, _, _, quote_a, taxes_a = self._run_full_pipeline(order_a, cfg, draft, provider)
        # State (2.90) + County (1.15) + Transit (1.00) + Cultural (0.10) = 5.15 DOR;
        # Home-rule Grocery (0.20) + Home-rule Sales (3.85) = 4.05 Home-Rule SUTS.
        self.assertEqual(
            {row['account_head']: row['tax_amount'] for row in taxes_a},
            {
                'Colorado DOR Sales Tax Payable - SYN': '5.15',
                'Colorado Home-Rule SUTS Payable - SYN': '4.05',
            },
        )
        self.assertEqual(len(quote_a['components']), 6)

        # Address B (same ZIP!): Grocery is completely exempt ($0 tax, zero Woo rows needed), KIT has only state 2.9%
        quoted_b = cart_rates(dict(address=addr_b, method='flat_rate:17', products=[4, 5]), cfg, DAY, provider)
        self.assertEqual(quoted_b['4'], {})
        self.assertEqual(len(quoted_b['5']), 1)
        order_b = build_woo_order(base_order, woo_table, quoted_b, address=addr_b, method='flat_rate:17',
                                  line_specs=[
                                      dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='10.00', total='10.00'),
                                      dict(product_id=5, sku='KIT', quantity=1, subtotal='10.00', total='10.00'),
                                  ], order_id=5021)
        _, _, _, quote_b, taxes_b = self._run_full_pipeline(order_b, cfg, draft, provider)
        self.assertEqual(quote_b['lines'][0]['tax_outcome'], 'exempt')
        self.assertEqual(quote_b['lines'][0]['zero_reason'], 'reviewed_exempt')
        self.assertEqual(taxes_b, [dict(account_head='Colorado DOR Sales Tax Payable - SYN', tax_amount='0.29')])
        # Address B reused the exact same Colorado 2.9% Woo rate ID registered by Address A!
        self.assertEqual(len(woo_table.rows_by_id), 6)

    def test_rate_change_in_existing_authority_preserves_historical_evidence_and_policy_digest(self):
        addr = dict(country='US', state='CO', postcode='80534', city='Johnstown',
                    address_1='50 Existing Town Ave', address_2='')
        co_key = 'state:' + authority_id('Colorado')
        town_key = 'municipal:' + authority_id('Johnstown')
        pinned_authorities = {
            co_key: dict(name='Colorado', tax_types=dict(
                Sales=dict(account_head='Legacy State Liability - SYN', rate_ids={'0.029': '7'}),
            )),
            town_key: dict(name='Johnstown', tax_types=dict(
                Sales=dict(account_head='Legacy Town Liability - SYN', rate_ids={'0.035': '12'}),
            )),
        }
        base_order, cfg, draft = dynamic_policy_config(authorities=pinned_authorities)
        woo_table = SyntheticWooTaxTable(start_id=80)
        woo_table.register_pinned('7', native_label(co_key, 'Colorado', 'Sales', '0.029'), '2.9')
        woo_table.register_pinned('12', native_label(town_key, 'Johnstown', 'Sales', '0.035'), '3.5')

        def provider(address, day, kind):
            # Rate changes on 2027-01-01 from 0.035 to 0.0375 for existing authority Johnstown
            town_rate = '0.035' if day < '2027-01-01' else '0.0375'
            return make_gis_response(address, day, kind, '03-0075', [
                ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                ('municipal', 'Johnstown', 'Sales', 'taxable', town_rate),
            ])

        day_before, day_after = '2026-12-31', '2027-01-01'
        now_before = timestamp(day_before + 'T12:00:00')
        now_after = timestamp(day_after + 'T12:00:00')
        initial_digest = policy_digest(cfg['channel_tax_policy'])

        # 1. Order before rate change uses pinned Woo IDs '7' and '12'
        q_before = cart_rates(dict(address=addr, method='flat_rate:17', products=[5]), cfg, day_before, provider)
        self.assertEqual(set(q_before['5']), {'7', '12'})
        self.assertFalse(any(row.get('dynamic') for row in q_before['5'].values()))
        order_before = build_woo_order(base_order, woo_table, q_before, address=addr, method='flat_rate:17',
                                       line_specs=[dict(product_id=5, sku='KIT', quantity=1, subtotal='100.00', total='100.00')],
                                       day=day_before, order_id=5030)
        proof_before, event_before, draft_before, quote_before, taxes_before = self._run_full_pipeline(
            order_before, cfg, draft, provider, now=now_before,
        )
        self.assertNotIn('co_gis_rate_ids', proof_before)
        self.assertEqual({r['account_head']: r['tax_amount'] for r in taxes_before}, {
            'Legacy State Liability - SYN': '2.90', 'Legacy Town Liability - SYN': '3.50'})

        # 2. Order on/after 2027-01-01 encounters brand-new 0.0375 rate in existing authority Johnstown:
        #    - State still uses pinned ID '7'
        #    - Johnstown 0.0375 resolves dynamically with its reviewed Legacy Town Liability account!
        #    - Policy digest is UNCHANGED!
        q_after = cart_rates(dict(address=addr, method='flat_rate:17', products=[5]), cfg, day_after, provider)
        rk_new = rate_key(town_key, 'Sales', '0.0375')
        self.assertEqual(set(q_after['5']), {'7', rk_new})
        self.assertTrue(q_after['5'][rk_new]['dynamic'])
        order_after = build_woo_order(base_order, woo_table, q_after, address=addr, method='flat_rate:17',
                                      line_specs=[dict(product_id=5, sku='KIT', quantity=1, subtotal='100.00', total='100.00')],
                                      day=day_after, order_id=5031)
        proof_after, _, _, quote_after, taxes_after = self._run_full_pipeline(
            order_after, cfg, draft, provider, now=now_after,
        )
        self.assertEqual(policy_digest(cfg['channel_tax_policy']), initial_digest)
        self.assertEqual(proof_after['co_gis_rate_ids'], {rk_new: '80'})
        self.assertEqual({r['account_head']: r['tax_amount'] for r in taxes_after}, {
            'Legacy State Liability - SYN': '2.90', 'Legacy Town Liability - SYN': '3.75'})

        # 3. Historical order #5030 STILL replays & validates cleanly after the rate change (and old Woo row '12' is intact)!
        self.assertIn('12', woo_table.rows_by_id)
        self.assertEqual(woo_table.rows_by_id['12']['rate_percent'], '3.5')
        self.assertEqual(
            validate_channel_evidence(quote_before, event_before, draft_before,
                                      cfg['channel_tax_policy'], cfg['channel_tax_policy']['item_classes'],
                                      checkout_key=SECRET),
            taxes_before,
        )

    def test_concurrent_first_use_requests_produce_deterministic_identities_and_single_rate_row(self):
        addr = dict(country='US', state='CO', postcode='80615', city='Concurrent Town',
                    address_1='77 Parallel Way', address_2='')

        def provider(address, day, kind):
            return make_gis_response(address, day, kind, '03-0888', [
                ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                ('municipal', 'Concurrent Town', 'Sales', 'taxable', '0.0325'),
            ])

        base_order, cfg, draft = dynamic_policy_config(authorities={})
        woo_table = SyntheticWooTaxTable(start_id=200)
        app = application(cfg, TOKEN, SECRET, calculator=provider, clock=lambda: NOW)

        def post(path, payload):
            raw = json.dumps(payload).encode()
            status = []
            resp = app(
                dict(REQUEST_METHOD='POST', PATH_INFO=path, CONTENT_LENGTH=str(len(raw)),
                     HTTP_AUTHORIZATION='Bearer ' + TOKEN, **{'wsgi.input': BytesIO(raw)}),
                lambda code, _: status.append(code),
            )
            return status[0], json.loads(b''.join(resp))

        barrier = threading.Barrier(12)

        def worker(i):
            barrier.wait()
            st, calc = post('/calculate', dict(address=addr, method='flat_rate:17', products=[5]))
            self.assertEqual(st, '200 OK')
            order = build_woo_order(base_order, woo_table, calc['rates'], address=addr, method='flat_rate:17',
                                    line_specs=[dict(product_id=5, sku='KIT', quantity=1, subtotal='10.00', total='10.00')],
                                    order_id=6000 + i)
            st2, proof = post('/verify', order)
            self.assertEqual(st2, '200 OK')
            return calc['policy_sha256'], proof['co_gis_rate_ids']

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(worker, range(12)))

        # Every concurrent caller observed the exact same policy digest and the exact same two Woo rate IDs!
        digests = {r[0] for r in results}
        bindings = {json.dumps(r[1], sort_keys=True) for r in results}
        self.assertEqual(len(digests), 1)
        self.assertEqual(len(bindings), 1)
        self.assertEqual(len(woo_table.rows_by_id), 2)

    def test_discounts_zero_balance_rounded_zero_pickup_freight_and_dynamic_erp_catalog(self):
        unseen_stat = dict(country='US', state='CO', postcode='80520', city='Statutory Village',
                           address_1='10 Village Rd', address_2='')
        unseen_hr = dict(country='US', state='CO', postcode='80302', city='HomeRule City',
                         address_1='20 HomeRule Blvd', address_2='')
        pickup_origin = dict(country='US', state='CO', postcode='80534', city='Origin Town',
                             address_1='1 Farm Lane', address_2='')
        hr_key = 'municipal:' + authority_id('HomeRule City')
        excluded_town = dict(country='US', state='CO', postcode='80521', city='Freight Special Town',
                             address_1='30 Freight St', address_2='')
        excluded_key = 'municipal:' + authority_id('Freight Special Town')

        def provider(address, day, kind):
            city = address['city'].title()
            if city == 'Homerule City':
                return make_gis_response(address, day, kind, '07-0016', [
                    ('state', 'Colorado', 'Sales', 'exempt' if kind == 623 else 'taxable', '0.029'),
                    ('municipal', 'HomeRule City', 'Sales', 'taxable', '0.0386'),
                ])
            if city == 'Freight Special Town':
                return make_gis_response(address, day, kind, '03-0404', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('municipal', 'Freight Special Town', 'Sales', 'taxable', '0.025'),
                ])
            return make_gis_response(address, day, kind, '03-0111', [
                ('state', 'Colorado', 'Sales', 'exempt' if kind == 623 else 'taxable', '0.029'),
                ('municipal', city, 'Sales', 'taxable', '0.025'),
            ])

        base_order, cfg, draft = dynamic_policy_config(
            authorities={},
            overrides={hr_key: 'home_rule_suts'},
            excluded_freight=[excluded_key],
        )
        cfg['channel_tax_policy']['pickup'] = {'pickup_location:0': {'origin': pickup_origin, 'co_gis': True}}
        woo_table = SyntheticWooTaxTable()

        # 1. Partial discount with uneven cents across qty=3 ($10.00 -> $8.00 net, coupon $2.00) + dynamic ERP catalog!
        erp_review_id = 'e' * 64
        erp_catalog = ErpProducts(
            'https://erp.synthetic.test', 'token a:b', cfg['channel_tax_policy']['site_key'],
            call=lambda origin, auth, query, ca_file=None: dict(
                day=DAY,
                products={'99': dict(item='NEW-ERP-KIT', sku='NEW-KIT', product_id=99, ecommerce_id=99)},
                items={'NEW-ERP-KIT': dict(disabled=False, review=dict(
                    review_id=erp_review_id, commercial_class='cultivation_supply', gis_classification=1, effective_from=DAY))},
            ),
        )
        # Note: NEW-ERP-KIT is NOT in policy.item_classes or co_gis.item_classifications, AND Statutory Village is NOT in authorities!
        quoted_dyn = cart_rates(dict(address=unseen_stat, method='flat_rate:17', products=[99]),
                                cfg, DAY, provider, catalog=erp_catalog)
        cfg_with_map = deepcopy(cfg)
        cfg_with_map['mappings']['99'] = dict(erp_item_code='NEW-ERP-KIT', sku='NEW-KIT', ecommerce_id=99)
        disc_order = build_woo_order(
            base_order, woo_table, quoted_dyn, address=unseen_stat, method='flat_rate:17',
            line_specs=[dict(product_id=99, sku='NEW-KIT', quantity=3, subtotal='10.00', total='8.00')],
            coupons=[dict(code='store-promo', discount='2.00', discount_tax='0.11')],
            order_id=5040,
        )
        proof_d, _, _, quote_d, taxes_d = self._run_full_pipeline(
            disc_order, cfg_with_map, draft, provider, catalog=erp_catalog,
            item_classes={**cfg['channel_tax_policy']['item_classes'], 'NEW-ERP-KIT': 'cultivation_supply'},
        )
        self.assertIn('NEW-ERP-KIT', proof_d['item_tax'])
        # 8.00 * 2.9% = 0.232 -> 0.23; 8.00 * 2.5% = 0.20 -> total 0.43
        self.assertEqual(taxes_d, [dict(account_head='Colorado DOR Sales Tax Payable - SYN', tax_amount='0.43')])

        # 2. Zero-balance physical basket (100% seller-funded discount, free shipping) -> zero tax, zero GIS calls needed
        zero_order = build_woo_order(
            base_order, woo_table, {'4': {}}, address=unseen_stat, method='free_shipping:3',
            line_specs=[dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='10.00', total='0.00')],
            coupons=[dict(code='store-promo', discount='10.00', discount_tax='0.00')],
            order_id=5041,
        )
        _, _, _, quote_z, taxes_z = self._run_full_pipeline(zero_order, cfg, draft, provider=None, payment='zero')
        self.assertEqual(taxes_z, [])
        self.assertEqual(quote_z['lines'][0]['tax_outcome'], 'zero_taxable_base')

        # 3. Rounded-zero positive rate ($0.10 net at 2.5% -> $0.00 rounded)
        quoted_tiny = cart_rates(dict(address=unseen_stat, method='flat_rate:17', products=[4]), cfg, DAY, provider)
        tiny_order = build_woo_order(
            base_order, woo_table, quoted_tiny, address=unseen_stat, method='flat_rate:17',
            line_specs=[dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='0.10', total='0.10')],
            order_id=5042,
        )
        _, _, _, quote_tiny, taxes_tiny = self._run_full_pipeline(tiny_order, cfg, draft, provider)
        self.assertEqual(quote_tiny['lines'][0]['tax_outcome'], 'rounded_zero')
        self.assertEqual(quote_tiny['lines'][0]['zero_reason'], 'rounded_zero')
        self.assertEqual(taxes_tiny, [])

        # 4. Pickup sourcing to reviewed Colorado origin even when shipping address is out-of-state
        out_of_state = dict(country='US', state='TX', postcode='78701', city='Austin',
                            address_1='1 Customer Ave', address_2='')
        quoted_pickup = cart_rates(dict(address=out_of_state, method='pickup_location:0',
                                        pickup_origin=pickup_origin, products=[4]), cfg, DAY, provider)
        pickup_order = build_woo_order(
            base_order, woo_table, quoted_pickup, address=out_of_state, method='pickup_location:0',
            pickup_origin=pickup_origin,
            line_specs=[dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='10.00', total='10.00')],
            order_id=5043,
        )
        _, _, _, quote_p, taxes_p = self._run_full_pipeline(pickup_order, cfg, draft, provider)
        self.assertEqual(quote_p['channel'], 'pickup')
        self.assertEqual(quote_p['address_ref'], address_identity(pickup_origin)[1])
        self.assertEqual(taxes_p, [dict(account_head='Colorado DOR Sales Tax Payable - SYN', tax_amount='0.25')])

        # 5. Paid freight ($8.55):
        #    - State-administered unseen town (allowed_routes=['state_administered']) -> exempt freight allowed!
        #    - Home-rule city (NOT in allowed_routes) -> FAILS CLOSED (gis_freight_unreviewed)!
        #    - Explicitly excluded statutory town -> FAILS CLOSED (gis_freight_unreviewed)!
        freight_ok = build_woo_order(
            base_order, woo_table, {'4': {}}, address=unseen_stat, method='flat_rate:17',
            shipping_total='8.55',
            line_specs=[dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='10.00', total='0.00')],
            coupons=[dict(code='store-promo', discount='10.00', discount_tax='0.00')],
            order_id=5044,
        )
        _, _, _, quote_f, taxes_f = self._run_full_pipeline(freight_ok, cfg, draft, provider)
        self.assertEqual(quote_f['lines'][1]['zero_reason'], 'optional_separately_stated_freight')
        self.assertEqual(taxes_f, [])

        for blocked_addr in (unseen_hr, excluded_town):
            freight_bad = build_woo_order(
                base_order, woo_table, {'4': {}}, address=blocked_addr, method='flat_rate:17',
                shipping_total='8.55',
                line_specs=[dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='10.00', total='0.00')],
                coupons=[dict(code='store-promo', discount='10.00', discount_tax='0.00')],
                order_id=5045,
            )
            with self.assertRaises(OrderReview) as ctx:
                issue(json.dumps(freight_bad).encode(), cfg, SECRET, NOW, calculator=provider)
            self.assertEqual((ctx.exception.code, ctx.exception.reason),
                             ('tax_shipping_policy_review', 'freight_jurisdiction_unreviewed'))

    def test_fail_closed_guardrails_remittance_blocked_expired_tamper_and_provider_outage(self):
        direct_city = dict(country='US', state='CO', postcode='81435', city='Direct HomeRule',
                           address_1='10 Direct St', address_2='')
        direct_key = 'municipal:' + authority_id('Direct HomeRule')
        blocked_city = dict(country='US', state='CO', postcode='80427', city='Blocked City',
                            address_1='20 Blocked St', address_2='')
        blocked_key = 'municipal:' + authority_id('Blocked City')

        def provider(address, day, kind):
            city = address['city'].title()
            return make_gis_response(address, day, kind, '57-0001', [
                ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                ('municipal', city, 'Sales', 'taxable', '0.045'),
            ])

        # 1. Non-SUTS direct home-rule city FAILS CLOSED with tax_remittance_readiness_review
        #    EVEN WHEN by_level['municipal'] is configured!
        base_order, cfg, draft = dynamic_policy_config(
            authorities={},
            overrides={direct_key: 'home_rule_direct'},
            blocked={blocked_key: 'Pending local nexus/registration review'},
            by_level={'municipal': {'Sales': 'Municipal Level Account - SYN'}},
        )
        with self.assertRaises(OrderReview) as ctx:
            cart_rates(dict(address=direct_city, method='flat_rate:17', products=[5]), cfg, DAY, provider)
        self.assertEqual((ctx.exception.code, ctx.exception.reason),
                         ('tax_remittance_readiness_review', 'remittance_route_unconfigured:home_rule_direct'))

        # 2. Explicitly blocked jurisdiction FAILS CLOSED with tax_collection_scope_review
        with self.assertRaises(OrderReview) as ctx:
            cart_rates(dict(address=blocked_city, method='flat_rate:17', products=[5]), cfg, DAY, provider)
        self.assertEqual((ctx.exception.code, ctx.exception.reason),
                         ('tax_collection_scope_review', 'jurisdiction_registration_blocked'))

        # 3. Expired administration registry FAILS CLOSED with tax_collection_scope_review
        expired_cfg = deepcopy(cfg)
        expired_cfg['channel_tax_policy']['co_gis']['dynamic_jurisdictions']['administration_registry']['valid_through'] = '2026-12-01'
        with self.assertRaises(OrderReview) as ctx:
            cart_rates(dict(address=dict(direct_city, city='Other Statutory'), method='flat_rate:17', products=[5]),
                       expired_cfg, DAY, provider)
        self.assertEqual((ctx.exception.code, ctx.exception.reason),
                         ('tax_collection_scope_review', 'administration_metadata_expired'))

        # 4. Unapproved jurisdiction level FAILS CLOSED with tax_collection_scope_review
        no_district_cfg = deepcopy(cfg)
        no_district_cfg['channel_tax_policy']['co_gis']['dynamic_jurisdictions']['collection_scope']['allowed_levels'] = [
            'state', 'county', 'municipal']
        with self.assertRaises(OrderReview) as ctx:
            cart_rates(
                dict(address=dict(direct_city, city='District Town'), method='flat_rate:17', products=[5]),
                no_district_cfg, DAY,
                lambda a, d, k: make_gis_response(a, d, k, '03-0100', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('special_district', 'Unapproved District', 'Sales', 'taxable', '0.01'),
                ]),
            )
        self.assertEqual((ctx.exception.code, ctx.exception.reason),
                         ('tax_collection_scope_review', 'collection_level_unapproved'))

        # 5. Provider outage & malformed address echo FAIL CLOSED cleanly with distinct reasons (never zero tax!)
        for err_reason in ('gis_timeout', 'gis_http_5xx', 'gis_address_mismatch'):
            def failing(_a, _d, _k, reason=err_reason):
                raise ColoradoGISError('Colorado GIS lookup unavailable or invalid', reason=reason)
            with self.assertRaises(OrderReview) as ctx:
                cart_rates(dict(address=dict(direct_city, city='Any Town'), method='flat_rate:17', products=[5]),
                           cfg, DAY, failing)
            self.assertEqual((ctx.exception.code, ctx.exception.reason), ('colorado_gis_review', err_reason))

        # 6. Tampering with co_gis_rate_ids or enriched component metadata FAILS CLOSED in ERPNext contract
        good_addr = dict(country='US', state='CO', postcode='80543', city='Tamper Test Town',
                         address_1='55 Integrity Ln', address_2='')
        woo_table = SyntheticWooTaxTable()
        quoted = cart_rates(dict(address=good_addr, method='flat_rate:17', products=[5]), cfg, DAY, provider)
        order = build_woo_order(base_order, woo_table, quoted, address=good_addr, method='flat_rate:17',
                                line_specs=[dict(product_id=5, sku='KIT', quantity=1, subtotal='10.00', total='10.00')],
                                order_id=5050)
        _, event, erp_draft, quote, _ = self._run_full_pipeline(order, cfg, draft, provider)

        for field, bad_val in (
            ('location_code', '99-9999'),
            ('administration_route', 'home_rule_suts'),
            ('remittance_channel', 'forged_channel'),
            ('effective_date', '2025-01-01'),
        ):
            tampered = deepcopy(quote)
            tampered['components'][0][field] = bad_val
            tampered['quote_id'] = digest({k: v for k, v in tampered.items() if k != 'quote_id'})
            with self.assertRaises(ValueError):
                validate_channel_evidence(tampered, event, erp_draft, cfg['channel_tax_policy'],
                                          cfg['channel_tax_policy']['item_classes'], checkout_key=SECRET)

        # Extra unexpected rate binding in co_gis_rate_ids is rejected
        tampered_bind = deepcopy(quote)
        tampered_bind['co_gis_rate_ids']['co:' + 'f' * 24] = '999'
        tampered_bind['quote_id'] = digest({k: v for k, v in tampered_bind.items() if k != 'quote_id'})
        with self.assertRaises(ValueError):
            validate_channel_evidence(tampered_bind, event, erp_draft, cfg['channel_tax_policy'],
                                      cfg['channel_tax_policy']['item_classes'], checkout_key=SECRET)

    def test_policy_renewal_and_catalog_readiness_audit_dynamic_jurisdictions(self):
        _, cfg, _ = dynamic_policy_config(authorities={})
        # 1. Catalog readiness verifies dynamic liability_routing accounts even with empty authorities={}
        woo_export = {
            '4': dict(tax_status='taxable', tax_class=''),
            '5': dict(tax_status='taxable', tax_class=''),
            '6': dict(tax_status='taxable', tax_class=''),
        }
        verified_accounts = {
            'Colorado DOR Sales Tax Payable - SYN',
            'Colorado Home-Rule SUTS Payable - SYN',
        }
        ok = readiness.report(cfg, woo_export, verified_accounts)
        self.assertTrue(ok['ready'])
        self.assertEqual(ok['liability_issues'], [])

        missing = readiness.report(cfg, woo_export, {'Colorado DOR Sales Tax Payable - SYN'})
        self.assertFalse(missing['ready'])
        self.assertTrue(any(row['issue'] == 'unverified_erp_liability' for row in missing['liability_issues']))

        # 2. Policy renewal audits administration_registry expiry and allows dynamic rate changes without static rate_ids
        worker_cfg = dict(
            channel_tax_policy=cfg['channel_tax_policy'],
            routine_order_policy=dict(
                enabled=True, version=1, policy_id='routine-syn', tax_policy_id=cfg['channel_tax_policy']['policy_id'],
                valid_from='2026-01-01', valid_through='2027-12-31',
            ),
        )
        ok_audit = renewal.audit_configs(
            worker_cfg, as_of=date(2026, 12, 27), expected_rates=['Unseen Town=0.025'],
        )
        self.assertEqual(ok_audit['status'], 'ok')

        expired_audit = renewal.audit_configs(
            worker_cfg, as_of=date(2028, 1, 5),
        )
        self.assertEqual(expired_audit['status'], 'failed')
        self.assertTrue(any(f['code'] == 'administration_metadata_expired' for f in expired_audit['failures']))


if __name__ == '__main__':
    unittest.main()
