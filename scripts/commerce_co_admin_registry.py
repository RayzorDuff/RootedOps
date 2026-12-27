#!/usr/bin/env python3
"""Build, verify and crosswalk the authoritative Colorado administration registry from DR 1002 and SUTS data.

Prevents incomplete registry coverage from silently misclassifying a self-collecting home-rule
municipality as state-administered:
  - Requires complete official DR 1002 (state-administered + self-collecting municipalities) and SUTS
    participating jurisdiction inputs with SHA-256 provenance.
  - Enforces minimum Colorado coverage floors (>=60 self-collecting home-rule cities, >=150
    state-administered statutory municipalities), zero SUTS/DR 1002 orphans, and zero conflicts.
  - Emits explicit municipal (and consolidated city-county) overrides for every self-collecting
    home-rule jurisdiction (`home_rule_suts` vs `home_rule_direct`) plus crosswalk aliases.
  - Seals the registry with a tamper-evident `registry_sha256` verified by `co_gis_policy.py` at runtime.
"""
import argparse
import csv
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
ERP_APP = ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'
if str(ERP_APP) not in sys.path:
    sys.path.insert(0, str(ERP_APP))

from rootedops_commerce.co_gis_policy import (  # noqa: E402
    MIN_AUTHORITATIVE_SELF_COLLECTING,
    MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL,
    authority_id,
    normalized_name,
    registry_seal,
    validate_dynamic_config,
)

DEFAULT_CROSSWALK = ROOT / 'config' / 'co-gis-crosswalk.json'
LOCATION_CODE_RE = re.compile(r'^[0-9]{2}-[0-9]{4}$')
DR1002_URL = 'https://tax.colorado.gov/DR1002'
SUTS_URL = 'https://tax.colorado.gov/SUTS-Jurisdictions'


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_crosswalk(path: Path = DEFAULT_CROSSWALK) -> dict:
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('schema_version') != 1:
        raise ValueError('Crosswalk schema_version=1 required')
    return data


def canonical_authority_key(name: str, crosswalk: dict) -> str:
    norm = normalized_name(name)
    for prefix in crosswalk.get('strip_prefixes', []):
        if norm.startswith(prefix):
            norm = norm[len(prefix):].strip()
    return norm


def _parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or '').strip().lower()
    if text in ('true', 'yes', 'y', '1', 'participating', 'suts', '*'):
        return True
    if text in ('false', 'no', 'n', '0', 'non-participating', 'direct', ''):
        return False
    raise ValueError(f'Unrecognized boolean/participation flag: {value!r}')


def _parse_admin_kind(row: dict) -> str:
    raw = str(
        row.get('administration')
        or row.get('admin_type')
        or row.get('collection_type')
        or row.get('state_collected')
        or ''
    ).strip().lower()
    if raw in ('self_collecting', 'self-collecting', 'home_rule', 'home-rule', 'home_rule_self_collecting', 'no', 'false', 'n'):
        return 'self_collecting'
    if raw in ('state_administered', 'state-administered', 'state_collected', 'state-collected', 'statutory', 'yes', 'true', 'y'):
        return 'state_administered'
    raise ValueError(f'Unrecognized DR 1002 administration classification: {raw!r} for {row!r}')


def _read_tabular(path: Path) -> tuple[bytes, list[dict]]:
    raw = path.read_bytes()
    text = raw.decode('utf-8-sig')
    if path.suffix.lower() == '.json':
        parsed = json.loads(text)
        rows = parsed.get('rows') if isinstance(parsed, dict) else parsed
        if not isinstance(rows, list):
            raise ValueError(f'{path} must contain a JSON list or object with "rows"')
        return raw, rows
    reader = csv.DictReader(text.splitlines())
    if not reader.fieldnames:
        raise ValueError(f'{path} has no CSV header')
    rows = []
    for raw_row in reader:
        cleaned = {str(k).strip().lower().replace(' ', '_'): (v.strip() if isinstance(v, str) else v)
                   for k, v in raw_row.items() if k is not None}
        if any(v for v in cleaned.values()):
            rows.append(cleaned)
    return raw, rows


