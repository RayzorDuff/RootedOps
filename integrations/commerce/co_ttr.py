"""Colorado DOR GIS single-address lookup via the documented TTR API."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
from urllib.request import ProxyHandler, Request, build_opener

from destination_jurisdiction import RefuseRedirect, address_identity, jurisdiction_key

ENDPOINT = 'https://api.ttr.services/v1/automation.rates.list'
TOKEN_ENV = 'COMMERCE_CO_TTR_API_TOKEN'
PROVIDER = 'co-ttr'
DATASET = 'co-ttr-current-v1'  # Our contract identifier, not a vendor dataset revision.
RESPONSE_LIMIT = 65536
PRODUCT_LABELS = {
    1: 'General Merchandise (Tangible Personal Property)',
    139: 'Sales of food for domestic home consumption',
    165: 'Handling, Crating, Packing, Preparation for Mailing or Delivery, and Similar Charges',
    166: 'Transportation, Shipping, Postage, and Similar Charges',
    235: 'Dietary Supplements',
    249: 'Food and food ingredients excluding alcoholic beverages and tobacco',
    623: 'Food for home consumption',
}
LEVELS = {'state': 'state', 'county': 'county', 'city': 'municipal',
          'municipal': 'municipal', 'municipality': 'municipal', 'district': 'special_district',
          'special district': 'special_district'}


def normalized(value):
    return ' '.join(re.sub(r'[,\.]', ' ', value.upper()).split())


def valid_token(token):
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9._~+/-]+={0,2}', token):
        raise ValueError('Configure the private Colorado GIS credential')
    return token


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate Colorado GIS response field')
    return result


def rate(value):
    if type(value) not in (Decimal, int) or not Decimal(value).is_finite() or not 0 <= value <= 1:
        raise ValueError('Invalid Colorado GIS fractional rate')
    return Decimal(value)


def request_address(address):
    street = ' '.join(filter(None, (address['address_1'], address['address_2'])))
    return f"{street} {address['city']}, CO {address['postcode']}"


def validate_address(address, returned):
    suffix = r'(?:-\d{4})?' if len(address['postcode']) == 5 else ''
    if not isinstance(returned, str) or not re.fullmatch(
            re.escape(normalized(request_address(address))) + suffix + r'(?: USA)?', normalized(returned)):
        raise ValueError('Colorado GIS did not echo the complete requested address')


class ClassificationUnavailable(ValueError):
    """Provider returned geographic rates, not a classification determination."""


def parse_response(raw, address, product_id):
    payload = json.loads(raw, parse_float=Decimal, parse_constant=Decimal,
                         object_pairs_hook=unique_object)
    if not isinstance(payload, dict):
        raise ValueError('Invalid Colorado GIS response')
    validate_address(address, payload.get('address'))
    code = payload.get('jurisdictionCode')
    label = payload.get('productService')
    rows = payload.get('salesTax')
    if label is None and isinstance(rows, list) and rows and all(
            isinstance(row, dict) and row.get('answer') == '' for row in rows):
        raise ClassificationUnavailable('Colorado GIS classification-specific determination unavailable')
    if (not isinstance(code, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,32}', code)
            or not isinstance(label, str) or normalized(label) != normalized(PRODUCT_LABELS[product_id])
            or not isinstance(rows, list) or not 1 <= len(rows) <= 32):
        raise ValueError('Incomplete Colorado GIS location or classification')
    taxes = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Invalid Colorado GIS tax row')
        name, kind, answer = row.get('jurisdiction'), row.get('type'), row.get('answer')
        if (not isinstance(name, str) or not 1 <= len(name) <= 128 or not name.isprintable()
                or not isinstance(kind, str) or kind.lower() not in LEVELS
                or answer not in ('taxable', 'exempt')):
            raise ValueError('Unsupported Colorado GIS jurisdiction or taxability')
        level = LEVELS[kind.lower()]
        if (level == 'state') != (normalized(name) == 'COLORADO'):
            raise ValueError('Unexpected state jurisdiction in Colorado GIS response')
        # TTR supplies a combined location code and display names, without individual row IDs.
        identifier = hashlib.sha256(normalized(name).encode()).hexdigest()[:32]
        tax_type = row.get('taxType')
        if tax_type not in ('Sales', 'Grocery'):
            raise ValueError('Unsupported Colorado GIS tax type')
        taxes.append(dict(level=level, id=identifier, name=name, answer=answer,
                          rate=rate(row.get('value')), tax_type=tax_type))
    jurisdiction_key([dict(level=row['level'], id=row['id']) for row in taxes])
    total = rate(payload.get('totalSalesTax'))
    if sum(row['rate'] for row in taxes if row['answer'] == 'taxable') != total:
        raise ValueError('Colorado GIS taxable rates do not reconcile')
    return dict(location_code=code, classification_id=product_id, total_rate=total, taxes=taxes,
                record_id='sha256:' + hashlib.sha256(raw).hexdigest())


class ColoradoGIS:
    def __init__(self, token, *, opener=None, today=None):
        self._token = valid_token(token)
        self._opener = opener or build_opener(ProxyHandler({}), RefuseRedirect)
        self._today = today or (lambda: datetime.now(timezone.utc).date().isoformat())

    def determine(self, destination, day, product_id):
        address, reference = address_identity(destination)
        if (day != self._today() or (address['country'], address['state']) != ('US', 'CO')
                or not re.fullmatch(r'\d{5}(?:-\d{4})?', address['postcode'])
                or type(product_id) is not int or product_id not in PRODUCT_LABELS
                or not all(value.isprintable() or value == '' for value in address.values())):
            raise ValueError('Colorado GIS requires an approved classification and a current Colorado address')
        request = Request(ENDPOINT, json.dumps(dict(address=request_address(address),
                                                   productServiceId=product_id)).encode(),
                          {'Content-Type': 'application/json', 'Accept': 'application/json',
                           'Authorization': 'Bearer ' + self._token}, method='POST')
        try:
            with self._opener.open(request, timeout=2) as response:
                raw = response.read(RESPONSE_LIMIT + 1)
            if len(raw) > RESPONSE_LIMIT:
                raise ValueError('Colorado GIS response exceeds limit')
            result = parse_response(raw, address, product_id)
        except ClassificationUnavailable:
            raise
        except (OSError, HTTPException, ArithmeticError, TypeError, ValueError):
            raise ValueError('Colorado GIS lookup unavailable or invalid') from None
        return dict(result, matched_address_ref=reference, effective_date=day)

    def lookup(self, destination, day):
        result = self.determine(destination, day, 1)
        return dict(match='exact', matched_address_ref=result['matched_address_ref'],
                    effective_date=day, provider=PROVIDER, dataset=DATASET, record_id=result['record_id'],
                    jurisdictions=[dict(level=row['level'], id=row['id']) for row in result['taxes']])


def read_private_token(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as file:
        mode = os.fstat(file.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError('Private regular GIS dotenv required')
        values = [line.partition('=')[2].strip() for line in file
                  if line.partition('=')[0].strip() == TOKEN_ENV]
    if len(values) != 1:
        raise ValueError('Exactly one Colorado GIS credential is required')
    return valid_token(values[0])


def main():
    parser = argparse.ArgumentParser(description='Inspect classification at a public Colorado address')
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--street', required=True, help='Public civic address only')
    parser.add_argument('--city', required=True)
    parser.add_argument('--zip', required=True)
    parser.add_argument('--classification', type=int, choices=PRODUCT_LABELS, default=166)
    args = parser.parse_args()
    try:
        provider = ColoradoGIS(read_private_token(args.env_file))
        result = provider.determine(dict(country='US', state='CO', address_1=args.street,
                                         city=args.city, postcode=args.zip),
                                    datetime.now(timezone.utc).date().isoformat(), args.classification)
    except ClassificationUnavailable:
        parser.exit(1, 'Colorado GIS classification-specific determination unavailable\n')
    except (OSError, ValueError):
        parser.exit(1, 'Colorado GIS probe unavailable or response failed validation\n')
    result.pop('matched_address_ref')
    print(json.dumps(result, default=str, indent=2))


if __name__ == '__main__':
    main()
