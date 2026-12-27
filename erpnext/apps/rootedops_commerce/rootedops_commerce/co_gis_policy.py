"""Replay recorded Colorado GIS determinations against reviewed accounting policy."""
from datetime import date
from decimal import Decimal
import hashlib
import json
import re

CLASSIFICATIONS = {1: ('cultivation_supply', 'other_reviewed'), 623: ('grocery_food',),
                   235: ('other_reviewed',)}
PROVIDER = 'co-ttr'
DATASET = 'co-ttr-current-v1'
LEVELS = ('state', 'county', 'municipal', 'special_district')
TAX_TYPES = ('Sales', 'Grocery')
SAFE_NAME_RE = re.compile(r'^[^\x00-\x1f<>]{1,128}$')
RATE_ID_RE = re.compile(r'^[1-9][0-9]{0,9}$')
RATE_KEY_RE = re.compile(r'^co:[a-f0-9]{24}$')
JURISDICTION_RE = re.compile(r'^(state|county|municipal|special_district):[a-f0-9]{32}$')
ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
MIN_AUTHORITATIVE_SELF_COLLECTING = 60
MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL = 150
MUNICIPAL_PREFIXES = ('CITY AND COUNTY OF ', 'CITY OF ', 'TOWN OF ')
COUNTY_PREFIXES = ('CITY AND COUNTY OF ',)
COUNTY_SUFFIX = ' COUNTY'
ENRICHED_COMPONENT_FIELDS = (
    'rate_percent', 'tax_type', 'location_code', 'effective_date',
    'administration_route', 'remittance_channel',
)


def registry_seal(registry):
    """Compute the deterministic tamper-evident SHA-256 over an authoritative administration registry."""
    payload = {
        key: registry[key]
        for key in (
            'schema_version', 'source_reference', 'sources', 'valid_from', 'valid_through',
            'default_by_level', 'overrides', 'blocked_jurisdictions', 'completeness',
        )
        if key in registry
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class ColoradoGISPolicyError(ValueError):
    """Policy/contract validation error carrying a bounded diagnostic reason code."""

    def __init__(self, message, *, reason='gis_policy_rule_rejected'):
        super().__init__(message)
        self.reason = reason


def normalized_name(value):
    return ' '.join(re.sub(r'[,\.]', ' ', value.upper()).split())


def authority_id(name):
    return hashlib.sha256(normalized_name(name).encode()).hexdigest()[:32]


def lookup_registry_override(overrides, level, jurisdiction, name):
    """Resolve an authority's administration route from compiled overrides with canonical prefix/suffix matching.

    Prevents a GIS prefix variant (e.g. 'Town of Windsor', 'City and County of Denver', 'Denver County')
    from missing its authoritative classification while verifying normalized name equality against
    hash collisions.
    """
    norm = normalized_name(name)
    override = overrides.get(jurisdiction)
    if override is not None:
        if override['name'] is not None and normalized_name(override['name']) != norm:
            raise ValueError('Colorado GIS authority name differs from administration override')
        return override['route']

    if level == 'municipal':
        for prefix in MUNICIPAL_PREFIXES:
            if norm.startswith(prefix):
                stripped = norm[len(prefix):].strip()
                if stripped:
                    alt_key = f'municipal:{authority_id(stripped)}'
                    alt = overrides.get(alt_key)
                    if alt is not None:
                        if alt['name'] is not None and normalized_name(alt['name']) != stripped:
                            raise ValueError('Colorado GIS authority name differs from administration override')
                        return alt['route']
    elif level == 'county':
        candidates = []
        for prefix in COUNTY_PREFIXES:
            if norm.startswith(prefix):
                candidates.append(norm[len(prefix):].strip())
        if norm.endswith(COUNTY_SUFFIX):
            candidates.append(norm[:-len(COUNTY_SUFFIX)].strip())
        for stripped in candidates:
            if stripped:
                alt_key = f'county:{authority_id(stripped)}'
                alt = overrides.get(alt_key)
                if alt is not None:
                    if alt['name'] is not None and normalized_name(alt['name']) != stripped:
                        raise ValueError('Colorado GIS authority name differs from administration override')
                    return alt['route']
    return None


def rate_identity(jurisdiction, tax_type, rate):
    return hashlib.sha256(f'{jurisdiction}|{tax_type}|{rate}'.encode()).hexdigest()[:24]


def rate_key(jurisdiction, tax_type, rate):
    return f'co:{rate_identity(jurisdiction, tax_type, rate)}'


def _iso_day(value, label):
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value):
        raise ColoradoGISPolicyError(f'Invalid {label} date', reason='gis_dynamic_policy_invalid')
    try:
        parsed = date.fromisoformat(value).isoformat()
    except ValueError as err:
        raise ColoradoGISPolicyError(f'Invalid {label} date', reason='gis_dynamic_policy_invalid') from err
    if parsed != value:
        raise ColoradoGISPolicyError(f'Invalid {label} date', reason='gis_dynamic_policy_invalid')
    return value