def _pick_name(row: dict) -> str:
    for key in ('municipality', 'jurisdiction', 'city', 'name', 'authority'):
        val = str(row.get(key) or '').strip()
        if val:
            return val
    raise ValueError(f'Missing authority name in row: {row!r}')


def build_registry(
    dr1002_path: Path,
    suts_path: Path,
    *,
    dr1002_edition: str,
    suts_as_of: str,
    valid_from: str,
    valid_through: str,
    crosswalk_path: Path = DEFAULT_CROSSWALK,
    blocked_jurisdictions: dict | None = None,
    dr1002_url: str = DR1002_URL,
    suts_url: str = SUTS_URL,
) -> tuple[dict, dict]:
    """Compile an authoritative, sealed Colorado administration_registry from official DR 1002 + SUTS files.

    Returns (administration_registry, crosswalk_report).
    """
    start = date.fromisoformat(valid_from)
    stop = date.fromisoformat(valid_through)
    if start.isoformat() != valid_from or stop.isoformat() != valid_through or stop < start:
        raise ValueError('Explicit valid ISO valid_from <= valid_through required')
    if not dr1002_edition.strip() or not suts_as_of.strip():
        raise ValueError('Explicit DR 1002 edition and SUTS as-of date required')

    crosswalk = load_crosswalk(crosswalk_path)
    dr_raw, dr_rows = _read_tabular(dr1002_path)
    suts_raw, suts_rows = _read_tabular(suts_path)

    self_collecting = {}   # canonical_key -> {name, location_codes, counties}
    state_administered = {}  # canonical_key -> {name, location_codes, counties}

    for row in dr_rows:
        level = str(row.get('level') or 'municipal').strip().lower()
        if level in ('city', 'town', 'municipality'):
            level = 'municipal'
        if level != 'municipal':
            continue
        name = _pick_name(row)
        admin = _parse_admin_kind(row)
        canon = canonical_authority_key(name, crosswalk)
        loc_code = str(row.get('location_code') or row.get('code') or '').strip()
        if loc_code and not LOCATION_CODE_RE.fullmatch(loc_code):
            raise ValueError(f'Invalid DR 1002 location_code {loc_code!r} for {name!r}')
        county = str(row.get('county') or '').strip()

        target = self_collecting if admin == 'self_collecting' else state_administered
        other = state_administered if admin == 'self_collecting' else self_collecting
        if canon in other:
            raise ValueError(
                f'Conflicting DR 1002 classification for {name!r}: present in both self-collecting and state-administered sets'
            )
        entry = target.setdefault(canon, {'name': name, 'location_codes': set(), 'counties': set()})
        if loc_code:
            entry['location_codes'].add(loc_code)
        if county:
            entry['counties'].add(county)

    if len(self_collecting) < MIN_AUTHORITATIVE_SELF_COLLECTING:
        raise ValueError(
            f'Incomplete DR 1002 self-collecting coverage: found {len(self_collecting)}, '
            f'require at least {MIN_AUTHORITATIVE_SELF_COLLECTING}'
        )
    if len(state_administered) < MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL:
        raise ValueError(
            f'Incomplete DR 1002 state-administered municipal coverage: found {len(state_administered)}, '
            f'require at least {MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL}'
        )

    suts_participating = set()
    suts_non_participating = set()
    for row in suts_rows:
        raw_name = _pick_name(row)
        # CDOR SUTS list marks self-collecting home-rule municipalities with trailing '*'.
        starred = raw_name.endswith('*')
        clean_name = raw_name.rstrip('*').strip()
        canon = canonical_authority_key(clean_name, crosswalk)
        if 'participating' in row or 'suts_participating' in row or 'status' in row:
            participates = _parse_bool(
                row.get('participating')
                if 'participating' in row
                else (row.get('suts_participating') if 'suts_participating' in row else row.get('status'))
            )
        else:
            participates = True

        # Ignore state-administered statutory rows if an operator exports the full SUTS table,
        # but fail closed on any unrecognized/misspelled home-rule city!
        if canon in state_administered and not starred:
            continue
        if canon not in self_collecting:
            raise ValueError(
                f'SUTS entry {raw_name!r} (canonical {canon!r}) does not match any DR 1002 self-collecting municipality'
            )
        if participates:
            suts_participating.add(canon)
        else:
            suts_non_participating.add(canon)

    overlap = suts_participating & suts_non_participating
    if overlap:
        raise ValueError(f'Conflicting SUTS participation flags for: {sorted(overlap)}')
    if not suts_participating:
        raise ValueError('SUTS input contains zero participating self-collecting municipalities')

    overrides = {}
    alias_override_count = 0
    suts_count = 0
    direct_count = 0
    crosswalk_entries = []
    consolidated = set(crosswalk.get('consolidated_city_counties', []))
    municipal_aliases = crosswalk.get('municipal_aliases', {})

    for canon in sorted(self_collecting):
        info = self_collecting[canon]
        route = 'home_rule_suts' if canon in suts_participating else 'home_rule_direct'
        if route == 'home_rule_suts':
            suts_count += 1
        else:
            direct_count += 1

        primary_name = info['name']
        primary_key = f'municipal:{authority_id(primary_name)}'
        if primary_key in overrides:
            raise ValueError(f'GIS authority_id collision on {primary_key} ({primary_name})')
        overrides[primary_key] = {'route': route, 'name': primary_name}

        candidate_aliases = list(municipal_aliases.get(canon, []))
        # Also include stripped canonical display if DR 1002 had "City of ..." or "Town of ..."
        if normalized_name(primary_name) != canon:
            candidate_aliases.append(canon.title())
        added_aliases = []
        for alias in candidate_aliases:
            alias_key = f'municipal:{authority_id(alias)}'
            if alias_key == primary_key:
                continue
            if alias_key in overrides:
                if overrides[alias_key]['route'] != route:
                    raise ValueError(f'Alias collision with conflicting route for {alias!r}')
                continue
            overrides[alias_key] = {'route': route, 'name': alias}
            alias_override_count += 1
            added_aliases.append({'key': alias_key, 'name': alias})

        # Consolidated city-counties (Denver, Broomfield) may also appear at county level in GIS results.
        county_keys = []
        if canon in consolidated:
            for cname in dict.fromkeys([primary_name, *candidate_aliases]):
                ckey = f'county:{authority_id(cname)}'
                if ckey not in overrides:
                    overrides[ckey] = {'route': route, 'name': cname}
                    county_keys.append({'key': ckey, 'name': cname})

        crosswalk_entries.append({
            'canonical': canon,
            'official_name': primary_name,
            'gis_key': primary_key,
            'route': route,
            'location_codes': sorted(info['location_codes']),
            'aliases': added_aliases,
            'consolidated_county_keys': county_keys,
        })

    # Also build state-administered crosswalk audit records (NOT added to overrides; resolved via default_by_level).
    state_admin_entries = []
    for canon in sorted(state_administered):
        info = state_administered[canon]
        gis_key = f'municipal:{authority_id(info["name"])}'
        if gis_key in overrides:
            raise ValueError(f'State-administered municipality {info["name"]!r} collides with home-rule override {gis_key}')
        state_admin_entries.append({
            'canonical': canon,
            'official_name': info['name'],
            'gis_key': gis_key,
            'route': 'state_administered',
            'location_codes': sorted(info['location_codes']),
        })

    blocked = dict(blocked_jurisdictions or {})
    registry = {
        'schema_version': 1,
        'source_reference': f'CDOR DR 1002 ({dr1002_edition}) & SUTS Participating Jurisdictions ({suts_as_of})',
        'sources': {
            'dr1002': {
                'url': dr1002_url,
                'edition': dr1002_edition,
                'sha256': sha256_bytes(dr_raw),
                'record_count': len(dr_rows),
            },
            'suts': {
                'url': suts_url,
                'edition': suts_as_of,
                'sha256': sha256_bytes(suts_raw),
                'record_count': len(suts_rows),
            },
        },
        'valid_from': valid_from,
        'valid_through': valid_through,
        'default_by_level': {
            'state': 'state_administered',
            'county': 'state_administered',
            'municipal': 'state_administered',
            'special_district': 'state_administered',
        },
        'overrides': overrides,
        'blocked_jurisdictions': blocked,
        'completeness': {
            'mode': 'authoritative_complete',
            'self_collecting_total': len(self_collecting),
            'home_rule_suts_count': suts_count,
            'home_rule_direct_count': direct_count,
            'state_administered_municipal_count': len(state_administered),
            'alias_override_count': alias_override_count,
        },
    }
    registry['registry_sha256'] = registry_seal(registry)

    # Self-verify against the exact runtime contract before returning.
    validate_dynamic_config(
        {
            'enabled': True,
            'version': 1,
            'review_reference': 'registry-self-check',
            'require_authoritative_registry': True,
            'collection_scope': {
                'state': 'CO',
                'allowed_levels': ['state', 'county', 'municipal', 'special_district'],
                'allowed_tax_types': ['Sales', 'Grocery'],
                'require_state_row': True,
            },
            'administration_registry': registry,
            'liability_routing': {
                'by_route': {
                    'state_administered': {
                        'account_head': 'Self-Check Liability',
                        'remittance_channel': 'colorado_dor_suts',
                    }
                }
            },
        },
        valid_from,
    )

    report = {
        'registry_sha256': registry['registry_sha256'],
        'valid_from': valid_from,
        'valid_through': valid_through,
        'completeness': registry['completeness'],
        'self_collecting_crosswalk': crosswalk_entries,
        'state_administered_sample_count': len(state_admin_entries),
        'state_administered_crosswalk': state_admin_entries,
    }
    return registry, report


