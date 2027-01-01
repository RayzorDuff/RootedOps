"""End-to-end acceptance tests for simplified upstream-driven Colorado dynamic tax resolution (#342).

Exercises isolated synthetic transactions verifying:
  1. Upstream GIS raw schema inspection and optional native upstream administration/SUTS fields
     (zero local cache required when upstream supplies administration metadata).
  2. Minimal, automatically refreshed source-derived CDOR metadata cache (DR 1002 + SUTS + Tax Memo),
     completely decoupled from `channel_tax_policy` (`policy_sha256`), with tamper-evident seal,
     freshness bounds, completeness minimums, CDOR anomaly handling, and automatic atomic reload.
  3. Effective-dated administration transitions (e.g. Gypsum 2026-12-31 home_rule_suts ->
     2027-01-01 state_administered; Sugar City 2027-01-01 new municipal tax) activating
     automatically without a policy edit, service restart, employee intervention or deployment.
  4. Strict 4-way separation of:
       - Previously unseen supported jurisdiction (HTTP 200 on first use, card & COD)
       - Authoritative provider determination failure (HTTP 503 `colorado_gis_review`)
       - Unresolved collection/registration scope or unmatched municipal identity
         (`tax_collection_scope_review` — never assuming unknown municipality is state-administered!)
       - Unconfigured/disabled remittance route (Stage 1 calculates tax cleanly; Stage 2 refuses
         acceptance with HTTP 422 `tax_remittance_readiness_review` + `tax_calculated: true`)
  5. ERPNext tax liability posting, jurisdiction-level reporting across shared liability accounts,
     and historical signed evidence / refund compatibility after rate changes and cache refreshes.
"""
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'erpnext/apps/rootedops_commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'tests'))

import channel_tax  # noqa: E402
from checkout_co_gis import calculate_quote_preview, cart_rates, determine  # noqa: E402
import checkout_tax  # noqa: E402
import co_admin_metadata as meta_mod  # noqa: E402
from co_ttr import ColoradoGIS, ColoradoGISError, PRODUCT_LABELS, inspect_raw_schema, parse_response  # noqa: E402
import commerce_co_dynamic_policy as dyn_policy  # noqa: E402
import commerce_policy_renewal as renewal  # noqa: E402
from destination_jurisdiction import address_identity, policy_digest  # noqa: E402
from orders import OrderReview, normalize_order, woo_source  # noqa: E402
from rootedops_commerce.co_gis_policy import (  # noqa: E402
    authority_id,
    calculate_authoritative_tax,
    effective_rule,
    validate_dynamic_config,
)
from rootedops_commerce.tax_contract import (  # noqa: E402
    summarize_jurisdiction_liabilities,
    validate_channel_evidence,
)
from test_commerce_checkout_tax import SECRET, TOKEN, fixtures  # noqa: E402
from test_commerce_dynamic_jurisdictions import (  # noqa: E402
    SyntheticWooTaxTable,
    build_woo_order,
    make_gis_response,
)

DAY_2026 = '2026-12-27'
NOW_2026 = int(datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc).timestamp())
DAY_2027 = '2027-01-01'
NOW_2027 = int(datetime(2027, 1, 1, 15, 0, tzinfo=timezone.utc).timestamp())


def wsgi_call(app, method, path, payload=None, *, token=TOKEN):
    body = json.dumps(payload).encode() if payload is not None else b''
    environ = {
        'REQUEST_METHOD': method,
        'PATH_INFO': path,
        'CONTENT_LENGTH': str(len(body)),
        'HTTP_AUTHORIZATION': 'Bearer ' + token,
        'wsgi.input': BytesIO(body),
    }
    captured = {}

    def respond(status, headers):
        captured['status'] = status
        captured['headers'] = headers

    raw = b''.join(app(environ, respond))
    return int(captured['status'].split()[0]), json.loads(raw)


