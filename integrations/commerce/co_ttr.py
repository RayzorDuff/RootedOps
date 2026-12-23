"""Colorado DOR GIS single-address lookup via the documented TTR API."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
import fcntl
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from destination_jurisdiction import RefuseRedirect, address_identity, jurisdiction_key

ENDPOINT = 'https://api.ttr.services/v1/automation.rates.list'
TOKEN_ENV = 'COMMERCE_CO_TTR_API_TOKEN'
PACE_PATH_ENV = 'COMMERCE_CO_TTR_PACE_PATH'
MIN_INTERVAL_ENV = 'COMMERCE_CO_TTR_MIN_INTERVAL_SECONDS'
DEFAULT_PACE_PATH = Path('/tmp/rootedops-co-ttr-pace.lock')
DEFAULT_MIN_INTERVAL = 1.6
DEFAULT_RETRY_DELAY = 2.2
MAX_BOUNDED_DELAY = 5.0
PROVIDER = 'co-ttr'
DATASET = 'co-ttr-current-v1'  # Our contract identifier, not a vendor dataset revision.
RESPONSE_LIMIT = 65536
USPS_STREET_EQUIVALENTS = {
    # Standard USPS Pub 28 street suffixes
    'ALLEY': 'ALY', 'AVENUE': 'AVE', 'BOULEVARD': 'BLVD', 'BYPASS': 'BYP',
    'CAUSEWAY': 'CSWY', 'CENTER': 'CTR', 'CIRCLE': 'CIR', 'COURT': 'CT',
    'COURTS': 'CTS', 'COVE': 'CV', 'CREEK': 'CRK', 'CRESCENT': 'CRES',
    'CROSSING': 'XING', 'DRIVE': 'DR', 'DRIVES': 'DRS', 'ESTATE': 'EST',
    'EXPRESSWAY': 'EXPY', 'EXTENSION': 'EXT', 'FREEWAY': 'FWY', 'GARDEN': 'GDN',
    'GATEWAY': 'GTWY', 'GLEN': 'GLN', 'GREEN': 'GRN', 'GROVE': 'GRV',
    'HARBOR': 'HBR', 'HEIGHTS': 'HTS', 'HIGHWAY': 'HWY', 'HILL': 'HL',
    'HOLLOW': 'HOLW', 'JUNCTION': 'JCT', 'KNOLL': 'KNL', 'LANDING': 'LNDG',
    'LANE': 'LN', 'LOOP': 'LOOP', 'MANOR': 'MNR', 'MEADOW': 'MDW',
    'MEADOWS': 'MDWS', 'MOUNT': 'MT', 'MOUNTAIN': 'MTN', 'ORCHARD': 'ORCH',
    'OVERPASS': 'OPAS', 'PARK': 'PARK', 'PARKWAY': 'PKWY', 'PASS': 'PASS',
    'PATH': 'PATH', 'PIKE': 'PIKE', 'PLACE': 'PL', 'PLAZA': 'PLZ',
    'POINT': 'PT', 'POINTE': 'PT', 'RIDGE': 'RDG', 'RIVER': 'RIV',
    'ROAD': 'RD', 'ROADS': 'RDS', 'ROUTE': 'RTE', 'ROW': 'ROW', 'RUN': 'RUN',
    'SHOAL': 'SHL', 'SHORE': 'SHR', 'SPRING': 'SPG', 'SPRINGS': 'SPGS',
    'SQUARE': 'SQ', 'STATION': 'STA', 'STREET': 'ST', 'STREETS': 'STS',
    'SUMMIT': 'SMT', 'TERRACE': 'TER', 'TRACE': 'TRCE', 'TRACK': 'TRAK',
    'TRAIL': 'TRL', 'TURNPIKE': 'TPKE', 'VALLEY': 'VLY', 'VIEW': 'VW',
    'VILLAGE': 'VLG', 'VISTA': 'VIS', 'WALK': 'WALK', 'WAY': 'WAY',
    # Standard USPS directional words
    'NORTH': 'N', 'SOUTH': 'S', 'EAST': 'E', 'WEST': 'W',
    'NORTHEAST': 'NE', 'NORTHWEST': 'NW', 'SOUTHEAST': 'SE', 'SOUTHWEST': 'SW',
    # Standard USPS secondary unit designators
    'APARTMENT': 'APT', 'BUILDING': 'BLDG', 'DEPARTMENT': 'DEPT',
    'FLOOR': 'FL', 'ROOM': 'RM', 'SPACE': 'SPC', 'SUITE': 'STE', 'UNIT': 'UNIT',
}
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


def canonical_street_tokens(street):
    tokens = normalized(street).split()
    if not tokens:
        return ()
    # Keep the leading civic number verbatim; normalize only USPS suffix/directional/unit equivalents.
    return (tokens[0],) + tuple(USPS_STREET_EQUIVALENTS.get(tok, tok) for tok in tokens[1:])


def validate_address(address, returned):
    if not isinstance(returned, str):
        raise ValueError('Colorado GIS did not echo the complete requested address')
    norm_returned = normalized(returned)
    zip_pattern = re.escape(normalized(address['postcode'])) + (r'(?:-\d{4})?' if len(address['postcode']) == 5 else '')
    tail_pattern = r'\s+' + re.escape(normalized(address['city'])) + r'\s+CO\s+' + zip_pattern + r'(?:\s+USA)?$'
    match = re.search(tail_pattern, norm_returned)
    if not match:
        raise ValueError('Colorado GIS did not echo the complete requested address')
    returned_street = norm_returned[:match.start()]
    requested_street = ' '.join(filter(None, (address['address_1'], address['address_2'])))
    if canonical_street_tokens(returned_street) != canonical_street_tokens(requested_street):
        raise ValueError('Colorado GIS did not echo the complete requested address')


class ColoradoGISError(ValueError):
    """Sanitized Colorado GIS failure carrying a bounded diagnostic reason code."""

    def __init__(self, message, *, reason='gis_invalid_response'):
        super().__init__(message)
        self.reason = reason


class ClassificationUnavailable(ColoradoGISError):
    """Provider returned geographic rates, not a classification determination."""

    def __init__(self, message):
        super().__init__(message, reason='gis_classification_unavailable')


def parse_response(raw, address, product_id):
    try:
        payload = json.loads(raw, parse_float=Decimal, parse_constant=Decimal,
                             object_pairs_hook=unique_object)
    except ValueError as err:
        raise ColoradoGISError('Invalid Colorado GIS response', reason='gis_json_invalid') from err
    if not isinstance(payload, dict):
        raise ColoradoGISError('Invalid Colorado GIS response', reason='gis_json_invalid')
    try:
        validate_address(address, payload.get('address'))
    except ValueError as err:
        raise ColoradoGISError('Colorado GIS did not echo the complete requested address',
                               reason='gis_address_mismatch') from err
    code = payload.get('jurisdictionCode')
    label = payload.get('productService')
    rows = payload.get('salesTax')
    if label is None and isinstance(rows, list) and rows and all(
            isinstance(row, dict) and row.get('answer') == '' for row in rows):
        raise ClassificationUnavailable('Colorado GIS classification-specific determination unavailable')
    if (not isinstance(code, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,32}', code)
            or not isinstance(label, str) or normalized(label) != normalized(PRODUCT_LABELS[product_id])
            or not isinstance(rows, list) or not 1 <= len(rows) <= 32):
        raise ColoradoGISError('Incomplete Colorado GIS location or classification',
                               reason='gis_incomplete_payload')
    taxes = []
    for row in rows:
        if not isinstance(row, dict):
            raise ColoradoGISError('Invalid Colorado GIS tax row', reason='gis_invalid_tax_row')
        name, kind, answer = row.get('jurisdiction'), row.get('type'), row.get('answer')
        if (not isinstance(name, str) or not 1 <= len(name) <= 128 or not name.isprintable()
                or not isinstance(kind, str) or kind.lower() not in LEVELS
                or answer not in ('taxable', 'exempt')):
            raise ColoradoGISError('Unsupported Colorado GIS jurisdiction or taxability',
                                   reason='gis_invalid_tax_row')
        level = LEVELS[kind.lower()]
        if (level == 'state') != (normalized(name) == 'COLORADO'):
            raise ColoradoGISError('Unexpected state jurisdiction in Colorado GIS response',
                                   reason='gis_invalid_tax_row')
        # TTR supplies a combined location code and display names, without individual row IDs.
        identifier = hashlib.sha256(normalized(name).encode()).hexdigest()[:32]
        tax_type = row.get('taxType')
        if tax_type not in ('Sales', 'Grocery'):
            raise ColoradoGISError('Unsupported Colorado GIS tax type', reason='gis_invalid_tax_row')
        try:
            row_rate = rate(row.get('value'))
        except ValueError as err:
            raise ColoradoGISError('Invalid Colorado GIS fractional rate',
                                   reason='gis_invalid_tax_row') from err
        taxes.append(dict(level=level, id=identifier, name=name, answer=answer,
                          rate=row_rate, tax_type=tax_type))
    try:
        jurisdiction_key([dict(level=row['level'], id=row['id']) for row in taxes])
        total = rate(payload.get('totalSalesTax'))
    except ValueError as err:
        raise ColoradoGISError('Invalid Colorado GIS tax summary', reason='gis_invalid_tax_row') from err
    if sum(row['rate'] for row in taxes if row['answer'] == 'taxable') != total:
        raise ColoradoGISError('Colorado GIS taxable rates do not reconcile', reason='gis_total_mismatch')
    return dict(location_code=code, classification_id=product_id, total_rate=total, taxes=taxes,
                record_id='sha256:' + hashlib.sha256(raw).hexdigest())


def _bounded_delay(value, default):
    if value is None:
        return default
    numeric = float(value)
    if not 0.0 <= numeric <= MAX_BOUNDED_DELAY:
        raise ValueError('Colorado GIS delay must be between 0 and 5 seconds')
    return numeric


class _SharedPacer:
    """Cross-process bounded request pacer using an exclusive advisory file lock."""

    def __init__(self, path, min_interval, *, clock=time.time, sleep=time.sleep):
        self._path = Path(path) if path is not None else None
        self._min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last_local = 0.0

    def wait(self, extra_delay=0.0):
        min_gap = max(self._min_interval, extra_delay)
        if min_gap <= 0.0:
            return
        if self._path is None:
            now = self._clock()
            wait_for = (self._last_local + min_gap) - now
            if wait_for > 0.0:
                self._sleep(min(wait_for, MAX_BOUNDED_DELAY))
            self._last_local = self._clock()
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'r+') as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    raw = handle.read().strip()
                    last_ts = float(raw) if raw else 0.0
                except ValueError:
                    last_ts = 0.0
                now = self._clock()
                wait_for = (last_ts + min_gap) - now
                if wait_for > 0.0:
                    self._sleep(min(wait_for, MAX_BOUNDED_DELAY))
                    now = self._clock()
                handle.seek(0)
                handle.truncate()
                handle.write(f'{now:.6f}\n')
                handle.flush()
        except Exception:
            # Never leave an unclosed fd if fdopen itself failed
            raise


class ColoradoGIS:
    def __init__(self, token, *, opener=None, today=None, pace_path=None,
                 min_interval=None, retry_delay=None, max_401_retries=1,
                 clock=time.time, sleep=time.sleep):
        self._token = valid_token(token)
        self._opener = opener or build_opener(ProxyHandler({}), RefuseRedirect)
        self._today = today or (lambda: datetime.now(timezone.utc).date().isoformat())
        default_interval = 0.0 if opener is not None else _bounded_delay(
            os.environ.get(MIN_INTERVAL_ENV), DEFAULT_MIN_INTERVAL,
        )
        default_retry = 0.0 if opener is not None else DEFAULT_RETRY_DELAY
        resolved_pace_path = pace_path
        if resolved_pace_path is None and opener is None:
            resolved_pace_path = os.environ.get(PACE_PATH_ENV) or DEFAULT_PACE_PATH
        self._min_interval = _bounded_delay(min_interval, default_interval)
        self._retry_delay = _bounded_delay(retry_delay, default_retry)
        if not isinstance(max_401_retries, int) or isinstance(max_401_retries, bool) or not 0 <= max_401_retries <= 2:
            raise ValueError('Colorado GIS retry bound must be 0..2')
        self._max_401_retries = max_401_retries
        self._pacer = _SharedPacer(resolved_pace_path, self._min_interval, clock=clock, sleep=sleep)
        self._sleep = sleep

    def _fetch_raw(self, request):
        attempts = self._max_401_retries + 1
        for attempt in range(attempts):
            self._pacer.wait(extra_delay=self._retry_delay if attempt > 0 else 0.0)
            try:
                with self._opener.open(request, timeout=5) as response:
                    raw = response.read(RESPONSE_LIMIT + 1)
                if len(raw) > RESPONSE_LIMIT:
                    raise ColoradoGISError('Colorado GIS response exceeds limit', reason='gis_response_too_large')
                return raw
            except HTTPError as err:
                # TTR emits undocumented HTTP 401 responses under burst concurrency; retry once after bounded pacing.
                if err.code == 401 and attempt + 1 < attempts:
                    continue
                raise

    def determine(self, destination, day, product_id):
        address, reference = address_identity(destination)
        if (day != self._today() or (address['country'], address['state']) != ('US', 'CO')
                or not re.fullmatch(r'\d{5}(?:-\d{4})?', address['postcode'])
                or type(product_id) is not int or product_id not in PRODUCT_LABELS
                or not all(value.isprintable() or value == '' for value in address.values())):
            raise ColoradoGISError('Colorado GIS requires an approved classification and a current Colorado address',
                                   reason='gis_request_invalid')
        request = Request(ENDPOINT, json.dumps(dict(address=request_address(address),
                                                   productServiceId=product_id)).encode(),
                          {'Content-Type': 'application/json', 'Accept': 'application/json',
                           'Authorization': 'Bearer ' + self._token}, method='POST')
        try:
            raw = self._fetch_raw(request)
            result = parse_response(raw, address, product_id)
        except ClassificationUnavailable:
            raise
        except ColoradoGISError as err:
            raise ColoradoGISError('Colorado GIS lookup unavailable or invalid', reason=err.reason) from None
        except HTTPError as err:
            if err.code in (401, 403, 429):
                reason = f'gis_http_{err.code}'
            elif 400 <= err.code < 500:
                reason = 'gis_http_4xx'
            elif 500 <= err.code < 600:
                reason = 'gis_http_5xx'
            else:
                reason = 'gis_http_error'
            raise ColoradoGISError('Colorado GIS lookup unavailable or invalid', reason=reason) from None
        except TimeoutError:
            raise ColoradoGISError('Colorado GIS lookup unavailable or invalid', reason='gis_timeout') from None
        except (OSError, HTTPException):
            raise ColoradoGISError('Colorado GIS lookup unavailable or invalid', reason='gis_transport_error') from None
        except (ArithmeticError, TypeError, ValueError):
            raise ColoradoGISError('Colorado GIS lookup unavailable or invalid', reason='gis_invalid_response') from None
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