def _nonempty_text(value, label, *, max_len=256):
    if not isinstance(value, str) or not value.strip() or len(value) > max_len or not value.isprintable():
        raise ColoradoGISPolicyError(f'Invalid {label}', reason='gis_dynamic_policy_invalid')
    return value.strip()


def dynamic_enabled(policy):
    co_gis = (policy or {}).get('co_gis') or {}
    dyn = co_gis.get('dynamic_jurisdictions')
    return isinstance(dyn, dict) and dyn.get('enabled') is True


def validate_dynamic_config(dyn, day):
    """Validate standing business rules for dynamic Colorado jurisdiction resolution."""
    if not isinstance(dyn, dict) or dyn.get('enabled') is not True:
        return None
    if dyn.get('version') != 1:
        raise ColoradoGISPolicyError('Dynamic jurisdiction policy version 1 required',
                                     reason='gis_dynamic_policy_invalid')
    _nonempty_text(dyn.get('review_reference'), 'dynamic_jurisdictions.review_reference')

    scope = dyn.get('collection_scope')
    if not isinstance(scope, dict) or scope.get('state') != 'CO':
        raise ColoradoGISPolicyError('Dynamic collection_scope must explicitly target CO',
                                     reason='gis_dynamic_policy_invalid')
    allowed_levels = scope.get('allowed_levels')
    allowed_tax_types = scope.get('allowed_tax_types')
    require_state = scope.get('require_state_row', True)
    if (type(require_state) is not bool
            or not isinstance(allowed_levels, list) or not allowed_levels
            or any(lvl not in LEVELS for lvl in allowed_levels)
            or len(set(allowed_levels)) != len(allowed_levels)
            or (require_state and 'state' not in allowed_levels)
            or not isinstance(allowed_tax_types, list) or not allowed_tax_types
            or any(tt not in TAX_TYPES for tt in allowed_tax_types)
            or len(set(allowed_tax_types)) != len(allowed_tax_types)):
        raise ColoradoGISPolicyError('Invalid dynamic collection_scope levels or tax types',
                                     reason='gis_dynamic_policy_invalid')

    registry = dyn.get('administration_registry')
    if not isinstance(registry, dict):
        raise ColoradoGISPolicyError('Dynamic administration_registry required',
                                     reason='gis_dynamic_policy_invalid')
    _nonempty_text(registry.get('source_reference'), 'administration_registry.source_reference')
    reg_from = _iso_day(registry.get('valid_from'), 'administration_registry.valid_from')
    reg_through = registry.get('valid_through')
    if reg_through is not None:
        reg_through = _iso_day(reg_through, 'administration_registry.valid_through')
        if reg_through < reg_from:
            raise ColoradoGISPolicyError('administration_registry valid_through precedes valid_from',
                                         reason='gis_dynamic_policy_invalid')
    if not (reg_from <= day <= (day if reg_through is None else reg_through)):
        raise ColoradoGISPolicyError('Colorado administration metadata is outside its effective window',
                                     reason='gis_registry_expired')

    default_by_level = registry.get('default_by_level')
    if not isinstance(default_by_level, dict):
        raise ColoradoGISPolicyError('administration_registry.default_by_level required',
                                     reason='gis_dynamic_policy_invalid')
    for lvl in allowed_levels:
        _nonempty_text(default_by_level.get(lvl), f'default_by_level.{lvl}', max_len=64)

    overrides = registry.get('overrides', {})
    if not isinstance(overrides, dict):
        raise ColoradoGISPolicyError('administration_registry.overrides must be a mapping',
                                     reason='gis_dynamic_policy_invalid')
    parsed_overrides = {}
    for jkey, entry in overrides.items():
        if not isinstance(jkey, str) or not JURISDICTION_RE.fullmatch(jkey):
            raise ColoradoGISPolicyError('Invalid jurisdiction key in administration_registry.overrides',
                                         reason='gis_dynamic_policy_invalid')
        if isinstance(entry, str):
            parsed_overrides[jkey] = {'route': _nonempty_text(entry, f'overrides.{jkey}', max_len=64), 'name': None}
        elif isinstance(entry, dict):
            route = _nonempty_text(entry.get('route'), f'overrides.{jkey}.route', max_len=64)
            expected_name = entry.get('name')
            if expected_name is not None:
                expected_name = _nonempty_text(expected_name, f'overrides.{jkey}.name', max_len=128)
            parsed_overrides[jkey] = {'route': route, 'name': expected_name}
        else:
            raise ColoradoGISPolicyError('Invalid override entry in administration_registry',
                                         reason='gis_dynamic_policy_invalid')

    blocked = registry.get('blocked_jurisdictions', {})
    if not isinstance(blocked, dict):
        raise ColoradoGISPolicyError('administration_registry.blocked_jurisdictions must be a mapping',
                                     reason='gis_dynamic_policy_invalid')
    for jkey, reason_text in blocked.items():
        if not isinstance(jkey, str) or not JURISDICTION_RE.fullmatch(jkey):
            raise ColoradoGISPolicyError('Invalid jurisdiction key in blocked_jurisdictions',
                                         reason='gis_dynamic_policy_invalid')
        _nonempty_text(reason_text, f'blocked_jurisdictions.{jkey}')

    require_auth = dyn.get('require_authoritative_registry', False)
    if type(require_auth) is not bool:
        raise ColoradoGISPolicyError('require_authoritative_registry must be a boolean',
                                     reason='gis_dynamic_policy_invalid')
    completeness = registry.get('completeness')
    if require_auth or completeness is not None:
        if not isinstance(completeness, dict) or completeness.get('mode') != 'authoritative_complete':
            raise ColoradoGISPolicyError(
                'Authoritative complete DR 1002 and SUTS registry coverage is required',
                reason='gis_registry_incomplete',
            )
        if reg_through is None:
            raise ColoradoGISPolicyError(
                'Authoritative administration_registry requires an explicit valid_through date',
                reason='gis_registry_incomplete',
            )
        if default_by_level.get('municipal') != 'unmatched':
            raise ColoradoGISPolicyError(
                'Authoritative administration_registry must set default_by_level.municipal to "unmatched" so unrecognized municipal GIS identities fail closed',
                reason='gis_registry_incomplete',
            )
        sources = registry.get('sources')
        if not isinstance(sources, dict) or set(sources) < {'dr1002', 'suts'}:
            raise ColoradoGISPolicyError(
                'Authoritative administration_registry requires dr1002 and suts source provenance',
                reason='gis_registry_incomplete',
            )
        for src_name in ('dr1002', 'suts'):
            src = sources.get(src_name)
            if (not isinstance(src, dict)
                    or not isinstance(src.get('sha256'), str) or not SHA256_RE.fullmatch(src['sha256'])
                    or not isinstance(src.get('edition'), str) or not src['edition'].strip()
                    or type(src.get('record_count')) is not int or src['record_count'] <= 0):
                raise ColoradoGISPolicyError(
                    f'Invalid {src_name} source provenance in administration_registry',
                    reason='gis_registry_incomplete',
                )
        if 'tax_memo' in sources:
            memo_src = sources['tax_memo']
            if (not isinstance(memo_src, dict)
                    or not isinstance(memo_src.get('sha256'), str) or not SHA256_RE.fullmatch(memo_src['sha256'])
                    or not isinstance(memo_src.get('edition'), str) or not memo_src['edition'].strip()
                    or type(memo_src.get('record_count')) is not int or memo_src['record_count'] < 0):
                raise ColoradoGISPolicyError(
                    'Invalid tax_memo source provenance in administration_registry',
                    reason='gis_registry_incomplete',
                )
        sc_total = completeness.get('self_collecting_total')
        suts_count = completeness.get('home_rule_suts_count')
        direct_count = completeness.get('home_rule_direct_count')
        state_muni_count = completeness.get('state_administered_municipal_count')
        alias_count = completeness.get('alias_override_count', 0)
        if (any(type(v) is not int or v < 0 for v in (sc_total, suts_count, direct_count, state_muni_count, alias_count))
                or sc_total < MIN_AUTHORITATIVE_SELF_COLLECTING
                or state_muni_count < MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL
                or suts_count + direct_count != sc_total):
            raise ColoradoGISPolicyError(
                'Administration registry completeness counts fail Colorado DR 1002/SUTS bounds',
                reason='gis_registry_incomplete',
            )
        actual_suts = sum(
            1 for jkey, row in parsed_overrides.items()
            if jkey.startswith('municipal:') and row['route'] == 'home_rule_suts'
        )
        actual_direct = sum(
            1 for jkey, row in parsed_overrides.items()
            if jkey.startswith('municipal:') and row['route'] == 'home_rule_direct'
        )
        actual_state_muni = sum(
            1 for jkey, row in parsed_overrides.items()
            if jkey.startswith('municipal:') and row['route'] == 'state_administered'
        )
        if (actual_suts < suts_count
                or actual_direct < direct_count
                or actual_state_muni < state_muni_count
                or (actual_suts + actual_direct + actual_state_muni) != sc_total + state_muni_count + alias_count):
            raise ColoradoGISPolicyError(
                'Administration registry overrides do not reconcile with declared completeness counts',
                reason='gis_registry_incomplete',
            )
        seal = registry.get('registry_sha256')
        if not isinstance(seal, str) or not SHA256_RE.fullmatch(seal) or seal != registry_seal(registry):
            raise ColoradoGISPolicyError(
                'Administration registry_sha256 integrity seal mismatch',
                reason='gis_registry_incomplete',
            )

    routing = dyn.get('liability_routing')
    if not isinstance(routing, dict):
        raise ColoradoGISPolicyError('Dynamic liability_routing required',
                                     reason='gis_dynamic_policy_invalid')
    by_route = routing.get('by_route')
    if not isinstance(by_route, dict) or not by_route:
        raise ColoradoGISPolicyError('liability_routing.by_route must be a non-empty mapping',
                                     reason='gis_dynamic_policy_invalid')
    enabled_routes = 0
    for route_name, entry in by_route.items():
        _nonempty_text(route_name, 'by_route key', max_len=64)
        if not isinstance(entry, dict):
            raise ColoradoGISPolicyError(f'Invalid by_route entry for {route_name}',
                                         reason='gis_dynamic_policy_invalid')
        route_enabled = entry.get('enabled', True)
        if type(route_enabled) is not bool:
            raise ColoradoGISPolicyError(f'by_route.{route_name}.enabled must be a boolean',
                                         reason='gis_dynamic_policy_invalid')
        _nonempty_text(entry.get('remittance_channel'), f'by_route.{route_name}.remittance_channel', max_len=128)
        if not route_enabled:
            continue
        enabled_routes += 1
        has_account = False
        for key in ('account_head', *TAX_TYPES):
            if key in entry and entry[key] is not None:
                _nonempty_text(entry[key], f'by_route.{route_name}.{key}')
                has_account = True
        if not has_account:
            raise ColoradoGISPolicyError(f'by_route.{route_name} requires at least one reviewed ERP account_head',
                                         reason='gis_dynamic_policy_invalid')
    if enabled_routes < 1:
        raise ColoradoGISPolicyError('liability_routing.by_route requires at least one enabled route',
                                     reason='gis_dynamic_policy_invalid')

    by_level = routing.get('by_level', {})
    if not isinstance(by_level, dict):
        raise ColoradoGISPolicyError('liability_routing.by_level must be a mapping',
                                     reason='gis_dynamic_policy_invalid')
    for lvl, entry in by_level.items():
        if lvl not in LEVELS or not isinstance(entry, dict):
            raise ColoradoGISPolicyError('Invalid liability_routing.by_level entry',
                                         reason='gis_dynamic_policy_invalid')
        for key in ('account_head', *TAX_TYPES):
            if key in entry and entry[key] is not None:
                _nonempty_text(entry[key], f'by_level.{lvl}.{key}')

    by_jurisdiction = routing.get('by_jurisdiction', {})
    if not isinstance(by_jurisdiction, dict):
        raise ColoradoGISPolicyError('liability_routing.by_jurisdiction must be a mapping',
                                     reason='gis_dynamic_policy_invalid')
    for jkey, entry in by_jurisdiction.items():
        if not isinstance(jkey, str) or not JURISDICTION_RE.fullmatch(jkey) or not isinstance(entry, dict):
            raise ColoradoGISPolicyError('Invalid liability_routing.by_jurisdiction entry',
                                         reason='gis_dynamic_policy_invalid')
        if 'remittance_channel' in entry and entry['remittance_channel'] is not None:
            _nonempty_text(entry['remittance_channel'], f'by_jurisdiction.{jkey}.remittance_channel', max_len=128)
        for key in ('account_head', *TAX_TYPES):
            if key in entry and entry[key] is not None:
                _nonempty_text(entry[key], f'by_jurisdiction.{jkey}.{key}')

    opt_freight = dyn.get('optional_freight')
    parsed_freight = None
    if opt_freight is not None:
        if not isinstance(opt_freight, dict):
            raise ColoradoGISPolicyError('dynamic_jurisdictions.optional_freight must be a mapping',
                                         reason='gis_dynamic_policy_invalid')
        allowed_routes = opt_freight.get('allowed_routes', [])
        if not isinstance(allowed_routes, list) or any(not isinstance(r, str) or not r.strip() for r in allowed_routes):
            raise ColoradoGISPolicyError('Invalid dynamic optional_freight.allowed_routes',
                                         reason='gis_dynamic_policy_invalid')
        if allowed_routes:
            _nonempty_text(opt_freight.get('review_reference'), 'dynamic optional_freight.review_reference')
        excluded = opt_freight.get('excluded_jurisdictions', [])
        if not isinstance(excluded, list) or any(not isinstance(j, str) or not JURISDICTION_RE.fullmatch(j) for j in excluded):
            raise ColoradoGISPolicyError('Invalid dynamic optional_freight.excluded_jurisdictions',
                                         reason='gis_dynamic_policy_invalid')
        auth_refs = opt_freight.get('authority_references', {})
        if not isinstance(auth_refs, dict):
            raise ColoradoGISPolicyError('Invalid dynamic optional_freight.authority_references',
                                         reason='gis_dynamic_policy_invalid')
        for jkey, ref in auth_refs.items():
            if not isinstance(jkey, str) or not JURISDICTION_RE.fullmatch(jkey):
                raise ColoradoGISPolicyError('Invalid jurisdiction key in optional_freight.authority_references',
                                             reason='gis_dynamic_policy_invalid')
            _nonempty_text(ref, f'optional_freight.authority_references.{jkey}')
        parsed_freight = dict(
            allowed_routes=frozenset(allowed_routes),
            excluded=frozenset(excluded),
            authority_references=auth_refs,
            review_reference=opt_freight.get('review_reference'),
        )

    return dict(
        allowed_levels=frozenset(allowed_levels),
        allowed_tax_types=frozenset(allowed_tax_types),
        require_state=require_state,
        default_by_level=default_by_level,
        overrides=parsed_overrides,
        blocked=blocked,
        by_route=by_route,
        by_level=by_level,
        by_jurisdiction=by_jurisdiction,
        optional_freight=parsed_freight,
    )


