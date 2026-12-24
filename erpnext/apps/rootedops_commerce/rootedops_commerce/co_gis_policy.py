"""Replay recorded Colorado GIS determinations against reviewed accounting policy."""
from decimal import Decimal
import hashlib
import json
import re

CLASSIFICATIONS = {1: ('cultivation_supply', 'other_reviewed'), 623: ('grocery_food',),
                   235: ('other_reviewed',)}
PROVIDER = 'co-ttr'
DATASET = 'co-ttr-current-v1'
LEVELS = ('state', 'county', 'municipal', 'special_district')


def classification(policy, item):
    code = policy['co_gis']['item_classifications'][item]
    if type(code) is not int or policy['item_classes'][item] not in CLASSIFICATIONS.get(code, ()):
        raise ValueError('Invalid reviewed Colorado merchandise classification')
    return str(code)


def with_item_reviews(policy, item_tax):
    """Apply ERPNext classifications recorded with one checkout to a copy of the reviewed tax policy.

    The policy and its digest do not change. Only the class of the named Items does; rates,
    jurisdictions, validity and liabilities always come from the policy.
    """
    if not item_tax:
        return policy
    if not isinstance(item_tax, dict) or len(item_tax) > 100 or policy.get('shipping_item') in item_tax:
        raise ValueError('Invalid checkout Item classification evidence')
    for row in item_tax.values():
        if (set(row) != {'review_id', 'commercial_class', 'gis_classification'}
                or not re.fullmatch('[a-f0-9]{64}', row['review_id']) or type(row['gis_classification']) is not int
                or row['commercial_class'] not in CLASSIFICATIONS.get(row['gis_classification'], ())):
            raise ValueError('Invalid checkout Item classification evidence')
    result = dict(policy, item_classes={**policy['item_classes'],
                                        **{item: row['commercial_class'] for item, row in item_tax.items()}})
    if policy.get('co_gis'):
        result['co_gis'] = dict(policy['co_gis'], item_classifications={
            **policy['co_gis']['item_classifications'],
            **{item: row['gis_classification'] for item, row in item_tax.items()}})
    return result


def fraction(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:0(?:\.[0-9]{1,6})?|1)', value):
        raise ValueError('Invalid Colorado fractional tax rate')
    result = Decimal(value)
    if format(result.normalize(), 'f') != value:
        raise ValueError('Colorado fractional rate must use canonical notation')
    return result


