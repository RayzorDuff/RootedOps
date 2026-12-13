"""Evaluate a reviewed economic-nexus snapshot without changing collection policy."""

import argparse
from collections import defaultdict
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import re

US_DESTINATIONS = frozenset("""
    AK AL AR AZ CA CO CT DC DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI MN MO MS MT
    NC ND NE NH NJ NM NV NY OH OK OR PA RI SC SD TN TX UT VA VT WA WI WV WY
""".split())
AMOUNTS = ('gross', 'retail', 'taxable', 'exempt')


def cents(value):
    if type(value) is not int or value < 0:
        raise ValueError('Use nonnegative integer USD cents')
    return value


def window(period, as_of):
    match period:
        case 'current_calendar':
            return date(as_of.year, 1, 1), as_of
        case 'prior_calendar':
            return date(as_of.year - 1, 1, 1), date(as_of.year - 1, 12, 31)
        case 'prior_12_complete_months':
            return date(as_of.year - 1, as_of.month, 1), as_of.replace(day=1) - timedelta(days=1)
        case 'prior_4_complete_quarters':
            quarter_month = ((as_of.month - 1) // 3) * 3 + 1
            return date(as_of.year - 1, quarter_month, 1), date(as_of.year, quarter_month, 1) - timedelta(days=1)
        case _:
            raise ValueError('Unsupported economic-nexus measurement period')


def canonical_sales(rows, expected_sources, as_of):
    """Use the reviewed selling-event ID and source crosswalk, never amount matching."""
    sales, linked = {}, {}
    for row in rows:
        identity = row['sale_id']
        if not re.fullmatch(r'[A-Za-z0-9_:-]{1,128}', identity):
            raise ValueError('A durable canonical sale identity is required')
        day = date.fromisoformat(row['day'])
        if day > as_of or row['state'] not in US_DESTINATIONS or row['currency'] != 'USD':
            raise ValueError('Sale is outside the supported geographic, date or currency scope')
        if type(row['marketplace']) is not bool:
            raise ValueError('Document marketplace status for every selling event')
        gross, retail, taxable, exempt = (cents(row['amounts'][basis]) for basis in AMOUNTS)
        if gross < retail or taxable + exempt > retail:
            raise ValueError('Inconsistent sales bases')
        if any(type(row['count_eligible'][basis]) is not bool for basis in AMOUNTS):
            raise ValueError('Classify transaction count eligibility for every sales basis')
        if any(cents(row['refunds'][basis]) > row['amounts'][basis] for basis in AMOUNTS):
            raise ValueError('Refund exceeds its original sale basis')
        links = row['source_links']
        if not links or set(links) - expected_sources:
            raise ValueError('Sale requires a crosswalk to reviewed source systems')
        for source, references in links.items():
            if not isinstance(references, list) or not references:
                raise ValueError('Each source link requires a nonempty list of identities')
            for reference in references:
                if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', reference):
                    raise ValueError('Invalid source record identity')
                if linked.setdefault((source, reference), identity) != identity:
                    raise ValueError('One source record maps to competing canonical sales')
        if sales.setdefault(identity, row) != row:
            raise ValueError('Conflicting records for one canonical sale')
    return sales.values()


def measure(rule, rows, start, end):
    basis = rule['basis']
    if basis not in AMOUNTS or type(rule['include_marketplace']) is not bool:
        raise ValueError('Explicit reviewed threshold base and marketplace treatment are required')
    # The snapshot supplies both gross and returned amounts against original
    # sales. Refunds are netted here only for rules reviewed on that basis.
    if rule['refunds'] not in ('ignore_refunds', 'net_against_original'):
        raise ValueError('Unsupported refunds basis')
    threshold = cents(rule['threshold_cents']) if rule.get('threshold_cents') is not None else None
    count_threshold = cents(rule['threshold_transactions']) if rule.get('threshold_transactions') is not None else None
    comparison, combine = rule['comparison'], rule['combine']
    if (comparison not in ('at_least', 'more_than') or combine not in ('any', 'all')
            or not (threshold or count_threshold) or threshold == 0 or count_threshold == 0):
        raise ValueError('Explicit positive threshold and comparison are required')
    warning_percent = rule['warning_percent']
    if type(warning_percent) is not int or not 1 <= warning_percent <= 99:
        raise ValueError('Warning percentage must be between 1 and 99')
    amount, count = 0, 0
    for row in rows:
        if not start <= date.fromisoformat(row['day']) <= end:
            continue
        if row['marketplace'] and not rule['include_marketplace']:
            continue
        base = row['amounts'][basis]
        refunded = row['refunds'][basis]
        reversed_sale = rule['refunds'] == 'net_against_original' and refunded > 0 and refunded == base
        if rule['refunds'] == 'net_against_original':
            base -= refunded
        amount += base
        count += int(row['count_eligible'][basis] and not reversed_sale)

    pairs = [(value, limit) for value, limit in ((amount, threshold), (count, count_threshold))
             if limit is not None]
    comparisons = [(value >= limit if comparison == 'at_least' else value > limit) for value, limit in pairs]
    crossed = (any if combine == 'any' else all)(comparisons)
    near = any(value * 100 >= limit * warning_percent for value, limit in pairs)
    return dict(start=start.isoformat(), end=end.isoformat(), amount_cents=amount, transactions=count,
                status='threshold_met' if crossed else 'approaching' if near else 'below_in_snapshot')


def collection_readiness(facts, measurement, as_of):
    """Report an administrative decision, without issuing a checkout quote."""
    if not facts or not date.fromisoformat(facts['valid_from']) <= as_of <= date.fromisoformat(facts['valid_through']):
        return 'business_review_missing'
    if not facts['review_reference'] or not facts['legal_basis']:
        raise ValueError('Collection readiness requires a reviewed legal basis and business facts')
    presence = facts['physical_presence']
    if presence not in ('present', 'absent', 'unknown'):
        raise ValueError('Document physical presence as present, absent, or unknown')
    decision = facts['decision']
    if decision == 'registered':
        if not facts['registration_reference']:
            raise ValueError('An approved registration reference is required')
        if as_of < date.fromisoformat(facts['collection_from']):
            return 'collection_scheduled'
        return 'approved_for_collection_review'
    if decision not in ('no_obligation', 'review_required'):
        raise ValueError('Unknown collection decision')
    if presence == 'present' or measurement == 'threshold_met':
        return 'registration_review_required'
    if (decision == 'no_obligation' and presence == 'absent'
            and measurement in ('below_in_snapshot', 'approaching')):
        return 'reviewed_no_obligation'
    return 'obligation_unresolved'


def report(policy, snapshot):
    as_of = date.fromisoformat(snapshot['as_of'])
    if policy['version'] != 1 or snapshot['version'] != 1 or not policy['policy_id']:
        raise ValueError('Explicit versioned nexus monitor policy and snapshot required')
    expected = set(policy['required_sources'])
    business_facts = policy.get('business_facts', {})
    if (not expected or not policy['jurisdictions'].keys() <= US_DESTINATIONS
            or not business_facts.keys() <= US_DESTINATIONS):
        raise ValueError('Explicit source inventory and supported jurisdictions required')
    coverage = snapshot['coverage']
    if set(coverage) - expected:
        raise ValueError('Unreviewed history source')
    spans = {}
    for source, proof in coverage.items():
        start, end = date.fromisoformat(proof['from']), date.fromisoformat(proof['through'])
        if end < start or not re.fullmatch(r'[0-9a-f]{64}', proof['sha256']):
            raise ValueError('Source coverage must identify a retained dated export')
        spans[source] = start, end

    groups = defaultdict(list)
    for row in canonical_sales(snapshot['sales'], expected, as_of):
        groups[row['state']].append(row)
    jurisdictions = {}
    for state in sorted(US_DESTINATIONS):
        rule = policy['jurisdictions'].get(state)
        if rule is None:
            jurisdictions[state] = {'status': 'rule_unreviewed'}
            continue
        if not rule['source_reference'] or not rule['periods']:
            raise ValueError('Rules require supporting authority and explicitly reviewed periods')
        if not date.fromisoformat(rule['valid_from']) <= as_of <= date.fromisoformat(rule['valid_through']):
            jurisdictions[state] = {'status': 'rule_out_of_date'}
            continue
        periods = {}
        for period in rule['periods']:
            start, end = window(period, as_of)
            if not all(source in spans and spans[source][0] <= start <= end <= spans[source][1]
                       for source in expected):
                periods[period] = {'status': 'history_incomplete'}
                continue
            periods[period] = measure(rule, groups[state], start, end)
        states = {result['status'] for result in periods.values()}
        status = next(label for label in ('threshold_met', 'history_incomplete', 'approaching', 'below_in_snapshot')
                      if label in states)
        jurisdictions[state] = dict(status=status, periods=periods)
    for state, result in jurisdictions.items():
        result['collection_readiness'] = collection_readiness(business_facts.get(state), result['status'], as_of)
    return dict(policy_id=policy['policy_id'], as_of=as_of.isoformat(), jurisdictions=jurisdictions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('policy', type=Path)
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    raw_policy, raw_snapshot = args.policy.read_bytes(), args.snapshot.read_bytes()
    result = report(json.loads(raw_policy), json.loads(raw_snapshot))
    result.update(policy_sha256=hashlib.sha256(raw_policy).hexdigest(),
                  snapshot_sha256=hashlib.sha256(raw_snapshot).hexdigest())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
