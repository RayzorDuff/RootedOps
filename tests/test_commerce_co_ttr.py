from datetime import date
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))

from checkout_tax import configured_resolver
from co_ttr import (ClassificationUnavailable, ColoradoGIS, ColoradoGISError, DATASET, ENDPOINT, PRODUCT_LABELS,
                    PROVIDER, TOKEN_ENV, read_private_token)
from destination_jurisdiction import address_identity, attest, jurisdiction_key

DAY = date(2026, 12, 13).isoformat()
ADDRESS = dict(country='US', state='CO', city='Example', postcode='80000',
               address_1='17 Synthetic Way', address_2='Unit 2')
TOKEN = 'synthetic-secret'


def sample(product=166):
    return dict(address='17 Synthetic Way, Unit 2 Example, CO 80000-1234',
                jurisdictionCode='00-0000', productService=PRODUCT_LABELS[product],
                totalSalesTax=0.041,
                salesTax=[
                    dict(jurisdiction='Colorado', type='state', answer='exempt', value=0.029, taxType='Sales'),
                    dict(jurisdiction='Example City', type='city', answer='taxable', value=0.04, taxType='Sales'),
                    dict(jurisdiction='Example District', type='district', answer='taxable', value=0.001, taxType='Sales'),
                ])


class ColoradoGISTest(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.client = ColoradoGIS(TOKEN, opener=self.transport, today=lambda: DAY)

    def respond(self, payload):
        self.transport.open.return_value = BytesIO(json.dumps(payload).encode())

    def test_freight_query_and_exact_decimal_result(self):
        self.respond(sample())
        result = self.client.determine(ADDRESS, DAY, 166)
        request = self.transport.open.call_args.args[0]
        self.assertIsInstance(request, Request)
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.full_url, ENDPOINT)
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + TOKEN)
        self.assertEqual(json.loads(request.data),
                         dict(address='17 SYNTHETIC WAY UNIT 2 EXAMPLE, CO 80000', productServiceId=166))
        self.assertEqual(result['total_rate'], Decimal('0.041'))
        self.assertEqual(result['taxes'][0]['rate'], Decimal('0.029'))
        self.assertEqual(result['taxes'][0]['answer'], 'exempt')
        self.assertEqual(result['matched_address_ref'], address_identity(ADDRESS)[1])

    def test_observed_us_suffix_and_grocery_tax_type(self):
        address = dict(country='US', state='CO', city='Greeley', postcode='80631',
                       address_1='1200 11th Ave')
        payload = dict(address='1200 11th Ave, Greeley, CO 80631, USA',
                       jurisdictionCode='03-0057', productService=PRODUCT_LABELS[623],
                       totalSalesTax=0.0346, salesTax=[
                           dict(jurisdiction='Colorado', type='state', answer='exempt',
                                value=0.029, taxType='Sales'),
                           dict(jurisdiction='Weld', type='county', answer='taxable',
                                value=0, taxType='Sales'),
                           dict(jurisdiction='Greeley', type='city', answer='taxable',
                                value=0.0346, taxType='Grocery'),
                       ])
        self.respond(payload)
        result = self.client.determine(address, DAY, 623)
        self.assertEqual(result['total_rate'], Decimal('0.0346'))
        self.assertEqual(result['taxes'][2]['tax_type'], 'Grocery')
        self.assertEqual(result['taxes'][0]['answer'], 'exempt')
        for wrong in ('1201 11th Ave, Greeley, CO 80631, USA',
                      '1200 11th Ave, Greeley, CO 80632, USA',
                      '1200 11th Ave, Greeley, CO 80631, Canada'):
            self.respond(dict(payload, address=wrong))
            with self.assertRaises(ValueError):
                self.client.determine(address, DAY, 623)

    def test_geographic_fallback_never_becomes_freight_taxability(self):
        payload = sample()
        del payload['productService']
        for row in payload['salesTax']:
            row['answer'] = ''
        payload['totalSalesTax'] = 0.07
        self.respond(payload)
        with self.assertRaises(ClassificationUnavailable):
            self.client.determine(ADDRESS, DAY, 166)

    def test_classification_one_resolves_and_signs_existing_profile(self):
        self.respond(sample(product=1))
        resolution = self.client.lookup(ADDRESS, DAY)
        self.respond(sample(product=1))
        profile = jurisdiction_key(resolution['jurisdictions'])
        policy = dict(version=2, policy_id='fixture', site_key='synthetic.invalid',
                      address_resolution=dict(enabled=True, provider=PROVIDER, datasets=[DATASET],
                                              profiles={profile: dict(country='US', state='CO')}))
        proof = attest(ADDRESS, DAY, policy, self.client.lookup, 'k' * 32)
        self.assertEqual(proof['packet']['profile'], profile)
        self.assertEqual(proof['packet']['provider'], PROVIDER)
        self.assertNotIn('SYNTHETIC WAY', json.dumps(proof))

    def test_invalid_response_blocks_for_each_dependency(self):
        for change in (dict(address='17 Synthetic Way Unit 3 Example CO 80000'),
                       dict(address='17 Synthetic Way Unit 2 Example CO 800001'),
                       dict(productService=PRODUCT_LABELS[165]),
                       dict(totalSalesTax=0.07), dict(totalSalesTax=float('nan')),
                       dict(salesTax=[dict(jurisdiction='Colorado', type='state',
                                           answer='conditional', value=0.029)]),
                       dict(salesTax=[dict(jurisdiction='Colorado', type='unknown',
                                           answer='taxable', value=0.029)])):
            with self.subTest(change=change):
                self.respond(dict(sample(), **change))
                with self.assertRaisesRegex(ValueError, 'unavailable or invalid'):
                    self.client.determine(ADDRESS, DAY, 166)

    def test_no_lookup_for_historical_out_of_state_or_unreviewed_class(self):
        for address, day, product in ((ADDRESS, '2026-12-12', 166),
                                      (dict(ADDRESS, state='WY'), DAY, 166),
                                      (ADDRESS, DAY, 888), (ADDRESS, DAY, True)):
            with self.assertRaises(ValueError):
                self.client.determine(address, day, product)
        self.transport.open.assert_not_called()

    def test_timeout_http_and_excess_response(self):
        for error in (TimeoutError(TOKEN), HTTPError(ENDPOINT, 403, TOKEN, None, None)):
            self.transport.open.side_effect = error
            with self.assertRaises(ValueError) as result:
                self.client.determine(ADDRESS, DAY, 166)
            self.assertNotIn(TOKEN, str(result.exception))
        self.transport.open.side_effect = None
        self.transport.open.return_value = BytesIO(b'x' * 65537)
        with self.assertRaises(ValueError):
            self.client.determine(ADDRESS, DAY, 166)

    def test_private_env_mode_duplicates_and_independent_resolver_configuration(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'test.env'
            path.write_text(TOKEN_ENV + '=' + TOKEN + '\n')
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                read_private_token(path)
            path.chmod(0o600)
            self.assertEqual(read_private_token(path), TOKEN)
            path.write_text(path.read_text() * 2)
            with self.assertRaises(ValueError):
                read_private_token(path)
        settings = dict(co_ttr_resolver=True, channel_tax_policy=dict(address_resolution=dict(
            enabled=True, provider=PROVIDER, datasets=[DATASET])))
        environment = {TOKEN_ENV: TOKEN, 'COMMERCE_JURISDICTION_EVIDENCE_KEY': 'k' * 32}
        self.assertTrue(callable(configured_resolver(settings, environment)))
        with self.assertRaises(ValueError):
            configured_resolver(settings, {})
        with self.assertRaises(ValueError):
            configured_resolver(dict(settings, resolver_broker_url='https://synthetic.invalid/'), environment)

    def test_usps_street_suffix_and_directional_normalization_preserves_exact_validation(self):
        address = dict(country='US', state='CO', city='Johnstown', postcode='80534',
                       address_1='450 South Parish Drive', address_2='Suite 4')
        payload = dict(address='450 S Parish Dr, Ste 4, Johnstown, CO 80534, USA',
                       jurisdictionCode='03-0075', productService=PRODUCT_LABELS[1],
                       totalSalesTax=0.064, salesTax=[
                           dict(jurisdiction='Colorado', type='state', answer='taxable',
                                value=0.029, taxType='Sales'),
                           dict(jurisdiction='Weld', type='county', answer='taxable',
                                value=0, taxType='Sales'),
                           dict(jurisdiction='Johnstown', type='city', answer='taxable',
                                value=0.035, taxType='Sales'),
                       ])
        self.respond(payload)
        result = self.client.determine(address, DAY, 1)
        self.assertEqual(result['location_code'], '03-0075')
        self.assertEqual(result['total_rate'], Decimal('0.064'))

        # Non-equivalent suffix, civic number, stem, unit, city, or ZIP5 MUST still fail closed
        for bad in (
            '450 S Parish Ln, Ste 4, Johnstown, CO 80534, USA',
            '451 S Parish Dr, Ste 4, Johnstown, CO 80534, USA',
            '450 S Other Dr, Ste 4, Johnstown, CO 80534, USA',
            '450 S Parish Dr, Ste 5, Johnstown, CO 80534, USA',
            '450 S Parish Dr, Ste 4, Loveland, CO 80534, USA',
            '450 S Parish Dr, Ste 4, Johnstown, CO 80535, USA',
        ):
            with self.subTest(bad=bad):
                self.respond(dict(payload, address=bad))
                with self.assertRaises(ValueError):
                    self.client.determine(address, DAY, 1)

    def test_shared_bounded_pacing_and_single_401_burst_retry(self):
        now = [1000.0]
        sleeps = []

        def fake_clock():
            return now[0]

        def fake_sleep(seconds):
            sleeps.append(round(seconds, 3))
            now[0] += seconds

        with TemporaryDirectory() as directory:
            pace_file = Path(directory) / 'co-ttr.lock'
            t1 = Mock()
            t1.open.return_value = BytesIO(json.dumps(sample(product=1)).encode())
            t2 = Mock()
            t2.open.side_effect = [
                HTTPError(ENDPOINT, 401, TOKEN, None, None),
                BytesIO(json.dumps(sample(product=623)).encode()),
            ]
            c1 = ColoradoGIS(TOKEN, opener=t1, today=lambda: DAY, pace_path=pace_file,
                             min_interval=1.6, retry_delay=2.2, clock=fake_clock, sleep=fake_sleep)
            c2 = ColoradoGIS(TOKEN, opener=t2, today=lambda: DAY, pace_path=pace_file,
                             min_interval=1.6, retry_delay=2.2, clock=fake_clock, sleep=fake_sleep)

            r1 = c1.determine(ADDRESS, DAY, 1)
            self.assertEqual(r1['classification_id'], 1)
            # Second independent client sharing pace_file must wait min_interval (1.6s), then on 401 wait retry_delay (2.2s)
            r2 = c2.determine(ADDRESS, DAY, 623)
            self.assertEqual(r2['classification_id'], 623)
            self.assertEqual(sleeps, [1.6, 2.2])
            self.assertEqual(t2.open.call_count, 2)

            # Persistent 401 fails closed after single bounded retry without leaking token
            t3 = Mock()
            t3.open.side_effect = [
                HTTPError(ENDPOINT, 401, TOKEN, None, None),
                HTTPError(ENDPOINT, 401, TOKEN, None, None),
            ]
            c3 = ColoradoGIS(TOKEN, opener=t3, today=lambda: DAY, pace_path=pace_file,
                             min_interval=1.6, retry_delay=2.2, clock=fake_clock, sleep=fake_sleep)
            with self.assertRaises(ValueError) as exc:
                c3.determine(ADDRESS, DAY, 1)
            self.assertNotIn(TOKEN, str(exc.exception))
            self.assertEqual(t3.open.call_count, 2)

    def test_sanitized_bounded_diagnostic_reason_codes_without_secret_or_pii_leakage(self):
        cases = [
            ('http_401', HTTPError(ENDPOINT, 401, TOKEN, None, None), 'gis_http_401'),
            ('http_403', HTTPError(ENDPOINT, 403, TOKEN, None, None), 'gis_http_403'),
            ('http_429', HTTPError(ENDPOINT, 429, TOKEN, None, None), 'gis_http_429'),
            ('http_502', HTTPError(ENDPOINT, 502, TOKEN, None, None), 'gis_http_5xx'),
            ('timeout', TimeoutError(TOKEN + ' 17 Synthetic Way'), 'gis_timeout'),
            ('oversized', BytesIO(b'x' * 65537), 'gis_response_too_large'),
            ('bad_json', BytesIO(b'{not-json'), 'gis_json_invalid'),
            ('address_mismatch', BytesIO(json.dumps(dict(sample(), address='99 Wrong St Example, CO 80000')).encode()),
             'gis_address_mismatch'),
            ('class_unavail', BytesIO(json.dumps(dict(
                address='17 Synthetic Way, Unit 2 Example, CO 80000-1234', jurisdictionCode='00-0000',
                totalSalesTax=0.07, salesTax=[dict(jurisdiction='Colorado', type='state', answer='', value=0.029, taxType='Sales')],
            )).encode()), 'gis_classification_unavailable'),
            ('bad_row', BytesIO(json.dumps(dict(sample(), salesTax=[
                dict(jurisdiction='Colorado', type='unknown', answer='taxable', value=0.029)])).encode()),
             'gis_invalid_tax_row'),
            ('total_mismatch', BytesIO(json.dumps(dict(sample(), totalSalesTax=0.99)).encode()), 'gis_total_mismatch'),
        ]
        for label, response, expected_reason in cases:
            with self.subTest(case=label):
                transport = Mock()
                if isinstance(response, BaseException):
                    transport.open.side_effect = response
                else:
                    transport.open.return_value = response
                client = ColoradoGIS(TOKEN, opener=transport, today=lambda: DAY, retry_delay=0.0)
                with self.assertRaises(ColoradoGISError) as ctx:
                    client.determine(ADDRESS, DAY, 166)
                self.assertEqual(ctx.exception.reason, expected_reason)
                self.assertNotIn(TOKEN, str(ctx.exception))
                self.assertNotIn('Synthetic Way', str(ctx.exception))
                self.assertNotIn(TOKEN, ctx.exception.reason)