def verify_crosswalk_probes(registry: dict, probes: list[dict], *, as_of: str | None = None) -> dict:
    """Validate sanitized Colorado GIS provider probes against a compiled administration_registry.

    Each probe contains `location_code`, `taxes` (provider rows with level/id/name), and optional
    `expected_routes` ({level:id -> route} or {name -> route}). Fails closed on hash mismatch or
    route disagreement.
    """
    day = as_of or registry['valid_from']
    validate_dynamic_config(
        {
            'enabled': True,
            'version': 1,
            'review_reference': 'probe-crosswalk-verify',
            'require_authoritative_registry': True,
            'collection_scope': {
                'state': 'CO',
                'allowed_levels': ['state', 'county', 'municipal', 'special_district'],
                'allowed_tax_types': ['Sales', 'Grocery'],
                'require_state_row': True,
            },
            'administration_registry': registry,
            'liability_routing': {
                'by_route': {
                    'state_administered': {
                        'account_head': 'Self-Check Liability',
                        'remittance_channel': 'colorado_dor_suts',
                    }
                }
            },
        },
        day,
    )
    overrides = registry['overrides']
    defaults = registry['default_by_level']
    results = []
    failures = []
    for idx, probe in enumerate(probes):
        loc = probe.get('location_code', f'probe-{idx}')
        expected = probe.get('expected_routes') or {}
        resolved_rows = []
        for row in probe.get('taxes', []):
            level, name = row['level'], row['name']
            observed_id = row.get('id') or authority_id(name)
            computed_id = authority_id(name)
            if observed_id != computed_id:
                failures.append(f'{loc}: provider id {observed_id} != sha256(normalized({name!r}))={computed_id}')
                continue
            jkey = f'{level}:{observed_id}'
            override = overrides.get(jkey)
            if override is not None:
                route = override['route'] if isinstance(override, dict) else override
                if isinstance(override, dict) and override.get('name') and override['name'] != name:
                    failures.append(f'{loc}: override name {override["name"]!r} != provider {name!r} for {jkey}')
            else:
                route = defaults[level]
            exp_route = expected.get(jkey) or expected.get(name)
            if exp_route is not None and exp_route != route:
                failures.append(f'{loc}: {name} ({jkey}) resolved to {route!r}, expected {exp_route!r}')
            resolved_rows.append({'jurisdiction': jkey, 'name': name, 'level': level, 'route': route})
        results.append({'location_code': loc, 'authorities': resolved_rows})
    return {'ok': not failures, 'registry_sha256': registry['registry_sha256'], 'probes': results, 'failures': failures}