def _pick_account(entry, tax_type):
    if not isinstance(entry, dict):
        return None
    account = entry.get(tax_type)
    if account is None:
        account = entry.get('account_head')
    return account if isinstance(account, str) and account.strip() else None


def _resolve_dynamic_liability(dyn, level, jurisdiction, tax_type, route, legacy_tax_policy):
    """Resolve reviewed ERP liability account and remittance channel under standing policy."""
    raw_route_cfg = dyn['by_route'].get(route)
    route_cfg = raw_route_cfg if isinstance(raw_route_cfg, dict) and raw_route_cfg.get('enabled', True) is True else None
    juris_cfg = dyn['by_jurisdiction'].get(jurisdiction)

    # 1. Explicit legacy authority tax_type account_head takes precedence if present.
    if isinstance(legacy_tax_policy, dict) and isinstance(legacy_tax_policy.get('account_head'), str) and legacy_tax_policy['account_head'].strip():
        account = legacy_tax_policy['account_head']
        channel = (legacy_tax_policy.get('remittance_channel')
                   or (juris_cfg or {}).get('remittance_channel')
                   or (route_cfg or {}).get('remittance_channel')
                   or route)
        return account, channel

    # 2. Explicit per-jurisdiction routing override.
    account = _pick_account(juris_cfg, tax_type)
    if account:
        channel = ((juris_cfg or {}).get('remittance_channel')
                   or (route_cfg or {}).get('remittance_channel')
                   or route)
        return account, channel

    # 3. Route must be explicitly authorized in by_route before level or route defaults apply.
    #    This prevents by_level from bypassing an unreviewed remittance route (e.g., non-SUTS direct city).
    if route_cfg is None:
        raise ColoradoGISPolicyError(
            f'Colorado administration route {route!r} has no reviewed remittance/liability routing',
            reason='gis_remittance_unreviewed',
        )
    channel = route_cfg['remittance_channel']

    # 4. Level-specific override within an authorized route.
    account = _pick_account(dyn['by_level'].get(level), tax_type)
    if account:
        return account, channel

    # 5. Standing route-level liability account.
    account = _pick_account(route_cfg, tax_type)
    if account:
        return account, channel

    raise ColoradoGISPolicyError(
        f'Colorado administration route {route!r} lacks a reviewed ERP liability account for {tax_type}',
        reason='gis_remittance_unreviewed',
    )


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


