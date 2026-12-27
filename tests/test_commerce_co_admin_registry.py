"""Tests for authoritative Colorado DR 1002/SUTS registry building, crosswalk, completeness, coordinated policy prep, and Milliken verification (#342)."""
from copy import deepcopy
import csv
from datetime import date
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for path in (
    ROOT / 'integrations' / 'commerce',
    ROOT / 'erpnext' / 'apps' / 'rootedops_commerce',
    ROOT / 'scripts',
    ROOT / 'tests',
):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import commerce_co_admin_registry as reg_cli
import commerce_co_catalog_readiness as readiness
import commerce_co_dynamic_policy as dyn_policy
import commerce_policy_renewal as renewal
from checkout_co_gis import cart_rates
from checkout_tax import KEY_ENV, META, issue, timestamp
from destination_jurisdiction import policy_digest
from draft_mapping import compile_draft
from orders import OrderReview, normalize_order, woo_source
from rootedops_commerce.co_gis_policy import (
    ColoradoGISPolicyError,
    authority_id,
    validate_dynamic_config,
)
from rootedops_commerce.tax_contract import validate_channel_evidence
from test_commerce_checkout_tax import SECRET, fixtures
from test_commerce_dynamic_jurisdictions import (
    SyntheticWooTaxTable,
    build_woo_order,
    make_gis_response,
)

# Representative official Colorado home-rule names plus synthetic fill to match Colorado's ~70 self-collecting cities.
REAL_SUTS_HOME_RULE = [
    ('Arvada', '11-0001', 'Jefferson'),
    ('Aurora', '10-0002', 'Arapahoe'),
    ('Boulder', '07-0016', 'Boulder'),
    ('Broomfield', '64-0001', 'Broomfield'),
    ('Colorado Springs', '04-0001', 'El Paso'),
    ('Denver', '01-0001', 'Denver'),
    ('Fort Collins', '06-0001', 'Larimer'),
    ('Greeley', '03-0057', 'Weld'),
    ('Longmont', '07-0019', 'Boulder'),
    ('Loveland', '06-0002', 'Larimer'),
    ('Mt. Crested Butte', '40-0005', 'Gunnison'),
    ('Windsor', '03-0121', 'Weld'),
]
REAL_DIRECT_HOME_RULE = [
    ('Central City', '60-0001', 'Gilpin'),
    ('Delta', '18-0001', 'Delta'),
    ('Telluride', '57-0001', 'San Miguel'),
]
REAL_STATUTORY_TOWNS = [
    ('Milliken', '03-0097', 'Weld'),
    ('Johnstown', '03-0075', 'Weld'),
    ('Eaton', '03-0045', 'Weld'),
    ('Mead', '03-0093', 'Weld'),
    ('Berthoud', '06-0010', 'Larimer'),
]


def write_synthetic_official_sources(directory: Path, *, sc_fill=55, state_fill=195):
    dr_path = directory / 'dr1002.csv'
    suts_path = directory / 'suts.csv'

    dr_rows = []
    suts_rows = []
    for name, code, county in REAL_SUTS_HOME_RULE:
        dr_rows.append(dict(municipality=name, location_code=code, county=county, administration='self_collecting'))
        suts_rows.append(dict(jurisdiction=name + '*', participating='yes'))
    for name, code, county in REAL_DIRECT_HOME_RULE:
        dr_rows.append(dict(municipality=name, location_code=code, county=county, administration='self_collecting'))
        suts_rows.append(dict(jurisdiction=name + '*', participating='no'))
    for idx in range(sc_fill):
        name = f'Synthetic Home Rule {idx:03d}'
        dr_rows.append(dict(municipality=name, location_code=f'09-{idx:04d}', county='Synthetic', administration='self_collecting'))
        suts_rows.append(dict(jurisdiction=name + '*', participating='yes'))

    for name, code, county in REAL_STATUTORY_TOWNS:
        dr_rows.append(dict(municipality=name, location_code=code, county=county, administration='state_administered'))
        suts_rows.append(dict(jurisdiction=name, participating='yes'))
    for idx in range(state_fill):
        name = f'Synthetic Statutory Town {idx:03d}'
        dr_rows.append(dict(municipality=name, location_code=f'22-{idx:04d}', county='Synthetic', administration='state_administered'))

    with dr_path.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['municipality', 'location_code', 'county', 'administration'])
        w.writeheader()
        w.writerows(dr_rows)
    with suts_path.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['jurisdiction', 'participating'])
        w.writeheader()
        w.writerows(suts_rows)
    return dr_path, suts_path