def build_synthetic_statewide_cache(*, generated_at='2026-12-27T12:00:00Z', include_memo=True):
    """Build a realistic statewide-scale synthetic metadata cache meeting full completeness bounds."""
    dr_rows = [
        # Representative real Colorado municipalities (state-administered + SUTS home-rule + direct home-rule)
        {'municipality': 'Johnstown', 'location_code': '03-0075', 'administration': 'state_administered'},
        {'municipality': 'Milliken', 'location_code': '03-0097', 'administration': 'state_administered'},
        {'municipality': 'Eaton', 'location_code': '03-0036', 'administration': 'state_administered'},
        {'municipality': 'Berthoud', 'location_code': '06-0009', 'administration': 'state_administered'},
        {'municipality': 'Lyons', 'location_code': '07-0042', 'administration': 'state_administered'},
        {'municipality': 'Palisade', 'location_code': '08-0027', 'administration': 'state_administered'},
        {'municipality': 'Estes Park', 'location_code': '06-0027', 'administration': 'state_administered'},
        {'municipality': 'Canon City', 'location_code': '14-0008', 'administration': 'state_administered'},
        {'municipality': 'Windsor', 'location_code': '03-0121', 'administration': 'self_collecting'},
        {'municipality': 'Greeley', 'location_code': '03-0057', 'administration': 'self_collecting'},
        {'municipality': 'Boulder', 'location_code': '07-0003', 'administration': 'self_collecting'},
        {'municipality': 'Denver', 'location_code': '01-0001', 'administration': 'self_collecting'},
        {'municipality': 'Broomfield', 'location_code': '64-0001', 'administration': 'self_collecting'},
        {'municipality': 'Gypsum', 'location_code': '44-0026', 'administration': 'self_collecting'},
        {'municipality': 'Delta', 'location_code': '18-0001', 'administration': 'self_collecting'},
        {'municipality': 'Telluride', 'location_code': '57-0001', 'administration': 'self_collecting'},
        {'municipality': 'Mt. Crested Butte', 'location_code': '40-0006', 'administration': 'self_collecting'},
        {'municipality': 'Cherry Hills Village', 'location_code': '10-0010', 'administration': 'self_collecting'},
    ]
    for i in range(170):
        dr_rows.append({
            'municipality': f'Statutory Town {i:03d}',
            'location_code': f'90-{i:04d}',
            'administration': 'state_administered',
        })
    suts_rows = [
        {'jurisdiction': 'Windsor*', 'participating': 'yes'},
        {'jurisdiction': 'Greeley*', 'participating': 'yes'},
        {'jurisdiction': 'Boulder*', 'participating': 'yes'},
        {'jurisdiction': 'Denver*', 'participating': 'yes'},
        {'jurisdiction': 'Broomfield*', 'participating': 'yes'},
        {'jurisdiction': 'Gypsum*', 'participating': 'yes'},
        {'jurisdiction': 'Mt. Crested Butte*', 'participating': 'yes'},
        {'jurisdiction': 'Cherry Hills Village*', 'participating': 'yes'},
    ]
    for i in range(56):
        name = f'HomeRule SUTS City {i:03d}'
        dr_rows.append({'municipality': name, 'location_code': f'91-{i:04d}', 'administration': 'self_collecting'})
        suts_rows.append({'jurisdiction': f'{name}*', 'participating': 'yes'})

    memo_delta = None
    memo_raw = None
    if include_memo:
        memo_raw = b'synthetic-cdor-tax-memo-2027-01-01'
        memo_delta = {
            'subject': 'SUBJECT: LOCAL TAX CHANGES - EFFECTIVE - 01/01/2027',
            'effective_date': '2027-01-01',
            'record_count': 2,
            'to_state_administered': [{'name': 'Gypsum', 'canonical': 'GYPSUM', 'note': 'Gypsum (state collected)'}],
            'new_state_municipalities': [{'name': 'Sugar City', 'canonical': 'SUGAR CITY', 'note': 'Sugar City (new tax district)'}],
        }

    return meta_mod.build_metadata_cache(
        dr1002_raw=json.dumps(dr_rows, sort_keys=True).encode(),
        dr1002_rows=dr_rows,
        dr1002_url='https://tax.colorado.gov/sites/default/files/2026-10/Colorado_Jurisdiction_Codes_Rates_July-Dec2026.xlsx',
        dr1002_edition='2026-H2',
        suts_raw=json.dumps(suts_rows, sort_keys=True).encode(),
        suts_rows=suts_rows,
        suts_url='https://tax.colorado.gov/SUTS-Jurisdictions',
        valid_from='2026-07-01',
        valid_through='2026-12-31',
        generated_at=generated_at,
        tax_memo_raw=memo_raw,
        tax_memo_delta=memo_delta,
        tax_memo_url='https://tax.colorado.gov/sites/default/files/2026-12/Tax_Memo_12-3-26.docx',
        tax_memo_effective_date='2027-01-01' if include_memo else None,
        tax_memo_valid_through='2027-06-30' if include_memo else None,
    )


def build_decoupled_business_config(*, enable_home_rule_suts=False, metadata_mode='upstream_or_cache',
                                    max_cache_age_days=14, blocked=None,
                                    enable_state_freight=True, authorities=None):
    base_order, config, base_rule, draft = fixtures()
    policy = config['channel_tax_policy']
    policy.update(valid_from='2026-01-01', valid_through='2027-12-31', destinations={})
    policy['merchant_id'] = 'merchant-dml-syn'
    policy['item_classes'] = {'FOOD': 'grocery_food', 'KIT': 'cultivation_supply', 'SUPP': 'other_reviewed'}
    config['mappings'].update({
        '4': dict(erp_item_code='FOOD', sku='SYNTHETIC', ecommerce_id=12),
        '5': dict(erp_item_code='KIT', sku='KIT', ecommerce_id=13),
        '6': dict(erp_item_code='SUPP', sku='SUPP', ecommerce_id=14),
    })
    rule = {
        **base_rule,
        'valid_from': '2026-01-01',
        'valid_through': '2027-12-31',
        'rates': {},
        'classes': {},
        'shipping_methods': ['szbd-shipping-method:5', 'flat_rate:17', 'free_shipping:3', 'pickup_location:0'],
        'rounding': 'line',
        'retail_delivery_fee': dict(disposition='not_due', review_reference='CO-RDF-SYN-2026-2027'),
        'source_references': ['https://tax.colorado.gov/GIS-API'],
    }
    rule.pop('evidence_id', None)
    verified = {
        'Colorado State Sales Tax Payable - DML',
        'Johnstown Municipal Sales Tax Payable - DML',
        'Sales Tax Payable - DML',
    }
    dyn_section = dyn_policy.build_dynamic_section(
        review_reference='OPERATOR-STANDING-TAX-REVIEW-342',
        as_of=DAY_2026,
        verified_accounts=verified,
        state_administered_account='Colorado State Sales Tax Payable - DML',
        state_remittance_channel='colorado_revenue_online',
        enable_home_rule_suts=enable_home_rule_suts,
        home_rule_suts_account='Sales Tax Payable - DML' if enable_home_rule_suts else None,
        enable_state_administered_freight=enable_state_freight,
        freight_review_reference='CDOR-RULE-18-REVIEW' if enable_state_freight else None,
        blocked_jurisdictions=blocked,
        metadata_mode=metadata_mode,
        max_cache_age_days=max_cache_age_days,
    )
    policy['co_gis'] = dict(
        rule=rule,
        item_classifications={'FOOD': 623, 'KIT': 1, 'SUPP': 235},
        authorities=authorities or {},
        optional_freight=dict(
            methods=['szbd-shipping-method:5', 'flat_rate:17'],
            pickup_offer_reference='FREE-PICKUP-OFFER-SYN',
        ),
        dynamic_jurisdictions=dyn_section,
    )
    return base_order, config, draft