def effective_rule(policy, evidence, address_ref, day, method, item_codes, paid_freight):
    """Translate signed GIS rows to the legacy arithmetic contract and reviewed liabilities."""
    config = policy['co_gis']
    if (evidence['version'] != 1 or evidence['provider'] != PROVIDER or evidence['dataset'] != DATASET
            or evidence['address_ref'] != address_ref or evidence['day'] != day):
        raise ValueError('Colorado GIS evidence is outside the current determination')
    by_item = {item: classification(policy, item) for item in item_codes}
    approved_sets = config.get('approved_jurisdiction_sets')
    if approved_sets is not None and (not isinstance(approved_sets, list) or not approved_sets):
        raise ValueError('A nonempty list of reviewed Colorado jurisdiction sets is required')
    needs_geography = paid_freight or approved_sets is not None
    required = set(by_item.values()) or ({'1'} if needs_geography else set())
    determinations = evidence['determinations']
    if set(determinations) != required:
        raise ValueError('Colorado GIS evidence does not cover the required classes')
    rates, classes = {}, {}
    common = None
    for code, determination in determinations.items():
        if (str(determination['classification_id']) != code
                or not re.fullmatch(r'[A-Za-z0-9-]{1,32}', determination['location_code'])
                or not re.fullmatch(r'sha256:[a-f0-9]{64}', determination['record_id'])
                or not 1 <= len(determination['taxes']) <= 32):
            raise ValueError('Invalid Colorado GIS determination identity')
        rows, active, total = set(), [], Decimal(0)
        for row in determination['taxes']:
            level, identifier = row['level'], row['id']
            jurisdiction = f'{level}:{identifier}'
            authority = config['authorities'][jurisdiction]
            if (level not in LEVELS or not re.fullmatch(r'[a-f0-9]{32}', identifier)
                    or jurisdiction in rows or row['name'] != authority['name']
                    or row['answer'] not in ('exempt', 'taxable') or row['tax_type'] not in ('Sales', 'Grocery')):
                raise ValueError('Invalid or unapproved Colorado GIS authority')
            rows.add(jurisdiction)
            amount = fraction(row['rate'])
            if row['answer'] != 'taxable' or not amount:
                continue
            total += amount
            tax_type = row['tax_type']
            tax_policy = authority['tax_types'][tax_type]
            rate_id = tax_policy['rate_ids'][row['rate']]
            if not isinstance(rate_id, str) or not re.fullmatch(r'[1-9][0-9]{0,9}', rate_id):
                raise ValueError('Colorado GIS needs a reviewed native Woo rate ID')
            account = tax_policy['account_head']
            if not isinstance(account, str) or not account.strip():
                raise ValueError('Colorado GIS needs a reviewed ERP tax liability')
            rate = dict(level=level, jurisdiction_id=identifier, authority=authority['name'],
                        account_head=account, rate_percent=format(amount * 100, 'f'),
                        tax_type=tax_type, native_label=native_label(jurisdiction, authority['name'], tax_type, row['rate']))
            if rate_id in rates and rates[rate_id] != rate:
                raise ValueError('Colorado GIS rate ID is ambiguous')
            rates[rate_id] = rate
            active.append(rate_id)
        if sum(row.startswith('state:') for row in rows) != 1 or total != fraction(determination['total_rate']):
            raise ValueError('Colorado GIS tax rates do not reconcile by jurisdiction')
        location = (determination['location_code'], rows)
        if common is not None and location != common:
            raise ValueError('Colorado GIS classifications disagree on jurisdiction')
        common = location
        classes[code] = dict(rate_ids=sorted(active), zero_reason='rounded_zero' if active else 'reviewed_exempt')
    if approved_sets is not None and (not common or '|'.join(sorted(common[1])) not in approved_sets):
        raise ValueError('Exact Colorado jurisdiction set is outside the reviewed cohort')
    shipping = None
    if paid_freight:
        freight = config['optional_freight']
        if (method not in freight['methods'] or not freight['pickup_offer_reference']
                or not common or any(not config['authorities'][row].get('optional_freight_reference')
                                     for row in common[1])):
            raise ValueError('Positive freight needs reviewed coverage for all jurisdictions')
        shipping = dict(rate_ids=[], zero_reason='optional_separately_stated_freight')
    explicit_evidence = config['rule'].get('evidence_id')
    if explicit_evidence is not None:
        if not isinstance(explicit_evidence, str) or not explicit_evidence.strip():
            raise ValueError('Invalid Colorado GIS rule evidence_id')
        evidence_id = explicit_evidence
    else:
        evidence_id = dynamic_evidence_id(evidence)
    rule = dict(config['rule'], evidence_id=evidence_id, rates=rates, classes={},
                dynamic_classes={item: classes[code] for item, code in by_item.items()})
    if shipping is not None:
        rule['classes']['shipping'] = shipping
        rule['freight_review_reference'] = config['optional_freight']['pickup_offer_reference']
    return rule


def dynamic_evidence_id(evidence):
    """Derive a deterministic, tamper-evident identity from validated Colorado GIS evidence."""
    determinations = evidence['determinations']
    records = []
    for code in sorted(determinations):
        det = determinations[code]
        taxes = sorted(
            (row['level'], row['id'], row['name'], row['tax_type'], row['answer'], row['rate'])
            for row in det['taxes']
        )
        records.append(dict(
            classification_id=str(det['classification_id']),
            location_code=det['location_code'],
            record_id=det['record_id'],
            total_rate=det['total_rate'],
            taxes=taxes,
        ))
    canonical = json.dumps(
        dict(
            version=evidence['version'],
            provider=evidence['provider'],
            dataset=evidence['dataset'],
            address_ref=evidence['address_ref'],
            day=evidence['day'],
            determinations=records,
        ),
        sort_keys=True,
        separators=(',', ':'),
    ).encode()
    return f"{evidence['provider']}:{hashlib.sha256(canonical).hexdigest()}"


def native_label(jurisdiction, authority, tax_type, rate):
    identity = hashlib.sha256(f'{jurisdiction}|{tax_type}|{rate}'.encode()).hexdigest()[:24]
    return f'{authority} {tax_type} (CO {identity})'