def legacy_participant_configs():
    """Construct synchronized pre-342 worker, checkout, and ERP configs matching production structure."""
    order, cfg, rule, draft = fixtures()
    policy = cfg['channel_tax_policy']
    policy.update(
        policy_id='co-tax-policy-2026-12-legacy',
        valid_from='2026-07-01',
        valid_through='2026-12-31',
        destinations={},
    )
    policy['item_classes'].update(KIT='cultivation_supply', SUPP='other_reviewed')
    cfg['mappings'].update({
        '5': dict(erp_item_code='KIT', sku='KIT', ecommerce_id=13),
        '6': dict(erp_item_code='SUPP', sku='SUPP', ecommerce_id=14),
    })
    co_rule = {
        **rule,
        'valid_from': '2026-07-01',
        'valid_through': '2026-12-31',
        'rates': {},
        'classes': {},
        'shipping_methods': ['szbd-shipping-method:5', 'flat_rate:17', 'free_shipping:3', 'pickup_location:0'],
    }
    co_rule.pop('evidence_id', None)
    # Existing production-like static authorities (Colorado, Weld, Johnstown only — Milliken absent!).
    # Preserves existing Johnstown accounting history and pinned Woo rate IDs.
    policy['co_gis'] = dict(
        item_classifications={'FOOD': 623, 'KIT': 1, 'SUPP': 235},
        authorities={
            'state:' + authority_id('Colorado'): dict(
                name='Colorado',
                optional_freight_reference='CDOR Special Rule 18',
                tax_types=dict(Sales=dict(account_head='Colorado State Sales Tax Payable - DML', rate_ids={'0.029': '7'})),
            ),
            'county:' + authority_id('Weld'): dict(
                name='Weld',
                optional_freight_reference='State-administered Weld County',
                tax_types={},
            ),
            'municipal:' + authority_id('Johnstown'): dict(
                name='Johnstown',
                optional_freight_reference='Johnstown state-administered freight',
                tax_types=dict(Sales=dict(account_head='Johnstown Sales Tax Payable - DML', rate_ids={'0.035': '12'})),
            ),
        },
        rule=co_rule,
        optional_freight=dict(
            methods=['flat_rate:17', 'szbd-shipping-method:5'],
            pickup_offer_reference='free-johnstown-pickup-audit',
        ),
    )
    routine = dict(
        enabled=True,
        version=1,
        policy_id='routine-policy-2026-12-legacy',
        tax_policy_id=policy['policy_id'],
        valid_from='2026-07-01',
        valid_through='2026-12-31',
    )
    worker_cfg = dict(channel_tax_policy=deepcopy(policy), routine_order_policy=deepcopy(routine), mappings=deepcopy(cfg['mappings']))
    checkout_cfg = dict(channel_tax_policy=deepcopy(policy), mappings=deepcopy(cfg['mappings']))
    erp_cfg = dict(commerce_channel_tax_policy=deepcopy(policy), commerce_routine_order=deepcopy(routine))
    return order, worker_cfg, checkout_cfg, erp_cfg, draft


