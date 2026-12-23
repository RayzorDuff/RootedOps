"""Internal resolver protocol. A provider adapter supplies normalized address matches."""
from datetime import date
import hashlib
import hmac
import json
import re
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

METADATA_KEY = 'rootedops_jurisdiction_v1'
FIELDS = ('country', 'state', 'postcode', 'city', 'address_1', 'address_2')
LEVELS = {'state', 'county', 'municipal', 'special_district'}


class RefuseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def broker_lookup(url, token, *, opener=None):
    """Call an operator-approved broker implementing the normalized resolver contract."""
    parts = urlsplit(url)
    if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or not parts.path
            or not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43,128}', token)):
        raise ValueError('Configure a private HTTPS resolver broker and separate token')
    transport = opener or build_opener(RefuseRedirect)

    def lookup(address, day):
        payload = json.dumps(dict(address=address, effective_date=day)).encode()
        request = Request(url, payload, {'Content-Type': 'application/json',
                                        'Authorization': 'Bearer ' + token}, method='POST')
        with transport.open(request, timeout=2) as response:
            raw = response.read(16385)
        if len(raw) > 16384:
            raise ValueError('Resolver broker response exceeds limit')
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get('effective_date') != day:
            raise ValueError('Resolver result must identify exact effective date')
        return result

    return lookup


def address_identity(destination):
    parts = [destination.get(key, '').strip().upper() for key in FIELDS]
    if not all(parts[:5]) or not any(c.isdigit() for c in parts[4]):
        raise ValueError('Complete physical destination required')
    return dict(zip(FIELDS, parts)), hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def jurisdiction_key(jurisdictions):
    if not isinstance(jurisdictions, list) or not jurisdictions or len(jurisdictions) > 32:
        raise ValueError('Complete jurisdiction set required')
    keys = []
    for row in jurisdictions:
        if set(row) != {'level', 'id'} or row['level'] not in LEVELS or not re.fullmatch(
                r'[A-Za-z0-9_.-]{1,80}', row['id']):
            raise ValueError('Stable jurisdiction identifiers required')
        keys.append(f"{row['level']}:{row['id']}")
    if len(keys) != len(set(keys)) or sum(k.startswith('state:') for k in keys) != 1:
        raise ValueError('Ambiguous jurisdiction set')
    return '|'.join(sorted(keys))


def policy_digest(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def sign(packet, secret):
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('Dedicated resolver signing key required')
    return hmac.digest(secret.encode(), json.dumps(packet, sort_keys=True, separators=(',', ':')).encode(),
                       'sha256').hex()


def attest(destination, day, policy, lookup, secret):
    """Use an exact, unambiguous provider match and select an approved ERP profile."""
    address, reference = address_identity(destination)
    date.fromisoformat(day)
    result = lookup(address, day)
    if result['match'] != 'exact' or result['matched_address_ref'] != reference:
        raise ValueError('Resolver did not match the complete checkout address')
    packet = dict(version=1, site_key=policy['site_key'], policy_id=policy['policy_id'],
                  address_ref=reference, country=address['country'], state=address['state'],
                  day=day, provider=result['provider'], dataset=result['dataset'],
                  record_id=result['record_id'], profile=jurisdiction_key(result['jurisdictions']))
    if policy.get('version') == 2:
        packet['policy_sha256'] = policy_digest(policy)
    profile_for(packet, policy, address, reference, day)
    return dict(packet=packet, signature=sign(packet, secret))


def profile_for(packet, policy, address, reference, day):
    config = policy['address_resolution']
    profile = config['profiles'][packet['profile']]
    if (config['enabled'] is not True or packet['version'] != 1
            or packet['site_key'] != policy['site_key'] or packet['policy_id'] != policy['policy_id']
            or (policy.get('version') == 2 and packet.get('policy_sha256') != policy_digest(policy))
            or packet['address_ref'] != reference or packet['day'] != day
            or packet['provider'] != config['provider'] or packet['dataset'] not in config['datasets']
            or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', packet['record_id'])
            or (packet['country'], packet['state']) != (address['country'], address['state'])
            or (profile['country'], profile['state']) != (packet['country'], packet['state'])):
        raise ValueError('Resolution does not match approved address scope')
    return profile


def read_evidence(raw, policy, address, reference, day, secret):
    evidence = json.loads(raw)
    packet = evidence['packet']
    if not hmac.compare_digest(sign(packet, secret), evidence['signature']):
        raise ValueError('Unauthenticated resolver evidence')
    return profile_for(packet, policy, address, reference, day), packet