def effective_rule(policy, evidence, address_ref, day, method, item_codes, paid_freight, *, rate_bindings=None):
    """Translate signed GIS rows to the legacy arithmetic contract and reviewed liabilities."""
    config = policy['co_gis']
    if (evidence['version'] != 1 or evidence['provider'] != PROVIDER or evidence['dataset'] != DATASET
            or evidence['address_ref'] != address_ref or evidence['day'] != day):
        raise ValueError('Colorado GIS evidence is outside the current determination')
    dyn = validate_dynamic_config(config.get('dynamic_jurisdictions'), day)
    if rate_bindings is not None:
        if not isinstance(rate_bindings, dict) or len(rate_bindings) > 64:
            raise ColoradoGISPolicyError('Invalid dynamic Colorado rate bindings', reason='gis_rate_id_unreviewed')
        for rk, rid in rate_bindings.items():
            if not isinstance(rk, str) or not RATE_KEY_RE.fullmatch(rk) or not isinstance(rid, str) or not RATE_ID_RE.fullmatch(rid):
                raise ColoradoGISPolicyError('Invalid dynamic Colorado rate ID binding', reason='gis_rate_id_unreviewed')
    authorities = config.get('authorities')
    if authorities is None:
        if dyn is None:
            raise KeyError('authorities')
        authorities = {}
    elif not isinstance(authorities, dict):
        raise ValueError('Colorado GIS authorities must be a mapping')
    by_item = {item: classification(policy, item) for item in item_codes}
    approved_sets = config.get('approved_jurisdiction_sets')
    if approved_sets is not None and (not isinstance(approved_sets, list) or not approved_sets):
        raise ValueError('A nonempty list of reviewed Colorado jurisdiction sets is required')
    needs_geography = paid_freight or approved_sets is not None
    active_codes = set(by_item.values())
    required = active_codes or ({'1'} if needs_geography else set())
    determinations = evidence['determinations']
    if set(determinations) != required:
        raise ValueError('Colorado GIS evidence does not cover the required classes')
    rates, classes = {}, {}
    common = None
    observed_routes = {}
    used_bindings = set()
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
            authority = authorities.get(jurisdiction)
            if authority is None and dyn is None:
                raise KeyError(jurisdiction)
            name = row.get('name')
            if (level not in LEVELS or not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{32}', identifier)
                    or jurisdiction in rows or not isinstance(name, str) or not SAFE_NAME_RE.fullmatch(name)
                    or row['answer'] not in ('exempt', 'taxable') or row['tax_type'] not in TAX_TYPES):
                raise ValueError('Invalid or unapproved Colorado GIS authority')
            if authority is not None and name != authority['name']:
                raise ValueError('Invalid or unapproved Colorado GIS authority')
            route = None
            if dyn is not None:
                if authority_id(name) != identifier:
                    raise ValueError('Colorado GIS authority identifier does not match normalized name')
                if (level == 'state') != (normalized_name(name) == 'COLORADO'):
                    raise ValueError('Unexpected state jurisdiction in Colorado GIS response')
                if level not in dyn['allowed_levels']:
                    raise ColoradoGISPolicyError(f'Jurisdiction level {level!r} outside collection scope',
                                                 reason='gis_level_unapproved')
                if jurisdiction in dyn['blocked']:
                    raise ColoradoGISPolicyError('Jurisdiction is blocked pending review',
                                                 reason='gis_jurisdiction_blocked')
                route = lookup_registry_override(dyn['overrides'], level, jurisdiction, name)
                if route is None:
                    route = dyn['default_by_level'][level]
                    if route == 'unmatched':
                        raise ColoradoGISPolicyError(
                            f'Colorado GIS {level} authority {name!r} ({jurisdiction}) is not matched in the authoritative administration registry',
                            reason='gis_authority_unmatched',
                        )
                observed_routes[jurisdiction] = route
            rows.add(jurisdiction)
            amount = fraction(row['rate'])
            if row['answer'] != 'taxable' or not amount:
                continue
            total += amount
            tax_type = row['tax_type']
            if dyn is not None and tax_type not in dyn['allowed_tax_types']:
                raise ColoradoGISPolicyError(f'Tax type {tax_type!r} outside collection scope',
                                             reason='gis_tax_type_unapproved')
            legacy_tax_policy = (authority.get('tax_types') or {}).get(tax_type) if authority is not None else None
            if dyn is None:
                tax_policy = authority['tax_types'][tax_type]
                rate_id = tax_policy['rate_ids'][row['rate']]
                if not isinstance(rate_id, str) or not RATE_ID_RE.fullmatch(rate_id):
                    raise ValueError('Colorado GIS needs a reviewed native Woo rate ID')
                account = tax_policy['account_head']
                if not isinstance(account, str) or not account.strip():
                    raise ValueError('Colorado GIS needs a reviewed ERP tax liability')
                remittance_channel = None
                is_dynamic_rate = False
            else:
                account, remittance_channel = _resolve_dynamic_liability(
                    dyn, level, jurisdiction, tax_type, route, legacy_tax_policy,
                )
                if not isinstance(account, str) or not account.strip():
                    raise ColoradoGISPolicyError('Colorado GIS needs a reviewed ERP tax liability',
                                                 reason='gis_liability_unreviewed')
                pinned = (legacy_tax_policy or {}).get('rate_ids', {}).get(row['rate'])
                if pinned is not None:
                    if not isinstance(pinned, str) or not RATE_ID_RE.fullmatch(pinned):
                        raise ColoradoGISPolicyError('Colorado GIS needs a reviewed native Woo rate ID',
                                                     reason='gis_rate_id_unreviewed')
                    rate_id = pinned
                    is_dynamic_rate = False
                elif code not in active_codes:
                    # Fetched only for geography/freight verification (no positive merchandise in this class).
                    continue
                else:
                    rk = rate_key(jurisdiction, tax_type, row['rate'])
                    is_dynamic_rate = True
                    if rate_bindings is None:
                        rate_id = rk
                    else:
                        rate_id = rate_bindings.get(rk)
                        if not isinstance(rate_id, str) or not RATE_ID_RE.fullmatch(rate_id):
                            raise ColoradoGISPolicyError('Colorado GIS needs a verified native Woo rate ID binding',
                                                         reason='gis_rate_id_unreviewed')
                        used_bindings.add(rk)
            if code not in active_codes:
                continue
            rate = dict(level=level, jurisdiction_id=identifier, authority=name,
                        account_head=account, rate_percent=format(amount * 100, 'f'),
                        tax_type=tax_type, native_label=native_label(jurisdiction, name, tax_type, row['rate']))
            if dyn is not None:
                rate.update(
                    location_code=determination['location_code'],
                    effective_date=day,
                    administration_route=route,
                    remittance_channel=remittance_channel,
                    rate_key=rate_key(jurisdiction, tax_type, row['rate']),
                    dynamic=is_dynamic_rate,
                )
            if rate_id in rates and rates[rate_id] != rate:
                raise ColoradoGISPolicyError('Colorado GIS rate ID is ambiguous', reason='gis_rate_id_unreviewed')
            rates[rate_id] = rate
            active.append(rate_id)
        if sum(row.startswith('state:') for row in rows) != 1 or total != fraction(determination['total_rate']):
            raise ValueError('Colorado GIS tax rates do not reconcile by jurisdiction')
        location = (determination['location_code'], rows)
        if common is not None and location != common:
            raise ValueError('Colorado GIS classifications disagree on jurisdiction')
        common = location
        classes[code] = dict(rate_ids=sorted(active), zero_reason='rounded_zero' if active else 'reviewed_exempt')
    if rate_bindings is not None and set(rate_bindings) != used_bindings:
        raise ColoradoGISPolicyError('Unexpected dynamic Colorado rate bindings', reason='gis_rate_id_unreviewed')
    if approved_sets is not None and (not common or '|'.join(sorted(common[1])) not in approved_sets):
        raise ValueError('Exact Colorado jurisdiction set is outside the reviewed cohort')
    shipping = None
    if paid_freight:
        freight = config['optional_freight']
        if not method or method not in freight['methods'] or not freight['pickup_offer_reference'] or not common:
            raise ColoradoGISPolicyError('Positive freight needs reviewed coverage for all jurisdictions',
                                         reason='gis_freight_unreviewed')
        for jurisdiction in common[1]:
            if (authorities.get(jurisdiction) or {}).get('optional_freight_reference'):
                continue
            if dyn is not None and dyn['optional_freight'] is not None:
                df = dyn['optional_freight']
                if jurisdiction in df['authority_references']:
                    continue
                if (jurisdiction not in df['excluded']
                        and observed_routes.get(jurisdiction) in df['allowed_routes']):
                    continue
            raise ColoradoGISPolicyError('Positive freight needs reviewed coverage for all jurisdictions',
                                         reason='gis_freight_unreviewed')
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
    if dyn is not None:
        rule['dynamic_jurisdictions_active'] = True
    if shipping is not None:
        rule['classes']['shipping'] = shipping
        rule['freight_review_reference'] = config['optional_freight']['pickup_offer_reference']
    return rule