class AuthoritativeRegistryAndPolicyReadinessTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {KEY_ENV: SECRET})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_build_registry_completeness_crosswalk_aliases_and_tamper_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dr_path, suts_path = write_synthetic_official_sources(root)
            registry, report = reg_cli.build_registry(
                dr_path, suts_path,
                dr1002_edition='2026-07-01', suts_as_of='2026-12-27',
                valid_from='2026-07-01', valid_through='2026-12-31',
            )
            comp = registry['completeness']
            self.assertEqual(comp['mode'], 'authoritative_complete')
            self.assertEqual(comp['self_collecting_total'], 70)
            self.assertEqual(comp['home_rule_suts_count'], 67)
            self.assertEqual(comp['home_rule_direct_count'], 3)
            self.assertEqual(comp['state_administered_municipal_count'], 200)
            self.assertGreater(comp['alias_override_count'], 0)

            # Crosswalk check: Mt. Crested Butte alias ("Mount Crested Butte"), consolidated Denver/Broomfield county+municipal,
            # Greeley/Boulder home_rule_suts, Telluride/Central City home_rule_direct, Milliken state_administered!
            self.assertEqual(registry['overrides']['municipal:' + authority_id('Mount Crested Butte')]['route'], 'home_rule_suts')
            self.assertEqual(registry['overrides']['municipal:' + authority_id('Mt. Crested Butte')]['route'], 'home_rule_suts')
            self.assertEqual(registry['overrides']['county:' + authority_id('Denver')]['route'], 'home_rule_suts')
            self.assertEqual(registry['overrides']['county:' + authority_id('Broomfield')]['route'], 'home_rule_suts')
            self.assertEqual(registry['overrides']['municipal:' + authority_id('Telluride')]['route'], 'home_rule_direct')
            # Milliken matches the exact production KeyError hash from RootedOps #342!
            milliken_id = authority_id('Milliken')
            self.assertEqual(milliken_id, 'cf0c34da20ca4a4318ea58cf424a1859')
            self.assertNotIn('municipal:' + milliken_id, registry['overrides'])

            # Probe crosswalk validator passes on Milliken (03-0097), Greeley (03-0057), Mount Crested Butte, Telluride
            probes = [
                dict(
                    location_code='03-0097',
                    taxes=[
                        dict(level='state', id=authority_id('Colorado'), name='Colorado'),
                        dict(level='county', id=authority_id('Weld'), name='Weld'),
                        dict(level='municipal', id=milliken_id, name='Milliken'),
                    ],
                    expected_routes={'Milliken': 'state_administered'},
                ),
                dict(
                    location_code='40-0005',
                    taxes=[
                        dict(level='state', id=authority_id('Colorado'), name='Colorado'),
                        dict(level='municipal', id=authority_id('Mount Crested Butte'), name='Mount Crested Butte'),
                    ],
                    expected_routes={'Mount Crested Butte': 'home_rule_suts'},
                ),
                dict(
                    location_code='57-0001',
                    taxes=[
                        dict(level='state', id=authority_id('Colorado'), name='Colorado'),
                        dict(level='municipal', id=authority_id('Telluride'), name='Telluride'),
                    ],
                    expected_routes={'Telluride': 'home_rule_direct'},
                ),
            ]
            probe_result = reg_cli.verify_crosswalk_probes(registry, probes, as_of='2026-12-27')
            self.assertTrue(probe_result['ok'], msg=probe_result)

            # Anti-misclassification: tampering/deleting ONE home-rule city fails closed with gis_registry_incomplete!
            tampered = deepcopy(registry)
            del tampered['overrides']['municipal:' + authority_id('Greeley')]
            with self.assertRaises(ColoradoGISPolicyError) as err:
                validate_dynamic_config(
                    dict(
                        enabled=True, version=1, review_reference='test', require_authoritative_registry=True,
                        collection_scope=dict(state='CO', allowed_levels=['state', 'county', 'municipal', 'special_district'],
                                              allowed_tax_types=['Sales', 'Grocery'], require_state_row=True),
                        administration_registry=tampered,
                        liability_routing=dict(by_route=dict(state_administered=dict(
                            account_head='Sales Tax Payable - SYN', remittance_channel='colorado_dor_suts'))),
                    ),
                    '2026-12-27',
                )
            self.assertEqual(err.exception.reason, 'gis_registry_incomplete')

            # Anti-misclassification: truncated DR 1002 refuses build!
            trunc_dir = root / 'trunc'
            trunc_dir.mkdir()
            dr_small, suts_small = write_synthetic_official_sources(trunc_dir, sc_fill=5, state_fill=195)
            with self.assertRaisesRegex(ValueError, 'Incomplete DR 1002 self-collecting coverage'):
                reg_cli.build_registry(
                    dr_small, suts_small,
                    dr1002_edition='2026-07-01', suts_as_of='2026-12-27',
                    valid_from='2026-07-01', valid_through='2026-12-31',
                )

            # Anti-misclassification: typo/unrecognized SUTS home-rule city refuses build!
            typo_suts = root / 'suts_typo.csv'
            typo_suts.write_text(suts_path.read_text(encoding='utf-8') + 'Misspelled HomeRule*,yes\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'does not match any DR 1002 self-collecting municipality'):
                reg_cli.build_registry(
                    dr_path, typo_suts,
                    dr1002_edition='2026-07-01', suts_as_of='2026-12-27',
                    valid_from='2026-07-01', valid_through='2026-12-31',
                )

    def test_coordinated_policy_preparation_milliken_first_use_and_safeguards(self):
        # Explicitly verifies Milliken (03-0097, municipal:cf0c34da20ca4a4318ea58cf424a1859, 0.025)
        # using a synthetic placeholder civic address (never any private customer address!),
        # Colorado Revenue Online remittance with `Colorado State Sales Tax Payable - DML`,
        # preserved Johnstown accounting history, and independently toggleable `home_rule_suts` (Windsor).
        day = '2026-12-27'
        now = timestamp(day + 'T12:00:00')
        verified_accounts = {
            'Colorado State Sales Tax Payable - DML',
            'Johnstown Sales Tax Payable - DML',
            'Colorado SUTS Home-Rule Tax Payable - DML',
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dr_path, suts_path = write_synthetic_official_sources(root)
            registry, _ = reg_cli.build_registry(
                dr_path, suts_path,
                dr1002_edition='2026-07-01', suts_as_of='2026-12-27',
                valid_from='2026-07-01', valid_through='2026-12-31',
            )
            base_order, worker_cfg, checkout_cfg, erp_cfg, draft = legacy_participant_configs()
            old_sha = policy_digest(worker_cfg['channel_tax_policy'])

            # Unverified ERP liability account is refused before writing anything.
            with self.assertRaisesRegex(ValueError, 'not in the operator-verified'):
                dyn_policy.build_dynamic_section(
                    registry, review_reference='REV-342', as_of=day,
                    verified_accounts=verified_accounts,
                    state_administered_account='Invented Unreviewed Account - DML',
                )

            # 1. Initial Colorado Revenue Online rollout (state_administered enabled with
            #    Colorado State Sales Tax Payable - DML; home_rule_suts pre-configured with enabled=False).
            sa_only_section = dyn_policy.build_dynamic_section(
                registry, review_reference='REV-342-CO-REV-ONLINE', as_of=day,
                verified_accounts=verified_accounts,
                state_administered_account='Colorado State Sales Tax Payable - DML',
                state_remittance_channel='colorado_revenue_online',
                enable_state_administered_freight=True,
                freight_review_reference='CDOR Special Rule 18 optional pickup',
            )
            staged = dyn_policy.prepare_coordinated_policy(
                worker_config=worker_cfg,
                checkout_config=checkout_cfg,
                erp_site_config=erp_cfg,
                registry=registry,
                new_tax_policy_id='co-tax-policy-2026-12-dynamic-v1',
                new_routine_policy_id='routine-policy-2026-12-dynamic-v1',
                as_of=day,
                dynamic_section=sa_only_section,
            )
            self.assertEqual(staged['audit']['failures'], [])
            self.assertEqual(staged['audit']['status'], 'expiring_soon')  # 4 days before 2026-12-31 DR 1002 cycle end
            self.assertEqual(staged['previous_policy_sha256'], old_sha)
            self.assertIn(old_sha, staged['worker_config']['channel_tax_policy_history'])
            self.assertIn(old_sha, staged['erp_site_config']['commerce_channel_tax_policy_history'])
            self.assertEqual(staged['enabled_routes'], ['state_administered'])
            self.assertEqual(staged['disabled_routes'], ['home_rule_suts'])
            # Existing Johnstown accounting history and pinned rate ID are preserved intact!
            self.assertEqual(
                staged['worker_config']['channel_tax_policy']['co_gis']['authorities'][
                    'municipal:' + authority_id('Johnstown')]['tax_types']['Sales']['account_head'],
                'Johnstown Sales Tax Payable - DML',
            )

            # Catalog readiness passes on the compiled candidate!
            woo_export = {'4': dict(tax_status='taxable', tax_class=''),
                          '5': dict(tax_status='taxable', tax_class=''),
                          '6': dict(tax_status='taxable', tax_class='')}
            readiness_report = readiness.report(staged['checkout_config'], woo_export, verified_accounts)
            self.assertTrue(readiness_report['ready'], msg=readiness_report)

            # Milliken first-use verification with synthetic placeholder address (NO private customer data!).
            milliken_addr = dict(country='US', state='CO', postcode='80543', city='Milliken',
                                 address_1='1101 Broad St', address_2='')

            def milliken_provider(address, d, kind):
                if kind == 623:
                    return make_gis_response(address, d, kind, '03-0097', [
                        ('state', 'Colorado', 'Sales', 'exempt', '0.029'),
                        ('county', 'Weld', 'Sales', 'taxable', '0'),
                        ('municipal', 'Milliken', 'Sales', 'taxable', '0.025'),
                    ])
                return make_gis_response(address, d, kind, '03-0097', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Weld', 'Sales', 'taxable', '0'),
                    ('municipal', 'Milliken', 'Sales', 'taxable', '0.025'),
                ])

            # Pre-seed pinned legacy state rate '7' (2.9%); Milliken 2.5% is completely unseen!
            from rootedops_commerce.co_gis_policy import native_label
            co_label = native_label('state:' + authority_id('Colorado'), 'Colorado', 'Sales', '0.029')
            woo_table = SyntheticWooTaxTable(start_id=70)
            woo_table.register_pinned('7', co_label, '2.9')

            candidate_checkout = staged['checkout_config']
            candidate_policy = staged['worker_config']['channel_tax_policy']
            before_digest = policy_digest(candidate_policy)

            quoted = cart_rates(
                dict(address=milliken_addr, method='szbd-shipping-method:5', products=[4, 5]),
                candidate_checkout, day, milliken_provider,
            )
            # State uses pinned '7'; Milliken 0.025 is dynamic!
            self.assertIn('7', quoted['5'])
            self.assertEqual(len(quoted['4']), 1)
            self.assertEqual(len(quoted['5']), 2)
            self.assertTrue(next(iter(quoted['4'].values())).get('dynamic'))

            line_specs = [
                dict(product_id=4, sku='SYNTHETIC', quantity=1, subtotal='10.00', total='10.00'),
                dict(product_id=5, sku='KIT', quantity=1, subtotal='20.00', total='20.00'),
            ]
            # Verify BOTH admin Recalculate + COD cash order AND customer card checkout!
            for mode in ('card', 'cash'):
                order = build_woo_order(
                    base_order, woo_table, quoted, address=milliken_addr,
                    method='szbd-shipping-method:5', line_specs=line_specs,
                    day=day, order_id=7267 if mode == 'cash' else 7268,
                    created_via='admin' if mode == 'cash' else 'checkout',
                    tender='cash' if mode == 'cash' else None,
                    status='processing' if mode == 'cash' else 'pending',
                )
                proof = issue(json.dumps(order).encode(), candidate_checkout, SECRET, now, calculator=milliken_provider)
                self.assertEqual(policy_digest(candidate_policy), before_digest)
                self.assertEqual(proof['proof']['policy_sha256'], before_digest)
                native = {k: v for k, v in order.items() if k != 'tender'}
                if mode == 'cash':
                    settled = dict(native, status='processing', payment_method='cod', transaction_id='',
                                   date_paid_gmt=None, meta_data=[dict(key=META, value=json.dumps(proof))])
                    gateways, extra = {'cod': 'cash'}, dict(cash_receipt_pilot=True)
                else:
                    settled = dict(native, status='processing', payment_method='clover_payments',
                                   transaction_id='synthetic-clover-milliken', date_paid_gmt=day + 'T12:00:01',
                                   meta_data=[dict(key=META, value=json.dumps(proof))])
                    gateways, extra = {'clover_payments': 'clover'}, dict(clover_capture_pilot=True)
                _, identity = woo_source(json.dumps(settled).encode(), candidate_policy['site_key'], f'syn-{mode}')
                event = normalize_order(
                    settled, identity, candidate_checkout['mappings'], gateways,
                    reviewed_mapping=True, pilot_items={'FOOD', 'KIT', 'SUPP'},
                    channel_tax_policy=candidate_policy, production=True, **extra,
                )
                erp_draft, quote = compile_draft(event, draft)
                erp_taxes = validate_channel_evidence(
                    quote, event, erp_draft, candidate_policy, candidate_policy['item_classes'], checkout_key=SECRET,
                )
                self.assertEqual(erp_taxes, [dict(account_head='Colorado State Sales Tax Payable - DML', tax_amount='1.33')])
                muni_comp = next(c for c in quote['components'] if c['level'] == 'municipal')
                self.assertEqual(muni_comp['authority'], 'Milliken')
                self.assertEqual(muni_comp['jurisdiction_id'], 'cf0c34da20ca4a4318ea58cf424a1859')
                self.assertEqual(muni_comp['location_code'], '03-0097')
                self.assertEqual(muni_comp['administration_route'], 'state_administered')
                self.assertEqual(muni_comp['remittance_channel'], 'colorado_revenue_online')

            # Under initial Colorado Revenue Online rollout (home_rule_suts.enabled=False), self-collecting SUTS
            # home-rule municipalities (Windsor, Greeley) AND non-SUTS direct cities (Telluride) fail closed!
            for hr_city, loc_code in (('Windsor', '03-0121'), ('Greeley', '03-0057'), ('Telluride', '57-0001')):
                hr_addr = dict(country='US', state='CO', postcode='80550', city=hr_city,
                               address_1='100 Civic Plaza', address_2='')
                with self.assertRaises(OrderReview) as ctx:
                    cart_rates(
                        dict(address=hr_addr, method='flat_rate:17', products=[5]),
                        candidate_checkout, day,
                        lambda a, d, k, c=hr_city, lc=loc_code: make_gis_response(a, d, k, lc, [
                            ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                            ('municipal', c, 'Sales', 'taxable', '0.0395'),
                        ]),
                    )
                self.assertEqual((ctx.exception.code, ctx.exception.reason), ('colorado_gis_review', 'gis_remittance_unreviewed'))

            # 2. Independent standing-policy activation of home_rule_suts once SUTS enrollment is confirmed:
            #    Windsor now resolves dynamically via home_rule_suts without per-city config,
            #    while Telluride (home_rule_direct) STILL fails closed!
            suts_enabled = dyn_policy.enable_remittance_route(
                worker_config=staged['worker_config'],
                checkout_config=staged['checkout_config'],
                erp_site_config=staged['erp_site_config'],
                route='home_rule_suts',
                account='Colorado SUTS Home-Rule Tax Payable - DML',
                remittance_channel='colorado_suts_home_rule',
                verified_accounts=verified_accounts,
                review_reference='REV-SUTS-ENROLLMENT-COMPLETE',
                new_tax_policy_id='co-tax-policy-2026-12-suts-v1',
                new_routine_policy_id='routine-policy-2026-12-suts-v1',
                as_of=day,
            )
            self.assertEqual(suts_enabled['enabled_routes'], ['home_rule_suts', 'state_administered'])
            self.assertEqual(suts_enabled['disabled_routes'], [])
            windsor_addr = dict(country='US', state='CO', postcode='80550', city='Windsor',
                                address_1='301 Walnut St', address_2='')
            windsor_quoted = cart_rates(
                dict(address=windsor_addr, method='flat_rate:17', products=[5]),
                suts_enabled['checkout_config'], day,
                lambda a, d, k: make_gis_response(a, d, k, '03-0121', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Weld', 'Sales', 'taxable', '0'),
                    ('municipal', 'Windsor', 'Sales', 'taxable', '0.0395'),
                ]),
            )
            self.assertEqual(len(windsor_quoted['5']), 2)
            # Non-SUTS Telluride STILL fails closed even after home_rule_suts is enabled!
            with self.assertRaises(OrderReview) as ctx:
                cart_rates(
                    dict(address=dict(windsor_addr, city='Telluride', postcode='81435'), method='flat_rate:17', products=[5]),
                    suts_enabled['checkout_config'], day,
                    lambda a, d, k: make_gis_response(a, d, k, '57-0001', [
                        ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                        ('municipal', 'Telluride', 'Sales', 'taxable', '0.045'),
                    ]),
                )
            self.assertEqual((ctx.exception.code, ctx.exception.reason), ('colorado_gis_review', 'gis_remittance_unreviewed'))

            # 2. Repeatable semi-annual registry refresh (2027-01-01 DR 1002):
            #    Swaps ONLY administration_registry + policy IDs and archives prior dynamic policy automatically!
            registry_2027, _ = reg_cli.build_registry(
                dr_path, suts_path,
                dr1002_edition='2027-01-01', suts_as_of='2027-01-01',
                valid_from='2027-01-01', valid_through='2027-06-30',
            )
            # Advance parent policy windows to 2027-06-30 (simulated post-renewal active policy)
            w_2027 = deepcopy(staged['worker_config'])
            c_2027 = deepcopy(staged['checkout_config'])
            e_2027 = deepcopy(staged['erp_site_config'])
            for doc in (w_2027['channel_tax_policy'], c_2027['channel_tax_policy'], e_2027['commerce_channel_tax_policy']):
                doc['valid_through'] = '2027-06-30'
                doc['co_gis']['rule']['valid_through'] = '2027-06-30'
            for rdoc in (w_2027['routine_order_policy'], e_2027['commerce_routine_order']):
                rdoc['valid_through'] = '2027-06-30'

            refreshed = dyn_policy.prepare_coordinated_policy(
                worker_config=w_2027, checkout_config=c_2027, erp_site_config=e_2027,
                registry=registry_2027,
                new_tax_policy_id='co-tax-policy-2027-01-dynamic-v2',
                new_routine_policy_id='routine-policy-2027-01-dynamic-v2',
                as_of='2027-01-01',
                refresh_only=True,
            )
            self.assertEqual(refreshed['audit']['status'], 'ok')
            self.assertEqual(refreshed['registry_sha256'], registry_2027['registry_sha256'])
            self.assertIn(refreshed['previous_policy_sha256'], refreshed['worker_config']['channel_tax_policy_history'])
            self.assertEqual(refreshed['enabled_routes'], ['state_administered'])

    def test_cli_end_to_end_build_verify_crosswalk_prepare_and_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dr_path, suts_path = write_synthetic_official_sources(root)
            reg_out = root / 'co-admin-registry.json'
            rep_out = root / 'co-admin-report.json'
            self.assertEqual(reg_cli.main([
                'build', '--dr1002', str(dr_path), '--suts', str(suts_path),
                '--dr1002-edition', '2027-01-01', '--suts-as-of', '2027-01-01',
                '--valid-from', '2027-01-01', '--valid-through', '2027-06-30',
                '--output', str(reg_out), '--report-output', str(rep_out),
            ]), 0)
            self.assertEqual(reg_cli.main(['verify', '--registry', str(reg_out), '--as-of', '2027-01-01']), 0)
            probes_path = root / 'probes.json'
            probes_path.write_text(json.dumps([
                dict(location_code='03-0097', taxes=[
                    dict(level='state', id=authority_id('Colorado'), name='Colorado'),
                    dict(level='county', id=authority_id('Weld'), name='Weld'),
                    dict(level='municipal', id=authority_id('Milliken'), name='Milliken'),
                ], expected_routes={'Milliken': 'state_administered'}),
            ]), encoding='utf-8')
            self.assertEqual(reg_cli.main([
                'crosswalk-check', '--registry', str(reg_out), '--probes', str(probes_path), '--as-of', '2027-01-01',
            ]), 0)

            _, worker_cfg, checkout_cfg, erp_cfg, _ = legacy_participant_configs()
            for doc in (worker_cfg['channel_tax_policy'], checkout_cfg['channel_tax_policy'], erp_cfg['commerce_channel_tax_policy']):
                doc['valid_through'] = '2027-06-30'
                doc['co_gis']['rule']['valid_through'] = '2027-06-30'
            for rdoc in (worker_cfg['routine_order_policy'], erp_cfg['commerce_routine_order']):
                rdoc['valid_through'] = '2027-06-30'
            w_in, c_in, e_in, accts_in = (
                root / 'worker.json', root / 'checkout.json', root / 'erp.json', root / 'accounts.json'
            )
            w_in.write_text(json.dumps(worker_cfg), encoding='utf-8')
            c_in.write_text(json.dumps(checkout_cfg), encoding='utf-8')
            e_in.write_text(json.dumps(erp_cfg), encoding='utf-8')
            accts_in.write_text(json.dumps([
                'Colorado State Sales Tax Payable - DML',
                'Johnstown Sales Tax Payable - DML',
                'Colorado SUTS Home-Rule Tax Payable - DML',
            ]), encoding='utf-8')

            staged_dir = root / 'staged-v1'
            self.assertEqual(dyn_policy.main([
                'prepare',
                '--worker-config', str(w_in),
                '--checkout-config', str(c_in),
                '--erp-site-config', str(e_in),
                '--registry', str(reg_out),
                '--verified-erp-accounts', str(accts_in),
                '--review-reference', 'REV-CLI-342',
                '--state-administered-account', 'Colorado State Sales Tax Payable - DML',
                '--state-remittance-channel', 'colorado_revenue_online',
                '--new-tax-policy-id', 'co-tax-cli-2027-v1',
                '--new-routine-policy-id', 'routine-cli-2027-v1',
                '--as-of', '2027-01-01',
                '--output-dir', str(staged_dir),
            ]), 0)
            manifest = json.loads((staged_dir / 'preparation-manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['audit_status'], 'ok')
            self.assertEqual(manifest['enabled_routes'], ['state_administered'])
            self.assertEqual(manifest['disabled_routes'], ['home_rule_suts'])
            self.assertEqual(oct((staged_dir / 'commerce-order.json').stat().st_mode)[-3:], '600')

            # Refresh registry CLI on staged outputs
            refreshed_dir = root / 'staged-v2'
            self.assertEqual(dyn_policy.main([
                'refresh-registry',
                '--worker-config', str(staged_dir / 'commerce-order.json'),
                '--checkout-config', str(staged_dir / 'checkout-tax.json'),
                '--registry', str(reg_out),
                '--new-tax-policy-id', 'co-tax-cli-2027-v2',
                '--new-routine-policy-id', 'routine-cli-2027-v2',
                '--as-of', '2027-01-02',
                '--output-dir', str(refreshed_dir),
            ]), 0)
            manifest2 = json.loads((refreshed_dir / 'preparation-manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest2['audit_status'], 'ok')
            self.assertEqual(manifest2['previous_policy_sha256'], manifest['policy_sha256'])

            # Independent SUTS home-rule activation CLI (enable-route)
            suts_dir = root / 'staged-suts-v3'
            self.assertEqual(dyn_policy.main([
                'enable-route',
                '--worker-config', str(refreshed_dir / 'commerce-order.json'),
                '--checkout-config', str(refreshed_dir / 'checkout-tax.json'),
                '--route', 'home_rule_suts',
                '--account', 'Colorado SUTS Home-Rule Tax Payable - DML',
                '--remittance-channel', 'colorado_suts_home_rule',
                '--verified-erp-accounts', str(accts_in),
                '--review-reference', 'REV-SUTS-ENROLLMENT-2027',
                '--new-tax-policy-id', 'co-tax-cli-2027-suts-v3',
                '--new-routine-policy-id', 'routine-cli-2027-suts-v3',
                '--as-of', '2027-01-03',
                '--output-dir', str(suts_dir),
            ]), 0)
            manifest3 = json.loads((suts_dir / 'preparation-manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest3['audit_status'], 'ok')
            self.assertEqual(manifest3['enabled_routes'], ['home_rule_suts', 'state_administered'])
            self.assertEqual(manifest3['disabled_routes'], [])


if __name__ == '__main__':
    unittest.main()