def _atomic_write_private(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write('\n')
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    p_build = sub.add_parser('build', help='Compile sealed administration_registry JSON from official DR 1002 & SUTS files')
    p_build.add_argument('--dr1002', type=Path, required=True)
    p_build.add_argument('--suts', type=Path, required=True)
    p_build.add_argument('--dr1002-edition', required=True, help='e.g. 2026-07-01')
    p_build.add_argument('--suts-as-of', required=True, help='e.g. 2026-12-27')
    p_build.add_argument('--valid-from', required=True, help='ISO effective start date')
    p_build.add_argument('--valid-through', required=True, help='ISO effective end date (e.g. 2026-12-31 or 2027-06-30)')
    p_build.add_argument('--crosswalk', type=Path, default=DEFAULT_CROSSWALK)
    p_build.add_argument('--output', type=Path, required=True)
    p_build.add_argument('--report-output', type=Path)

    p_verify = sub.add_parser('verify', help='Verify a compiled administration_registry seal and completeness bounds')
    p_verify.add_argument('--registry', type=Path, required=True)
    p_verify.add_argument('--as-of', required=True)

    p_probe = sub.add_parser('crosswalk-check', help='Verify sanitized GIS probe determinations against a compiled registry')
    p_probe.add_argument('--registry', type=Path, required=True)
    p_probe.add_argument('--probes', type=Path, required=True)
    p_probe.add_argument('--as-of')

    args = parser.parse_args(argv)
    if args.command == 'build':
        registry, report = build_registry(
            args.dr1002,
            args.suts,
            dr1002_edition=args.dr1002_edition,
            suts_as_of=args.suts_as_of,
            valid_from=args.valid_from,
            valid_through=args.valid_through,
            crosswalk_path=args.crosswalk,
        )
        _atomic_write_private(args.output, registry)
        if args.report_output:
            _atomic_write_private(args.report_output, report)
        print(json.dumps({
            'status': 'built',
            'output': str(args.output),
            'registry_sha256': registry['registry_sha256'],
            'completeness': registry['completeness'],
        }, indent=2))
        return 0

    registry = json.loads(args.registry.read_text(encoding='utf-8'))
    if args.command == 'verify':
        validate_dynamic_config(
            {
                'enabled': True, 'version': 1, 'review_reference': 'cli-verify',
                'require_authoritative_registry': True,
                'collection_scope': {
                    'state': 'CO', 'allowed_levels': ['state', 'county', 'municipal', 'special_district'],
                    'allowed_tax_types': ['Sales', 'Grocery'], 'require_state_row': True,
                },
                'administration_registry': registry,
                'liability_routing': {'by_route': {'state_administered': {
                    'account_head': 'Verify Placeholder', 'remittance_channel': 'colorado_dor_suts'}}},
            },
            args.as_of,
        )
        print(json.dumps({
            'status': 'verified',
            'registry_sha256': registry['registry_sha256'],
            'valid_from': registry['valid_from'],
            'valid_through': registry['valid_through'],
            'completeness': registry['completeness'],
        }, indent=2))
        return 0

    probes = json.loads(args.probes.read_text(encoding='utf-8'))
    result = verify_crosswalk_probes(registry, probes, as_of=args.as_of)
    print(json.dumps(result, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