def extract_rate_bindings(policy, evidence, address_ref, day, method, item_codes, paid_freight, tax_lines):
    """Bind required dynamic GIS rates to WooCommerce's observed native rate IDs at /verify time."""
    if not dynamic_enabled(policy):
        return None
    unbound = effective_rule(policy, evidence, address_ref, day, method, item_codes, paid_freight, rate_bindings=None)
    dynamic_rates = {rk: row for rk, row in unbound['rates'].items() if row.get('dynamic') is True}
    if not dynamic_rates:
        return None
    pinned_ids = {rid for rid, row in unbound['rates'].items() if row.get('dynamic') is not True}
    by_label = {}
    seen_ids = set()
    for row in tax_lines:
        if not isinstance(row, dict):
            raise ColoradoGISPolicyError('Invalid Woo tax line for dynamic rate binding', reason='gis_rate_id_unreviewed')
        label = row.get('label')
        rid = str(row.get('rate_id', ''))
        if not isinstance(label, str) or not label or not RATE_ID_RE.fullmatch(rid):
            continue
        if label in by_label:
            raise ColoradoGISPolicyError('Duplicate Woo tax label for dynamic rate binding', reason='gis_rate_id_unreviewed')
        by_label[label] = row
    bindings = {}
    for rk, spec in sorted(dynamic_rates.items()):
        matched = by_label.get(spec['native_label'])
        if matched is None:
            raise ColoradoGISPolicyError('Missing native Woo rate ID for dynamic Colorado jurisdiction',
                                         reason='gis_rate_id_unreviewed')
        rid = str(matched['rate_id'])
        if (rid in pinned_ids or rid in seen_ids
                or matched.get('compound') is not False
                or Decimal(str(matched.get('rate_percent'))) != Decimal(spec['rate_percent'])):
            raise ColoradoGISPolicyError('Woo native tax line differs from dynamic Colorado rate',
                                         reason='gis_rate_id_unreviewed')
        seen_ids.add(rid)
        bindings[rk] = rid
    return bindings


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
    return f'{authority} {tax_type} (CO {rate_identity(jurisdiction, tax_type, rate)})'