class UpstreamDrivenColoradoTaxTests(unittest.TestCase):
    def setUp(self):
        self._old_key = os.environ.get('COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY')
        os.environ['COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY'] = SECRET

    def tearDown(self):
        if self._old_key is None:
            os.environ.pop('COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY', None)
        else:
            os.environ['COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY'] = self._old_key

    def test_co_ttr_parses_optional_upstream_administration_and_inspects_raw_schema(self):
        address = dict(country='US', state='CO', city='Milliken', postcode='80543',
                       address_1='1101 Broad St', address_2='')
        raw_with_upstream = json.dumps({
            'address': '1101 Broad St, Milliken, CO 80543, USA',
            'jurisdictionCode': '03-0097',
            'productService': PRODUCT_LABELS[1],
            'effectiveDate': '2026-12-27',
            'totalSalesTax': 0.054,
            'salesTax': [
                {'jurisdiction': 'Colorado', 'type': 'state', 'answer': 'taxable', 'value': 0.029,
                 'taxType': 'Sales', 'selfCollected': False},
                {'jurisdiction': 'Weld', 'type': 'county', 'answer': 'taxable', 'value': 0,
                 'taxType': 'Sales', 'selfCollected': False},
                {'jurisdiction': 'Milliken', 'type': 'city', 'answer': 'taxable', 'value': 0.025,
                 'taxType': 'Sales', 'selfCollected': False},
            ],
        }).encode()
        parsed = parse_response(raw_with_upstream, address, 1)
        self.assertEqual(parsed['upstream_effective_date'], '2026-12-27')
        self.assertEqual(parsed['taxes'][2]['upstream_administration'], 'state_administered')

        schema = inspect_raw_schema(raw_with_upstream)
        self.assertIn('selfCollected', schema['observed_administration_fields'])
        self.assertIn('effectiveDate', schema['observed_effective_date_fields'])
        self.assertNotIn('1101 Broad St', json.dumps(schema))

        # Home-rule SUTS vs direct vs unknown SUTS flags
        raw_hr = json.dumps({
            'address': '1101 Broad St, Milliken, CO 80543, USA',
            'jurisdictionCode': '03-0121',
            'productService': PRODUCT_LABELS[1],
            'totalSalesTax': 0.0685,
            'salesTax': [
                {'jurisdiction': 'Colorado', 'type': 'state', 'answer': 'taxable', 'value': 0.029, 'taxType': 'Sales'},
                {'jurisdiction': 'Windsor', 'type': 'city', 'answer': 'taxable', 'value': 0.0395,
                 'taxType': 'Sales', 'selfCollected': True, 'sutsParticipating': True},
            ],
        }).encode()
        self.assertEqual(parse_response(raw_hr, address, 1)['taxes'][1]['upstream_administration'], 'home_rule_suts')

        raw_direct = json.loads(raw_hr)
        raw_direct['salesTax'][1]['sutsParticipating'] = False
        self.assertEqual(parse_response(json.dumps(raw_direct).encode(), address, 1)['taxes'][1]['upstream_administration'],
                         'home_rule_direct')

        # Malformed upstream administration type fails closed
        bad_raw = json.loads(raw_with_upstream)
        bad_raw['salesTax'][2]['selfCollected'] = 'maybe'
        with self.assertRaises(ColoradoGISError) as ctx:
            parse_response(json.dumps(bad_raw).encode(), address, 1)
        self.assertEqual(ctx.exception.reason, 'gis_invalid_tax_row')

        # End-to-end with mode='upstream_only' and ZERO local metadata cache!
        base_order, cfg, draft = build_decoupled_business_config(metadata_mode='upstream_only')
        transport = Mock()
        transport.open.return_value = BytesIO(raw_with_upstream)
        client = ColoradoGIS('synthetic-token', opener=transport, today=lambda: DAY_2026)

        def provider(addr, day, kind):
            transport.open.return_value = BytesIO(raw_with_upstream)
            return client.determine(addr, day, kind)

        quoted = cart_rates(dict(address=address, method='szbd-shipping-method:5', products=[5]),
                            cfg, DAY_2026, provider, admin_metadata=None)
        woo_table = SyntheticWooTaxTable()
        order = build_woo_order(base_order, woo_table, quoted, address=address, method='szbd-shipping-method:5',
                                line_specs=[dict(product_id=5, sku='KIT', quantity=1, subtotal='20.00', total='20.00')],
                                order_id=8001)
        order['date_created_gmt'] = f'{DAY_2026}T15:00:00'
        issued = checkout_tax.issue(json.dumps(order).encode(), cfg, SECRET, NOW_2026,
                                    calculator=provider, admin_metadata=None)
        self.assertEqual(issued['co_gis_admin']['source'], 'upstream_gis')
        order['meta_data'].append(dict(key=checkout_tax.META, value=json.dumps(issued)))
        paid = dict(order, status='processing', payment_method='clover_payments', transaction_id='clv-up-8001',
                    date_paid_gmt=f'{DAY_2026}T15:01:00', refunds=[])
        _, identity = woo_source(json.dumps(paid).encode(), cfg['channel_tax_policy']['site_key'], 'webhook')
        event = normalize_order(paid, identity, cfg['mappings'], {'clover_payments': 'clover'},
                                reviewed_mapping=True, inventory_required=False,
                                clover_capture_pilot=True, pilot_items={'FOOD', 'KIT', 'SUPP'})
        quote = channel_tax.woo_evidence(paid, event, cfg['channel_tax_policy'])
        erp_draft = deepcopy(draft)
        erp_draft['transaction_date'] = DAY_2026
        erp_draft['items'] = [dict(item_code='KIT', qty=1, rate='20.00')]
        liabilities = validate_channel_evidence(
            quote, event, erp_draft, cfg['channel_tax_policy'],
            cfg['channel_tax_policy']['item_classes'], checkout_key=SECRET,
        )
        self.assertEqual(liabilities, [dict(account_head='Colorado State Sales Tax Payable - DML', tax_amount='1.08')])

    def test_effective_dated_transitions_and_cache_reload_without_policy_edit_or_restart(self):
        base_order, cfg, draft = build_decoupled_business_config(enable_home_rule_suts=False)
        initial_policy_sha = policy_digest(cfg['channel_tax_policy'])
        # Business policy has ZERO embedded city registry!
        self.assertNotIn('administration_registry', cfg['channel_tax_policy']['co_gis']['dynamic_jurisdictions'])
        self.assertIn('administration_metadata', cfg['channel_tax_policy']['co_gis']['dynamic_jurisdictions'])

        with TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / 'co-admin-metadata.json'
            cache = build_synthetic_statewide_cache(generated_at='2026-12-27T12:00:00Z', include_memo=True)
            meta_mod.atomic_write_json(cache_path, cache)
            loader = meta_mod.AdminMetadataCache(cache_path)

            clock_now = [NOW_2026]
            gypsum_addr = dict(country='US', state='CO', postcode='81637', city='Gypsum',
                               address_1='50 Lundgren Blvd', address_2='')
            sugar_addr = dict(country='US', state='CO', postcode='81076', city='Sugar City',
                              address_1='100 Main St', address_2='')
            milliken_addr = dict(country='US', state='CO', postcode='80543', city='Milliken',
                                 address_1='1101 Broad St', address_2='')

            def provider(address, day, kind):
                city = address['city'].title()
                if city == 'Gypsum':
                    return make_gis_response(address, day, kind, '44-0026', [
                        ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                        ('county', 'Eagle', 'Sales', 'taxable', '0.015'),
                        ('municipal', 'Gypsum', 'Sales', 'taxable', '0.03'),
                    ])
                if city == 'Sugar City':
                    return make_gis_response(address, day, kind, '36-0008', [
                        ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                        ('county', 'Crowley', 'Sales', 'taxable', '0.02'),
                        ('municipal', 'Sugar City', 'Sales', 'taxable', '0.02'),
                    ])
                return make_gis_response(address, day, kind, '03-0097', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Weld', 'Sales', 'taxable', '0'),
                    ('municipal', 'Milliken', 'Sales', 'taxable', '0.025'),
                ])

            # Instantiate ONE WSGI app and NEVER restart or edit policy!
            app = checkout_tax.application(
                cfg, TOKEN, SECRET, calculator=provider, admin_metadata=loader, clock=lambda: clock_now[0],
            )

            # 1. /health exposes metadata cache freshness remotely without SSH
            st, health = wsgi_call(app, 'GET', '/health')
            self.assertEqual(st, 200)
            self.assertTrue(health['colorado_dynamic_jurisdictions'])
            self.assertEqual(health['colorado_admin_metadata']['status'], 'fresh')
            self.assertEqual(health['colorado_admin_metadata']['valid_through'], '2027-06-30')

            # 2. On 2026-12-27: Milliken resolves on first use; Gypsum fails closed with remittance readiness (422),
            #    NOT a generic GIS calculation failure!
            st, res = wsgi_call(app, 'POST', '/calculate',
                                {'address': milliken_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual(st, 200)
            self.assertEqual(res['policy_sha256'], initial_policy_sha)

            st, gyp_2026 = wsgi_call(app, 'POST', '/calculate',
                                     {'address': gypsum_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual(st, 422)
            self.assertEqual(gyp_2026['error'], 'tax_remittance_readiness_review')
            self.assertEqual(gyp_2026['reason'], 'remittance_route_disabled:home_rule_suts')
            self.assertEqual(gyp_2026['administration_route'], 'home_rule_suts')
            self.assertTrue(gyp_2026['tax_calculated'])

            # Stage 1 authoritative tax calculation STILL succeeds for Gypsum on 2026-12-27!
            _, gyp_ref = address_identity(gypsum_addr)
            preview = calculate_quote_preview(
                cfg['channel_tax_policy'], gypsum_addr, gyp_ref, DAY_2026,
                'szbd-shipping-method:5', ['KIT'], False, provider, admin_metadata=loader,
            )
            self.assertTrue(preview['tax_calculated'])
            self.assertEqual(preview['determination']['items']['KIT']['total_rate'], '0.074')
            self.assertFalse(preview['readiness']['ready'])
            self.assertEqual(preview['readiness']['error'], 'tax_remittance_readiness_review')

            # 3. Advance clock to 2027-01-01 (ZERO policy edit, ZERO restart, ZERO deployment):
            #    Gypsum automatically transitions to state_administered & Sugar City resolves automatically!
            clock_now[0] = NOW_2027
            for addr in (gypsum_addr, sugar_addr):
                st, res_2027 = wsgi_call(app, 'POST', '/calculate',
                                         {'address': addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
                self.assertEqual(st, 200, msg=f'Expected 200 on 2027-01-01 for {addr["city"]}, got {res_2027}')
                self.assertEqual(res_2027['policy_sha256'], initial_policy_sha)

            # Complete a COD order for Gypsum on 2027-01-01 through the SAME WSGI app
            woo_table = SyntheticWooTaxTable()
            st, gyp_rates = wsgi_call(app, 'POST', '/calculate',
                                      {'address': gypsum_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual(st, 200)
            cod_order = build_woo_order(
                base_order, woo_table, gyp_rates['rates'], address=gypsum_addr, method='szbd-shipping-method:5',
                line_specs=[dict(product_id=5, sku='KIT', quantity=1, subtotal='100.00', total='100.00')],
                order_id=8002,
            )
            cod_order['date_created_gmt'] = f'{DAY_2027}T15:00:00'
            cod_order.update(tender='cash', created_via='admin', status='processing')
            st, verified = wsgi_call(app, 'POST', '/verify', cod_order)
            self.assertEqual(st, 200)
            self.assertEqual(verified['proof']['version'], 2)
            self.assertEqual(verified['proof']['tender'], 'cash')
            self.assertEqual(verified['co_gis_admin']['classifications']['municipal:' + authority_id('Gypsum')]['route'],
                             'state_administered')

            # 4. Atomically refresh the cache file on disk with a newly added town (no restart, no policy change!)
            new_town_addr = dict(country='US', state='CO', postcode='80720', city='Akron New',
                                 address_1='10 Main St', address_2='')

            def new_town_provider(address, day, kind):
                return make_gis_response(address, day, kind, '27-0001', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('municipal', 'Akron New', 'Sales', 'taxable', '0.02'),
                ])

            # Before refresh: unmatched municipality fails closed with tax_collection_scope_review (422)
            app2 = checkout_tax.application(
                cfg, TOKEN, SECRET, calculator=new_town_provider, admin_metadata=loader, clock=lambda: clock_now[0],
            )
            st, before_ref = wsgi_call(app2, 'POST', '/calculate',
                                       {'address': new_town_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual(st, 422)
            self.assertEqual(before_ref['error'], 'tax_collection_scope_review')
            self.assertEqual(before_ref['reason'], 'municipality_administration_unmatched')

            # Refresh cache atomically on disk -> SAME app2 immediately resolves Akron New!
            refreshed = deepcopy(cache)
            refreshed['generated_at'] = '2027-01-01T12:00:00Z'
            refreshed['municipalities']['AKRON NEW'] = {
                'name': 'Akron New',
                'periods': [{'valid_from': '2027-01-01', 'valid_through': '2027-06-30', 'route': 'state_administered'}],
            }
            refreshed['cache_sha256'] = meta_mod.cache_seal(refreshed)
            meta_mod.atomic_write_json(cache_path, refreshed)

            st, after_ref = wsgi_call(app2, 'POST', '/calculate',
                                      {'address': new_town_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual(st, 200)
            self.assertEqual(after_ref['policy_sha256'], initial_policy_sha)

    def test_four_way_condition_separation_same_zip_special_districts_reporting_and_history(self):
        base_order, cfg, draft = build_decoupled_business_config(enable_home_rule_suts=False)
        cache = build_synthetic_statewide_cache(generated_at='2026-12-27T12:00:00Z', include_memo=True)

        # Two different jurisdiction combinations in the SAME ZIP code (80543):
        # A) Unincorporated Weld County (no municipality) vs B) Milliken + special district
        zip_unincorp = dict(country='US', state='CO', postcode='80543', city='Milliken',
                            address_1='100 County Rd 42', address_2='')
        zip_milliken = dict(country='US', state='CO', postcode='80543', city='Milliken',
                            address_1='1101 Broad St', address_2='')
        berthoud_fpd = dict(country='US', state='CO', postcode='80513', city='Berthoud',
                            address_1='807 Mountain Ave', address_2='')
        windsor_addr = dict(country='US', state='CO', postcode='80550', city='Windsor',
                            address_1='301 Walnut St', address_2='')
        telluride_addr = dict(country='US', state='CO', postcode='81435', city='Telluride',
                              address_1='113 W Columbia Ave', address_2='')
        unknown_addr = dict(country='US', state='CO', postcode='80599', city='Phantomville',
                            address_1='1 Ghost Way', address_2='')

        rate_version = [Decimal('0.025')]

        def provider(address, day, kind):
            street = address['address_1'].upper()
            city = address['city'].title()
            if street == '100 COUNTY RD 42':
                return make_gis_response(address, day, kind, '03-0000', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Weld', 'Sales', 'taxable', '0'),
                ])
            if city == 'Milliken':
                return make_gis_response(address, day, kind, '03-0097', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Weld', 'Sales', 'taxable', '0'),
                    ('municipal', 'Milliken', 'Sales', 'taxable', format(rate_version[0], 'f')),
                ])
            if city == 'Berthoud':
                return make_gis_response(address, day, kind, '06-0009', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Larimer', 'Sales', 'taxable', '0.0105'),
                    ('municipal', 'Berthoud', 'Sales', 'taxable', '0.04'),
                    ('special_district', 'Berthoud Fire Protection District', 'Sales', 'taxable', '0.01'),
                ])
            if city == 'Windsor':
                return make_gis_response(address, day, kind, '03-0121', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Weld', 'Sales', 'taxable', '0'),
                    ('municipal', 'Windsor', 'Sales', 'taxable', '0.0395'),
                ])
            if city == 'Telluride':
                return make_gis_response(address, day, kind, '57-0001', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'San Miguel', 'Sales', 'taxable', '0.01'),
                    ('municipal', 'Telluride', 'Sales', 'taxable', '0.045'),
                ])
            return make_gis_response(address, day, kind, '99-9999', [
                ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                ('municipal', 'Phantomville', 'Sales', 'taxable', '0.03'),
            ])

        woo_table = SyntheticWooTaxTable()
        quotes = []

        # 1. Previously unseen supported destinations (same ZIP different boundary + special district)
        for oid, addr, total_str in (
            (8101, zip_unincorp, '100.00'),
            (8102, zip_milliken, '100.00'),
            (8103, berthoud_fpd, '100.00'),
        ):
            quoted = cart_rates(dict(address=addr, method='szbd-shipping-method:5', products=[5]),
                                cfg, DAY_2026, provider, admin_metadata=cache)
            order = build_woo_order(base_order, woo_table, quoted, address=addr, method='szbd-shipping-method:5',
                                    line_specs=[dict(product_id=5, sku='KIT', quantity=1,
                                                     subtotal=total_str, total=total_str)],
                                    order_id=oid)
            order['date_created_gmt'] = f'{DAY_2026}T15:00:00'
            issued = checkout_tax.issue(json.dumps(order).encode(), cfg, SECRET, NOW_2026,
                                        calculator=provider, admin_metadata=cache)
            order['meta_data'].append(dict(key=checkout_tax.META, value=json.dumps(issued)))
            paid = dict(order, status='processing', payment_method='clover_payments', transaction_id=f'clv-{oid}',
                        date_paid_gmt=f'{DAY_2026}T15:01:00', refunds=[])
            _, identity = woo_source(json.dumps(paid).encode(), cfg['channel_tax_policy']['site_key'], 'webhook')
            event = normalize_order(paid, identity, cfg['mappings'], {'clover_payments': 'clover'},
                                    reviewed_mapping=True, inventory_required=False,
                                    clover_capture_pilot=True, pilot_items={'FOOD', 'KIT', 'SUPP'})
            quote = channel_tax.woo_evidence(paid, event, cfg['channel_tax_policy'])
            erp_draft = deepcopy(draft)
            erp_draft['transaction_date'] = DAY_2026
            erp_draft['items'] = [dict(item_code='KIT', qty=1, rate=total_str)]
            liabilities = validate_channel_evidence(
                quote, event, erp_draft, cfg['channel_tax_policy'],
                cfg['channel_tax_policy']['item_classes'], checkout_key=SECRET,
            )
            self.assertEqual(len(liabilities), 1)
            self.assertEqual(liabilities[0]['account_head'], 'Colorado State Sales Tax Payable - DML')
            quotes.append((quote, event, erp_draft))

        # Same ZIP produced distinct tax totals ($2.90 unincorporated vs $5.40 Milliken)
        self.assertEqual(quotes[0][0]['tax_total'], '2.90')
        self.assertEqual(quotes[1][0]['tax_total'], '5.40')
        self.assertEqual(quotes[2][0]['tax_total'], '8.95')

        # 2. ERPNext jurisdiction-level reporting reconciles shared liability account penny-for-penny
        report = summarize_jurisdiction_liabilities([q for q, _, _ in quotes],
                                                    start_date='2026-12-01', end_date='2026-12-31')
        self.assertEqual(report['order_count'], 3)
        self.assertEqual(report['totals_by_account'], {'Colorado State Sales Tax Payable - DML': '17.25'})
        self.assertEqual(report['totals_by_remittance_channel'], {'colorado_revenue_online': '17.25'})
        authorities_reported = {r['authority'] for r in report['rows']}
        self.assertEqual(authorities_reported,
                         {'Colorado', 'Milliken', 'Larimer', 'Berthoud', 'Berthoud Fire Protection District'})
        self.assertEqual(sum(Decimal(r['tax_amount']) for r in report['rows']), Decimal('17.25'))

        # 3. Historical evidence continues to validate cleanly AFTER a rate change AND a metadata cache refresh!
        rate_version[0] = Decimal('0.03')  # Milliken increases from 2.5% to 3.0%
        quoted_new = cart_rates(dict(address=zip_milliken, method='szbd-shipping-method:5', products=[5]),
                                cfg, DAY_2026, provider, admin_metadata=cache)
        self.assertEqual(sorted(Decimal(r['rate_percent']) for r in quoted_new['5'].values()),
                         [Decimal('2.9'), Decimal('3')])
        # Historical Milliken order 8102 STILL validates identically against ERPNext!
        hist_quote, hist_event, hist_draft = quotes[1]
        self.assertEqual(
            validate_channel_evidence(hist_quote, hist_event, hist_draft, cfg['channel_tax_policy'],
                                      cfg['channel_tax_policy']['item_classes'], checkout_key=SECRET),
            [dict(account_head='Colorado State Sales Tax Payable - DML', tax_amount='5.40')],
        )

        # 4. Distinct failure categories:
        #    (a) Provider outage -> colorado_gis_review (HTTP 503)
        app_outage = checkout_tax.application(
            cfg, TOKEN, SECRET,
            calculator=lambda a, d, k: (_ for _ in ()).throw(ColoradoGISError('timeout', reason='gis_timeout')),
            admin_metadata=cache, clock=lambda: NOW_2026,
        )
        st, body = wsgi_call(app_outage, 'POST', '/calculate',
                             {'address': zip_milliken, 'method': 'szbd-shipping-method:5', 'products': [5]})
        self.assertEqual((st, body['error'], body['reason']), (503, 'colorado_gis_review', 'gis_timeout'))

        #    (b) Unmatched unknown municipality -> tax_collection_scope_review (HTTP 422), NEVER defaults to state_administered!
        app_live = checkout_tax.application(
            cfg, TOKEN, SECRET, calculator=provider, admin_metadata=cache, clock=lambda: NOW_2026,
        )
        st, body = wsgi_call(app_live, 'POST', '/calculate',
                             {'address': unknown_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
        self.assertEqual((st, body['error'], body['reason']),
                         (422, 'tax_collection_scope_review', 'municipality_administration_unmatched'))

        #    (c) Stale metadata cache -> tax_collection_scope_review (HTTP 503 transient)
        stale_cache = build_synthetic_statewide_cache(generated_at='2026-11-01T12:00:00Z', include_memo=True)
        app_stale = checkout_tax.application(
            cfg, TOKEN, SECRET, calculator=provider, admin_metadata=stale_cache, clock=lambda: NOW_2026,
        )
        st, body = wsgi_call(app_stale, 'POST', '/calculate',
                             {'address': zip_milliken, 'method': 'szbd-shipping-method:5', 'products': [5]})
        self.assertEqual((st, body['error'], body['reason']),
                         (503, 'tax_collection_scope_review', 'administration_metadata_stale'))

        #    (d) Unapproved/disabled remittance route (Windsor SUTS disabled, Telluride direct) ->
        #        Stage 1 calculates exact tax, Stage 2 refuses with HTTP 422 tax_remittance_readiness_review!
        for addr, expected_reason, expected_route in (
            (windsor_addr, 'remittance_route_disabled:home_rule_suts', 'home_rule_suts'),
            (telluride_addr, 'remittance_route_unconfigured:home_rule_direct', 'home_rule_direct'),
        ):
            st, body = wsgi_call(app_live, 'POST', '/calculate',
                                 {'address': addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual(st, 422)
            self.assertEqual(body['error'], 'tax_remittance_readiness_review')
            self.assertEqual(body['reason'], expected_reason)
            self.assertEqual(body['administration_route'], expected_route)
            self.assertTrue(body['tax_calculated'])

        # 5. Activating home_rule_suts via standing business policy enables Windsor while Telluride STILL fails closed!
        _, suts_cfg, _ = build_decoupled_business_config(enable_home_rule_suts=True)
        app_suts = checkout_tax.application(
            suts_cfg, TOKEN, SECRET, calculator=provider, admin_metadata=cache, clock=lambda: NOW_2026,
        )
        st, body = wsgi_call(app_suts, 'POST', '/calculate',
                             {'address': windsor_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
        self.assertEqual(st, 200)
        st, body = wsgi_call(app_suts, 'POST', '/calculate',
                             {'address': telluride_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
        self.assertEqual((st, body['error'], body['reason']),
                         (422, 'tax_remittance_readiness_review', 'remittance_route_unconfigured:home_rule_direct'))

    def test_business_policy_cli_prepare_and_enable_route_without_statewide_registry(self):
        _, base_cfg, _ = build_decoupled_business_config()
        base_tax = deepcopy(base_cfg['channel_tax_policy'])
        base_tax['co_gis'].pop('dynamic_jurisdictions', None)
        # Reproduce migration of a real static, Johnstown-only policy.
        cohort = '|'.join(sorted([
            'state:' + authority_id('Colorado'),
            'county:' + authority_id('Weld'),
            'municipal:' + authority_id('Johnstown'),
        ]))
        base_tax['co_gis']['approved_jurisdiction_sets'] = [cohort]
        base_tax['policy_id'] = 'co-static-2026-v1'
        worker = dict(
            channel_tax_policy=deepcopy(base_tax),
            routine_order_policy=dict(
                enabled=True, version=1, policy_id='routine-2026-v1',
                tax_policy_id='co-static-2026-v1', valid_from='2026-01-01', valid_through='2027-12-31',
            ),
        )
        checkout = dict(channel_tax_policy=deepcopy(base_tax))
        erp = dict(
            commerce_channel_tax_policy=deepcopy(base_tax),
            commerce_routine_order=deepcopy(worker['routine_order_policy']),
        )
        verified = {'Colorado State Sales Tax Payable - DML', 'Sales Tax Payable - DML'}
        dyn = dyn_policy.build_dynamic_section(
            review_reference='REV-342',
            as_of=DAY_2026,
            verified_accounts=verified,
            state_administered_account='Colorado State Sales Tax Payable - DML',
        )
        staged = dyn_policy.prepare_coordinated_policy(
            worker_config=worker, checkout_config=checkout, erp_site_config=erp,
            dynamic_section=dyn, new_tax_policy_id='co-dyn-2026-v2',
            new_routine_policy_id='routine-2026-v2', as_of=DAY_2026,
        )
        self.assertEqual(staged['enabled_routes'], ['state_administered'])
        self.assertEqual(staged['disabled_routes'], ['home_rule_suts'])
        self.assertEqual(staged['audit']['status'], 'ok')
        self.assertNotIn('administration_registry',
                         staged['worker_config']['channel_tax_policy']['co_gis']['dynamic_jurisdictions'])

        # All current participants must lose the legacy cohort, while historical
        # policy content and its digest stay exact.
        for active in (staged['worker_config']['channel_tax_policy'],
                       staged['checkout_config']['channel_tax_policy'],
                       staged['erp_site_config']['commerce_channel_tax_policy']):
            self.assertNotIn('approved_jurisdiction_sets', active['co_gis'])
        previous = staged['previous_policy_sha256']
        self.assertEqual(staged['worker_config']['channel_tax_policy_history'][previous], base_tax)
        self.assertEqual(staged['erp_site_config']['commerce_channel_tax_policy_history'][previous], base_tax)
        self.assertEqual(dyn_policy.canonical_sha256(base_tax), previous)

        # A previously unseen destination must work on the actual migrated policy.
        migrated = deepcopy(base_cfg)
        migrated['channel_tax_policy'] = staged['worker_config']['channel_tax_policy']
        addr = dict(country='US', state='CO', postcode='80543', city='Milliken',
                    address_1='1101 Broad St', address_2='')
        def provider(address, day, kind):
            return make_gis_response(address, day, kind, '03-0097', [
                ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                ('county', 'Weld', 'Sales', 'taxable', '0'),
                ('municipal', 'Milliken', 'Sales', 'taxable', '0.025'),
            ])
        result = cart_rates(dict(address=addr, method='szbd-shipping-method:5', products=[5]),
                            migrated, DAY_2026, provider,
                            admin_metadata=build_synthetic_statewide_cache())
        self.assertTrue(result['5'])
        bad = deepcopy(staged['worker_config'])
        bad['channel_tax_policy']['co_gis']['approved_jurisdiction_sets'] = [cohort]
        bad_audit = renewal.audit_configs(bad, as_of=date.fromisoformat(DAY_2026))
        self.assertEqual(bad_audit['status'], 'failed')
        self.assertTrue(any(f['code'] == 'dynamic_co_legacy_cohort_conflict'
                            for f in bad_audit['failures']))

        # Enabling home_rule_suts preserves history & archives previous policy cleanly
        staged_suts = dyn_policy.enable_remittance_route(
            worker_config=staged['worker_config'],
            checkout_config=staged['checkout_config'],
            erp_site_config=staged['erp_site_config'],
            route='home_rule_suts',
            account='Sales Tax Payable - DML',
            remittance_channel='colorado_suts_home_rule',
            verified_accounts=verified,
            review_reference='SUTS-ENROLL-2027',
            new_tax_policy_id='co-dyn-2027-suts-v3',
            new_routine_policy_id='routine-2027-suts-v3',
            as_of=DAY_2026,
        )
        self.assertEqual(staged_suts['enabled_routes'], ['home_rule_suts', 'state_administered'])
        self.assertEqual(staged_suts['audit']['status'], 'ok')
        self.assertIn(staged['wp_policy_sha256'], staged_suts['worker_config']['channel_tax_policy_history'])

        # Verify example template file validates cleanly
        example = json.loads((ROOT / 'config' / 'commerce-co-dynamic-tax.example.json').read_text(encoding='utf-8'))
        parsed_example = validate_dynamic_config(example['co_gis']['dynamic_jurisdictions'], DAY_2026)
        self.assertEqual(parsed_example['admin_mode'], 'upstream_or_cache')
        self.assertEqual(parsed_example['default_by_level']['municipal'], 'unmatched')

    def test_metadata_cache_parsers_completeness_tamper_and_canonical_aliases(self):
        # Canonical alias/prefix/diacritic folding
        self.assertEqual(meta_mod.canonical_municipality_key('Cañon City'), 'CANON CITY')
        self.assertEqual(meta_mod.canonical_municipality_key('Town of Estes Park'), 'ESTES PARK')
        self.assertEqual(meta_mod.canonical_municipality_key('Mt. Crested Butte'),
                         meta_mod.canonical_municipality_key('Mount Crested Butte'))
        self.assertEqual(meta_mod.canonical_municipality_key('City and County of Denver'), 'DENVER')
        self.assertEqual(meta_mod.canonical_municipality_key('DeBeque'),
                         meta_mod.canonical_municipality_key('De Beque'))
        self.assertEqual(meta_mod.canonical_municipality_key('LaSalle'),
                         meta_mod.canonical_municipality_key('La Salle'))

        # Official URL discovery & window inference
        sample_index = (
            b'<a href="/sites/default/files/2026-10/Colorado_Jurisdiction_Codes_Rates_July-Dec2026.xlsx">H2</a>'
            b'<a href="/sites/default/files/2027-01/Colorado_Jurisdiction_Codes_Rates_Jan-June2027.xlsx">H1</a>'
        )
        best = meta_mod.discover_official_dr1002_url(sample_index)
        self.assertTrue(best.endswith('Colorado_Jurisdiction_Codes_Rates_Jan-June2027.xlsx'))
        self.assertEqual(meta_mod.infer_dr1002_window_from_url(best), ('2027-H1', '2027-01-01', '2027-06-30'))

        # SUTS HTML parsing handles combined city-counties, starred home-rule, and CDOR quirks
        suts_html = b"""<main><h2>Sales Tax</h2>
        <h3>Combined City &amp; County Jurisdictions</h3><h6>Denver</h6><h6>Broomfield</h6>
        <h3>Municipalities</h3><ul><li>Castle Pine *</li><li>Windsor*</li><li>Milliken</li></ul></main>"""
        parsed_suts = meta_mod.parse_suts_html_bytes(suts_html)
        by_name = {r['jurisdiction']: r for r in parsed_suts}
        self.assertIn('Denver*', by_name)
        self.assertIn('Castle Pines*', by_name)
        self.assertIn('Windsor*', by_name)
        self.assertIn('Milliken', by_name)

        # Completeness bounds & SUTS orphan detection fail closed
        with self.assertRaisesRegex(ValueError, 'Incomplete DR 1002'):
            meta_mod.build_metadata_cache(
                dr1002_raw=b'small', dr1002_rows=[{'municipality': 'Milliken', 'administration': 'state_administered'}],
                dr1002_url='https://tax.colorado.gov/DR1002', dr1002_edition='2026-H2',
                suts_raw=b'suts', suts_rows=[], suts_url=meta_mod.SUTS_URL,
                valid_from='2026-07-01', valid_through='2026-12-31',
            )
        with self.assertRaisesRegex(ValueError, 'missing from DR 1002'):
            meta_mod.build_metadata_cache(
                dr1002_raw=b'small', dr1002_rows=[{'municipality': 'Milliken', 'administration': 'state_administered'}],
                dr1002_url='https://tax.colorado.gov/DR1002', dr1002_edition='2026-H2',
                suts_raw=b'suts', suts_rows=[{'jurisdiction': 'Orphan HomeRule*', 'participating': 'yes'}],
                suts_url=meta_mod.SUTS_URL, valid_from='2026-07-01', valid_through='2026-12-31',
                enforce_minimums=False,
            )

        # Tampering with cache seal fails closed
        cache = build_synthetic_statewide_cache()
        tampered = deepcopy(cache)
        tampered['municipalities']['WINDSOR']['periods'][0]['route'] = 'state_administered'
        with self.assertRaisesRegex(ValueError, 'integrity seal mismatch'):
            meta_mod.validate_metadata_cache(tampered, day=DAY_2026)

        # Host allowlist refuses fetches outside https://tax.colorado.gov
        with self.assertRaisesRegex(ValueError, 'Refused fetch'):
            meta_mod._fetch_cdor_bytes('https://example.com/dr1002.xlsx')

    def test_operations_runbook_cli_guards(self):
        ops_doc = (ROOT / 'docs' / 'operations' / 'commerce.md').read_text(encoding='utf-8')
        self.assertIn('--confirm-policy-sha256', ops_doc)
        self.assertNotIn('--confirm-sha256', ops_doc)
        self.assertIn('enable-catalog', ops_doc)
        self.assertIn('--component tax-metadata', ops_doc)
        self.assertIn('RoTaxMeta0000001', ops_doc)
        self.assertIn('scripts/commerce_co_dynamic_policy.py prepare', ops_doc)
        self.assertNotIn('integrations/commerce/co_admin_metadata.py refresh', ops_doc)
        self.assertNotIn('config/co-tax-registry/', ops_doc)
        self.assertNotIn('commerce_co_admin_registry.py', ops_doc)


if __name__ == '__main__':
    unittest.main()
