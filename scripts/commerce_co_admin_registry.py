#!/usr/bin/env python3
"""Build, normalize, verify and crosswalk the authoritative Colorado administration registry from official CDOR DR 1002, SUTS and Tax Memo data.

Prevents incomplete registry coverage or unmatched GIS identities from silently misclassifying a
self-collecting home-rule municipality as state-administered:
  - Parses official CDOR DR 1002 spreadsheets (`.xlsx`), official SUTS jurisdiction pages (`.html`),
    and optional CDOR effective-date tax change memos (`.docx`) directly, as well as normalized
    `.csv` / `.json` inputs, recording SHA-256 provenance for every source.
  - Reconciles the complete official municipality lists across DR 1002 and SUTS with zero
    unmatched SUTS home-rule orphans, zero unresolved classification conflicts, and explicit
    crosswalk aliases.
  - Emits explicit `overrides` for BOTH every self-collecting home-rule municipality
    (`home_rule_suts` vs `home_rule_direct`, plus consolidated city-county keys) AND every
    state-administered Colorado municipality (`state_administered`), setting
    `default_by_level.municipal = "unmatched"` so any unrecognized or drifted municipal GIS
    identity fails closed with `gis_authority_unmatched`.
  - Seals the registry with a tamper-evident `registry_sha256` verified by `co_gis_policy.py` at runtime.
"""
import argparse
import csv
from datetime import date
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ERP_APP = ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'
if str(ERP_APP) not in sys.path:
    sys.path.insert(0, str(ERP_APP))

from rootedops_commerce.co_gis_policy import (  # noqa: E402
    MIN_AUTHORITATIVE_SELF_COLLECTING,
    MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL,
    authority_id,
    lookup_registry_override,
    normalized_name,
    registry_seal,
    validate_dynamic_config,
)

DEFAULT_CROSSWALK = ROOT / 'config' / 'co-gis-crosswalk.json'
LOCATION_CODE_RE = re.compile(r'^[0-9]{2}-[0-9]{4}$')
RAW_SIX_DIGIT_RE = re.compile(r'^[0-9]{6}$')
DR1002_URL = 'https://tax.colorado.gov/DR1002'
SUTS_URL = 'https://tax.colorado.gov/SUTS-Jurisdictions'
TAX_MEMO_URL = 'https://tax.colorado.gov/sales-tax-rate-changes'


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


def _format_location_code(raw: str) -> str:
    clean = str(raw or '').strip()
    if not clean:
        return ''
    if LOCATION_CODE_RE.fullmatch(clean):
        return clean
    if RAW_SIX_DIGIT_RE.fullmatch(clean):
        return f'{clean[:2]}-{clean[2:]}'
    raise ValueError(f'Invalid DR 1002 location_code {raw!r}')


def _title_display(name: str) -> str:
    """Format an ALL-CAPS CDOR municipality string into clean title case while preserving abbreviations."""
    if not name.isupper():
        return name
    parts = []
    for tok in name.split():
        if tok in ('MT.', 'MT', 'ST.', 'ST'):
            parts.append(tok.title())
        elif '/' in tok:
            parts.append('/'.join(p.capitalize() for p in tok.split('/')))
        elif '-' in tok:
            parts.append('-'.join(p.capitalize() for p in tok.split('-')))
        else:
            parts.append(tok.capitalize())
    return ' '.join(parts)


def _clean_xlsx_location_name(raw_loc: str, crosswalk: dict) -> str:
    rules = crosswalk.get('dr1002_xlsx_name_rules') or {}
    renames = rules.get('exact_renames') or {}
    s = re.sub(r'\s+', ' ', raw_loc.strip())
    if s.upper() in renames:
        return renames[s.upper()]
    if rules.get('strip_parentheticals', True):
        s = re.sub(r'\s*\([^)]*\)', '', s).strip()
    # Apply longest-first suffix stripping until stable.
    suffixes = rules.get('strip_suffixes') or []
    changed = True
    while changed:
        changed = False
        upper = s.upper()
        for suffix in suffixes:
            if upper.endswith(suffix.upper()):
                s = s[:len(s) - len(suffix)].strip()
                changed = True
                break
    s = re.sub(r'\s+', ' ', s).strip()
    if s.upper() in renames:
        return renames[s.upper()]
    return _title_display(s)


def _read_xlsx_sheet_rows(path: Path) -> list[list[str]]:
    ns = {'main': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(path) as zf:
        sst = []
        if 'xl/sharedStrings.xml' in zf.namelist():
            root = ET.fromstring(zf.read('xl/sharedStrings.xml'))
            for si in root.findall('main:si', ns):
                sst.append(''.join(t.text or '' for t in si.findall('.//main:t', ns)))
        wb = ET.fromstring(zf.read('xl/workbook.xml'))
        rels = ET.fromstring(zf.read('xl/_rels/workbook.xml.rels'))
        rel_map = {r.attrib['Id']: r.attrib['Target'] for r in rels}
        target_path = None
        for sh in wb.findall('.//main:sheet', ns):
            sname = sh.attrib.get('name', '').strip().lower()
            rid = sh.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']
            if sname == 'by name' or target_path is None:
                target_path = 'xl/' + rel_map[rid].lstrip('/')
                if sname == 'by name':
                    break
        if not target_path:
            raise ValueError(f'{path} contains no worksheets')
        root = ET.fromstring(zf.read(target_path))
        rows = []
        for row in root.findall('.//main:sheetData/main:row', ns):
            vals = {}
            for c in row.findall('main:c', ns):
                m = re.match(r'([A-Z]+)', c.attrib['r'])
                if not m:
                    continue
                col_idx = 0
                for ch in m.group(1):
                    col_idx = col_idx * 26 + (ord(ch) - ord('A') + 1)
                col_idx -= 1
                t = c.attrib.get('t', '')
                v = c.find('main:v', ns)
                if t == 's' and v is not None:
                    val = sst[int(v.text)]
                elif t == 'inlineStr':
                    val = ''.join(x.text or '' for x in c.findall('.//main:t', ns))
                elif v is not None and v.text is not None:
                    val = v.text
                else:
                    val = ''
                vals[col_idx] = val.strip()
            if vals:
                max_c = max(vals)
                rows.append([vals.get(i, '') for i in range(max_c + 1)])
    return rows


def parse_dr1002_xlsx(path: Path, crosswalk: dict) -> tuple[bytes, list[dict], list[str]]:
    """Parse official CDOR Colorado_Jurisdiction_Codes_Rates_*.xlsx directly into normalized rows.

    Returns (raw_bytes, normalized_rows, audit_notes).
    """
    raw = path.read_bytes()
    sheet_rows = _read_xlsx_sheet_rows(path)
    if len(sheet_rows) < 2:
        raise ValueError(f'{path} has no data rows')
    header = [re.sub(r'\s+', ' ', h).strip().lower() for h in sheet_rows[0]]
    try:
        loc_col = next(i for i, h in enumerate(header) if 'location code' in h)
        code_col = next(i for i, h in enumerate(header) if 'jurisdiction' in h and 'code' in h)
        county_col = next(i for i, h in enumerate(header) if h == 'county')
        sc_col = next(i for i, h in enumerate(header) if 'self' in h and 'home rule' in h)
        first_tt_col = next(i for i, h in enumerate(header) if h == 'tax type')
    except StopIteration as err:
        raise ValueError(f'{path} does not match official CDOR DR 1002 XLSX columns: {header[:10]}') from err

    rules = crosswalk.get('dr1002_xlsx_name_rules') or {}
    skip_prefixes = tuple(p.upper() for p in rules.get('skip_prefixes', ['UNINCORPORATED']))

    notes = []
    # Collect all rows with a City tax first; resolve sub-row blanks safely (self_collecting dominates).
    raw_city_entries = []
    sc_canonicals = set()
    for row in sheet_rows[1:]:
        loc = row[loc_col].strip() if len(row) > loc_col else ''
        if not loc:
            continue
        code = _format_location_code(row[code_col] if len(row) > code_col else '')
        county = re.sub(r'\s*\([^)]*\)', '', row[county_col]).strip() if len(row) > county_col else ''
        sc_flag = row[sc_col].strip() if len(row) > sc_col else ''
        tax_types = [
            row[i].strip() for i in range(first_tt_col, len(row), 3)
            if i < len(row) and row[i].strip()
        ]
        has_city = any(t.lower() == 'city' for t in tax_types)

        if not has_city:
            if sc_flag:
                if loc.upper().startswith(skip_prefixes):
                    notes.append(
                        f'Ignored non-municipal DR 1002 row {code} ({loc!r}) marked {sc_flag!r} without City tax'
                    )
                    continue
                raise ValueError(
                    f'Unexpected non-city DR 1002 row marked self-collected: {code} {loc!r} ({tax_types})'
                )
            continue

        if loc.upper().startswith(skip_prefixes):
            raise ValueError(f'Unexpected UNINCORPORATED row carrying City tax: {code} {loc!r}')

        clean_name = _clean_xlsx_location_name(loc, crosswalk)
        canon = canonical_authority_key(clean_name, crosswalk)
        is_sc = bool(sc_flag)
        if is_sc:
            sc_canonicals.add(canon)
        raw_city_entries.append({
            'municipality': clean_name,
            'canonical': canon,
            'location_code': code,
            'county': _title_display(county) if county else '',
            'is_sc': is_sc,
            'raw_location_code': loc,
        })

    normalized_rows = []
    for item in raw_city_entries:
        is_sc = item['is_sc']
        if not is_sc and item['canonical'] in sc_canonicals:
            is_sc = True
            notes.append(
                f"Sub-row {item['location_code']} ({item['raw_location_code']!r}) had blank Self Collected flag "
                f"in CDOR XLSX; preserved self_collecting from primary municipality {item['municipality']!r}"
            )
        normalized_rows.append({
            'municipality': item['municipality'],
            'location_code': item['location_code'],
            'county': item['county'],
            'administration': 'self_collecting' if is_sc else 'state_administered',
            'level': 'municipal',
        })
    return raw, normalized_rows, notes


class _SutsHtmlParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_main = False
        self.section = None
        self.in_tag = None
        self.buf = []
        self.combined = []
        self.municipalities = []
        self.use_tax_home_rule = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == 'main' or d.get('role') == 'main':
            self.in_main = True
        if self.in_main and tag in ('h2', 'h3', 'h6', 'li'):
            self.in_tag = tag
            self.buf = []

    def handle_endtag(self, tag):
        if tag == 'main':
            self.in_main = False
        if self.in_tag == tag:
            text = re.sub(r'\s+', ' ', ''.join(self.buf).replace('\xa0', ' ')).strip()
            if tag == 'h2':
                if text == 'Sales Tax':
                    self.section = 'sales'
                elif text.startswith('Use Tax Participating'):
                    self.section = 'use_tax_hr'
                else:
                    self.section = 'other'
            elif tag == 'h3':
                if text == 'Combined City & County Jurisdictions':
                    self.section = 'combined'
                elif text == 'Municipalities':
                    self.section = 'municipalities'
                elif text in ('Counties', 'Special Districts'):
                    self.section = text.lower()
            elif tag == 'h6' and self.section == 'combined' and text:
                self.combined.append(text)
            elif tag == 'li' and text:
                if self.section == 'municipalities':
                    self.municipalities.append(text)
                elif self.section == 'use_tax_hr':
                    self.use_tax_home_rule.append(text)
            self.in_tag = None
            self.buf = []

    def handle_data(self, data):
        if self.in_tag:
            self.buf.append(data)


def parse_suts_html(path: Path, crosswalk: dict) -> tuple[bytes, list[dict]]:
    """Parse official CDOR https://tax.colorado.gov/SUTS-Jurisdictions HTML into normalized rows."""
    raw = path.read_bytes()
    parser = _SutsHtmlParser()
    parser.feed(raw.decode('utf-8', errors='strict'))
    if not parser.municipalities:
        raise ValueError(f'{path} did not contain SUTS Sales Tax Municipalities list')

    renames = {k.upper(): v for k, v in (crosswalk.get('suts_html_renames') or {}).items()}
    use_hr_norm = {
        renames.get(re.sub(r'\s+', ' ', n).strip().upper(), n).strip().upper()
        for n in parser.use_tax_home_rule
    }

    rows = []
    seen = set()
    for name in parser.combined:
        clean = renames.get(name.upper(), name)
        key = clean.upper()
        if key not in seen:
            seen.add(key)
            rows.append({'jurisdiction': f'{clean}*', 'participating': 'yes', 'suts_section': 'combined_city_county'})

    for raw_item in parser.municipalities:
        cleaned = re.sub(r'\s*\*coming soon.*$', '', raw_item, flags=re.I).strip()
        starred = cleaned.endswith('*')
        base = cleaned.rstrip('*').strip()
        base = renames.get(base.upper(), base)
        key = base.upper()
        if key not in seen:
            seen.add(key)
            rows.append({
                'jurisdiction': f'{base}*' if starred else base,
                'participating': 'yes',
                'suts_section': 'sales_tax_municipalities',
            })
    return raw, rows


def parse_tax_memo_docx(path: Path, crosswalk: dict) -> tuple[bytes, dict]:
    """Parse an official CDOR Tax_Memo_*.docx (LOCAL TAX CHANGES – EFFECTIVE – MM/DD/YYYY).

    Extracts municipal administration transitions:
      - `to_state_administered`: municipalities moving from self-collected to state-collected (e.g. Gypsum)
        or newly instituting a state-collected city sales tax (e.g. Sugar City).
      - `to_self_collecting`: any municipality newly listed as self-collecting sales tax (not lodging-only).
    """
    raw = path.read_bytes()
    ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read('word/document.xml'))
    body = root.find('w:body', ns)
    if body is None:
        raise ValueError(f'{path} has no Word document body')

    section = None
    subject = ''
    memo_date = ''
    to_state_administered = []
    new_state_municipalities = []
    self_collected_sales_cities = []
    total_table_rows = 0

    for child in body:
        tag = child.tag.split('}')[-1]
        if tag == 'p':
            txt = re.sub(r'\s+', ' ', ''.join(t.text or '' for t in child.findall('.//w:t', ns))).strip()
            upper = txt.upper()
            if upper.startswith('SUBJECT:'):
                subject = txt
            elif upper.startswith('DATE:'):
                memo_date = txt
            elif upper == 'STATE COLLECTED':
                section = 'state_collected'
            elif upper == 'SELF-COLLECTED':
                section = 'self_collected'
            elif upper == 'SPECIAL DISTRICTS':
                section = 'special_districts'
            elif upper.startswith('EXEMPTIONS'):
                section = 'other'
        elif tag == 'tbl':
            tbl_rows = []
            for tr in child.findall('w:tr', ns):
                cells = [
                    re.sub(
                        r'\s+', ' ',
                        ' '.join(''.join(t.text or '' for t in p.findall('.//w:t', ns)).strip()
                                 for p in tc.findall('.//w:p', ns)).strip()
                    )
                    for tc in tr.findall('w:tc', ns)
                ]
                if any(cells):
                    tbl_rows.append(cells)
            if not tbl_rows:
                continue
            hdr = tbl_rows[0][0].strip().lower()
            if hdr != 'city tax':
                total_table_rows += max(0, len(tbl_rows) - 1)
                continue
            for r in tbl_rows[1:]:
                total_table_rows += 1
                label = r[0].strip()
                m = re.match(r'^([^(]+?)(?:\s*\(([^)]*)\))?$', label)
                if not m:
                    continue
                city_raw = m.group(1).strip()
                note = (m.group(2) or '').strip().lower()
                # Normalize "Pueblo City" -> "Pueblo" if needed while preserving official names
                city_name = re.sub(r'\s+City$', '', city_raw) if city_raw.lower() == 'pueblo city' else city_raw
                canon = canonical_authority_key(city_name, crosswalk)
                if section == 'state_collected':
                    if 'state collected' in note:
                        to_state_administered.append({'name': city_name, 'canonical': canon, 'note': label})
                    elif 'new tax district' in note:
                        new_state_municipalities.append({'name': city_name, 'canonical': canon, 'note': label})
                elif section == 'self_collected':
                    # Lodging-only taxes are separate from general retail sales tax administration.
                    if 'lodging' in note:
                        continue
                    self_collected_sales_cities.append({'name': city_name, 'canonical': canon, 'note': label})

    return raw, {
        'subject': subject,
        'memo_date': memo_date,
        'record_count': total_table_rows,
        'to_state_administered': to_state_administered,
        'new_state_municipalities': new_state_municipalities,
        'self_collected_sales_cities': self_collected_sales_cities,
    }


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


def _load_dr1002(path: Path, crosswalk: dict) -> tuple[bytes, list[dict], list[str]]:
    if path.suffix.lower() == '.xlsx':
        return parse_dr1002_xlsx(path, crosswalk)
    raw, rows = _read_tabular(path)
    return raw, rows, []


def _load_suts(path: Path, crosswalk: dict) -> tuple[bytes, list[dict]]:
    if path.suffix.lower() in ('.html', '.htm'):
        return parse_suts_html(path, crosswalk)
    return _read_tabular(path)


def _pick_name(row: dict) -> str:
    for key in ('municipality', 'jurisdiction', 'city', 'name', 'authority'):
        val = str(row.get(key) or '').strip()
        if val:
            return val
    raise ValueError(f'Missing authority name in row: {row!r}')


def _collect_sets(dr_rows: list[dict], suts_rows: list[dict], crosswalk: dict, *, memo_delta: dict | None = None):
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
        loc_code = _format_location_code(row.get('location_code') or row.get('code') or '')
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

    applied_transitions = []
    if memo_delta:
        for item in memo_delta.get('to_state_administered', []):
            canon = item['canonical']
            if canon in self_collecting:
                moved = self_collecting.pop(canon)
                state_administered[canon] = moved
                applied_transitions.append(f"{moved['name']}: self_collecting -> state_administered ({item['note']})")
            elif canon not in state_administered:
                state_administered[canon] = {'name': item['name'], 'location_codes': set(), 'counties': set()}
                applied_transitions.append(f"{item['name']}: added state_administered ({item['note']})")
        for item in memo_delta.get('new_state_municipalities', []):
            canon = item['canonical']
            if canon in self_collecting:
                raise ValueError(f"Tax memo lists new state-collected municipality {item['name']!r} already marked self-collecting")
            if canon not in state_administered:
                state_administered[canon] = {'name': item['name'], 'location_codes': set(), 'counties': set()}
                applied_transitions.append(f"{item['name']}: new state_administered city tax ({item['note']})")
        for item in memo_delta.get('self_collected_sales_cities', []):
            canon = item['canonical']
            if canon in state_administered:
                moved = state_administered.pop(canon)
                self_collecting[canon] = moved
                applied_transitions.append(f"{moved['name']}: state_administered -> self_collecting ({item['note']})")
            elif canon not in self_collecting:
                raise ValueError(
                    f"Tax memo lists unrecognized self-collecting sales-tax municipality {item['name']!r}"
                )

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
    suts_state_matched = set()
    for row in suts_rows:
        raw_name = _pick_name(row)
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

        # State-administered municipalities also appear on CDOR's SUTS page (and a city transitioning
        # via a newer Tax Memo such as Gypsum may still carry '*' on the pre-effective SUTS HTML).
        if canon in state_administered:
            if not starred or (memo_delta and any(x['canonical'] == canon for x in memo_delta.get('to_state_administered', []))):
                suts_state_matched.add(canon)
                continue
            raise ValueError(
                f'SUTS home-rule entry {raw_name!r} conflicts with state-administered DR 1002 classification'
            )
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

    return self_collecting, state_administered, suts_participating, suts_state_matched, applied_transitions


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
    tax_memo_path: Path | None = None,
    tax_memo_edition: str | None = None,
    tax_memo_url: str = TAX_MEMO_URL,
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
    dr_raw, dr_rows, dr_notes = _load_dr1002(dr1002_path, crosswalk)
    suts_raw, suts_rows = _load_suts(suts_path, crosswalk)
    memo_raw, memo_delta = (None, None)
    if tax_memo_path is not None:
        if not (tax_memo_edition and tax_memo_edition.strip()):
            raise ValueError('--tax-memo-edition is required when --tax-memo is provided')
        memo_raw, memo_delta = parse_tax_memo_docx(tax_memo_path, crosswalk)

    self_collecting, state_administered, suts_participating, suts_state_matched, transitions = _collect_sets(
        dr_rows, suts_rows, crosswalk, memo_delta=memo_delta,
    )

    overrides = {}
    alias_override_count = 0
    suts_count = 0
    direct_count = 0
    crosswalk_entries = []
    state_admin_entries = []
    consolidated = set(crosswalk.get('consolidated_city_counties', []))
    municipal_aliases = crosswalk.get('municipal_aliases', {})

    def _add_municipal_with_aliases(canon: str, info: dict, route: str) -> tuple[str, list[dict], list[dict]]:
        nonlocal alias_override_count
        primary_name = info['name']
        primary_key = f'municipal:{authority_id(primary_name)}'
        if primary_key in overrides:
            raise ValueError(f'GIS authority_id collision on {primary_key} ({primary_name})')
        overrides[primary_key] = {'route': route, 'name': primary_name}

        candidate_aliases = list(municipal_aliases.get(canon, []))
        if normalized_name(primary_name) != canon:
            candidate_aliases.append(_title_display(canon))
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

        county_keys = []
        if canon in consolidated:
            for cname in dict.fromkeys([primary_name, *candidate_aliases]):
                ckey = f'county:{authority_id(cname)}'
                if ckey not in overrides:
                    overrides[ckey] = {'route': route, 'name': cname}
                    county_keys.append({'key': ckey, 'name': cname})
        return primary_key, added_aliases, county_keys

    for canon in sorted(self_collecting):
        info = self_collecting[canon]
        route = 'home_rule_suts' if canon in suts_participating else 'home_rule_direct'
        if route == 'home_rule_suts':
            suts_count += 1
        else:
            direct_count += 1
        primary_key, added_aliases, county_keys = _add_municipal_with_aliases(canon, info, route)
        crosswalk_entries.append({
            'canonical': canon,
            'official_name': info['name'],
            'gis_key': primary_key,
            'route': route,
            'location_codes': sorted(info['location_codes']),
            'aliases': added_aliases,
            'consolidated_county_keys': county_keys,
        })

    for canon in sorted(state_administered):
        info = state_administered[canon]
        primary_key, added_aliases, _ = _add_municipal_with_aliases(canon, info, 'state_administered')
        state_admin_entries.append({
            'canonical': canon,
            'official_name': info['name'],
            'gis_key': primary_key,
            'route': 'state_administered',
            'location_codes': sorted(info['location_codes']),
            'aliases': added_aliases,
        })

    sources = {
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
    }
    source_ref = f'CDOR DR 1002 ({dr1002_edition}) & SUTS Participating Jurisdictions ({suts_as_of})'
    if memo_raw is not None and memo_delta is not None:
        sources['tax_memo'] = {
            'url': tax_memo_url,
            'edition': tax_memo_edition,
            'sha256': sha256_bytes(memo_raw),
            'record_count': memo_delta['record_count'],
            'transitions': transitions,
        }
        source_ref += f' + CDOR Tax Memo ({tax_memo_edition})'

    blocked = dict(blocked_jurisdictions or {})
    registry = {
        'schema_version': 1,
        'source_reference': source_ref,
        'sources': sources,
        'valid_from': valid_from,
        'valid_through': valid_through,
        'default_by_level': {
            'state': 'state_administered',
            'county': 'state_administered',
            'municipal': 'unmatched',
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
                        'remittance_channel': 'colorado_revenue_online',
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
        'suts_state_administered_overlap_count': len(suts_state_matched),
        'tax_memo_transitions': transitions,
        'audit_notes': dr_notes,
        'self_collecting_crosswalk': crosswalk_entries,
        'state_administered_sample_count': len(state_admin_entries),
        'state_administered_crosswalk': state_admin_entries,
    }
    return registry, report


def verify_registry_against_official_lists(
    registry: dict,
    *,
    as_of: str,
    dr1002_path: Path | None = None,
    suts_path: Path | None = None,
    tax_memo_path: Path | None = None,
    crosswalk_path: Path = DEFAULT_CROSSWALK,
) -> dict:
    """Verify a compiled registry's integrity seal AND optionally reconcile every entry against official lists."""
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
                'account_head': 'Verify Placeholder', 'remittance_channel': 'colorado_revenue_online'}}},
        },
        as_of,
    )
    reconciled = None
    if dr1002_path is not None and suts_path is not None:
        crosswalk = load_crosswalk(crosswalk_path)
        _, dr_rows, _ = _load_dr1002(dr1002_path, crosswalk)
        _, suts_rows = _load_suts(suts_path, crosswalk)
        memo_delta = parse_tax_memo_docx(tax_memo_path, crosswalk)[1] if tax_memo_path else None
        self_collecting, state_administered, suts_participating, _, _ = _collect_sets(
            dr_rows, suts_rows, crosswalk, memo_delta=memo_delta,
        )
        mismatches = []
        overrides = registry['overrides']
        for canon, info in sorted(self_collecting.items()):
            expected = 'home_rule_suts' if canon in suts_participating else 'home_rule_direct'
            actual = lookup_registry_override(overrides, 'municipal', f"municipal:{authority_id(info['name'])}", info['name'])
            if actual != expected:
                mismatches.append(f"self-collecting {info['name']}: expected {expected}, got {actual}")
        for canon, info in sorted(state_administered.items()):
            actual = lookup_registry_override(overrides, 'municipal', f"municipal:{authority_id(info['name'])}", info['name'])
            if actual != 'state_administered':
                mismatches.append(f"state-administered {info['name']}: expected state_administered, got {actual}")
        if mismatches:
            raise ValueError('Official jurisdiction list reconciliation failed: ' + '; '.join(mismatches[:10]))
        reconciled = {
            'self_collecting_verified': len(self_collecting),
            'home_rule_suts_verified': len(suts_participating),
            'home_rule_direct_verified': len(self_collecting) - len(suts_participating),
            'state_administered_verified': len(state_administered),
        }
    return {
        'status': 'verified',
        'registry_sha256': registry['registry_sha256'],
        'valid_from': registry['valid_from'],
        'valid_through': registry['valid_through'],
        'completeness': registry['completeness'],
        'official_list_reconciliation': reconciled,
    }


def verify_crosswalk_probes(registry: dict, probes: list[dict], *, as_of: str | None = None) -> dict:
    """Validate sanitized Colorado GIS provider probes against a compiled administration_registry.

    Matches runtime `co_gis_policy.py` lookup semantics identically, failing closed on unmatched
    municipal GIS identities (`unmatched`), hash mismatches, or route disagreements.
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
                        'remittance_channel': 'colorado_revenue_online',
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
            try:
                route = lookup_registry_override(overrides, level, jkey, name)
            except ValueError as err:
                failures.append(f'{loc}: {err} ({jkey})')
                continue
            if route is None:
                route = defaults[level]
            exp_route = expected.get(jkey) or expected.get(name)
            if exp_route is not None:
                if exp_route != route:
                    failures.append(f'{loc}: {name} ({jkey}) resolved to {route!r}, expected {exp_route!r}')
            elif route == 'unmatched':
                failures.append(f'{loc}: {name} ({jkey}) is unmatched in authoritative administration registry')
            resolved_rows.append({'jurisdiction': jkey, 'name': name, 'level': level, 'route': route})
        results.append({'location_code': loc, 'authorities': resolved_rows})
    return {'ok': not failures, 'registry_sha256': registry['registry_sha256'], 'probes': results, 'failures': failures}


def export_normalized_csvs(
    dr1002_path: Path,
    suts_path: Path,
    *,
    dr1002_out: Path,
    suts_out: Path,
    crosswalk_path: Path = DEFAULT_CROSSWALK,
    tax_memo_path: Path | None = None,
) -> dict:
    """Normalize official CDOR XLSX/HTML (+ optional Tax Memo DOCX) into auditable CSV inputs."""
    crosswalk = load_crosswalk(crosswalk_path)
    _, dr_rows, dr_notes = _load_dr1002(dr1002_path, crosswalk)
    _, suts_rows = _load_suts(suts_path, crosswalk)
    memo_delta = parse_tax_memo_docx(tax_memo_path, crosswalk)[1] if tax_memo_path else None

    self_collecting, state_administered, suts_participating, _, transitions = _collect_sets(
        dr_rows, suts_rows, crosswalk, memo_delta=memo_delta,
    )

    dr1002_out.parent.mkdir(parents=True, exist_ok=True)
    with dr1002_out.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['municipality', 'location_code', 'county', 'administration'])
        w.writeheader()
        for admin_label, mapping in (('self_collecting', self_collecting), ('state_administered', state_administered)):
            for canon in sorted(mapping):
                info = mapping[canon]
                codes = sorted(info['location_codes']) or ['']
                county = '; '.join(sorted(info['counties']))
                for code in codes:
                    w.writerow({
                        'municipality': info['name'],
                        'location_code': code,
                        'county': county,
                        'administration': admin_label,
                    })

    suts_out.parent.mkdir(parents=True, exist_ok=True)
    with suts_out.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['jurisdiction', 'participating'])
        w.writeheader()
        for canon in sorted(self_collecting):
            info = self_collecting[canon]
            w.writerow({
                'jurisdiction': f"{info['name']}*",
                'participating': 'yes' if canon in suts_participating else 'no',
            })
        for canon in sorted(state_administered):
            info = state_administered[canon]
            w.writerow({
                'jurisdiction': info['name'],
                'participating': 'yes',
            })

    return {
        'dr1002_csv': str(dr1002_out),
        'suts_csv': str(suts_out),
        'self_collecting_count': len(self_collecting),
        'home_rule_suts_count': len(suts_participating),
        'home_rule_direct_count': len(self_collecting) - len(suts_participating),
        'state_administered_count': len(state_administered),
        'transitions': transitions,
        'audit_notes': dr_notes,
    }


def _atomic_write_json(path: Path, payload: dict, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write('\n')
    os.chmod(tmp, mode)
    tmp.replace(path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    p_norm = sub.add_parser('normalize', help='Normalize official CDOR XLSX/HTML (+ optional Tax Memo DOCX) into auditable CSVs')
    p_norm.add_argument('--dr1002', type=Path, required=True)
    p_norm.add_argument('--suts', type=Path, required=True)
    p_norm.add_argument('--tax-memo', type=Path)
    p_norm.add_argument('--crosswalk', type=Path, default=DEFAULT_CROSSWALK)
    p_norm.add_argument('--dr1002-out', type=Path, required=True)
    p_norm.add_argument('--suts-out', type=Path, required=True)

    p_build = sub.add_parser('build', help='Compile sealed administration_registry JSON from official DR 1002 & SUTS files')
    p_build.add_argument('--dr1002', type=Path, required=True, help='Official CDOR DR 1002 .xlsx or normalized .csv/.json')
    p_build.add_argument('--suts', type=Path, required=True, help='Official CDOR SUTS-Jurisdictions .html or normalized .csv/.json')
    p_build.add_argument('--dr1002-edition', required=True, help='e.g. 2026-07-01')
    p_build.add_argument('--suts-as-of', required=True, help='e.g. 2026-12-27')
    p_build.add_argument('--dr1002-url', default=DR1002_URL)
    p_build.add_argument('--suts-url', default=SUTS_URL)
    p_build.add_argument('--tax-memo', type=Path, help='Optional official CDOR Tax_Memo_*.docx for upcoming effective-date deltas')
    p_build.add_argument('--tax-memo-edition', help='Edition/date label for --tax-memo (e.g. 2026-12-03)')
    p_build.add_argument('--tax-memo-url', default=TAX_MEMO_URL)
    p_build.add_argument('--valid-from', required=True, help='ISO effective start date')
    p_build.add_argument('--valid-through', required=True, help='ISO effective end date (e.g. 2026-12-31 or 2027-06-30)')
    p_build.add_argument('--crosswalk', type=Path, default=DEFAULT_CROSSWALK)
    p_build.add_argument('--output', type=Path, required=True)
    p_build.add_argument('--report-output', type=Path)
    p_build.add_argument('--public-artifact', action='store_true', help='Write mode 0644 for non-secret committed registry artifacts')

    p_verify = sub.add_parser('verify', help='Verify a compiled administration_registry seal, completeness bounds, and optional official lists')
    p_verify.add_argument('--registry', type=Path, required=True)
    p_verify.add_argument('--as-of', required=True)
    p_verify.add_argument('--dr1002', type=Path, help='Optional official DR 1002 file to reconcile every municipality against')
    p_verify.add_argument('--suts', type=Path, help='Optional official SUTS file to reconcile every municipality against')
    p_verify.add_argument('--tax-memo', type=Path, help='Optional official CDOR Tax Memo file matching the registry period')
    p_verify.add_argument('--crosswalk', type=Path, default=DEFAULT_CROSSWALK)

    p_probe = sub.add_parser('crosswalk-check', help='Verify sanitized GIS probe determinations against a compiled registry')
    p_probe.add_argument('--registry', type=Path, required=True)
    p_probe.add_argument('--probes', type=Path, required=True)
    p_probe.add_argument('--as-of')

    args = parser.parse_args(argv)
    if args.command == 'normalize':
        summary = export_normalized_csvs(
            args.dr1002,
            args.suts,
            dr1002_out=args.dr1002_out,
            suts_out=args.suts_out,
            crosswalk_path=args.crosswalk,
            tax_memo_path=args.tax_memo,
        )
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == 'build':
        registry, report = build_registry(
            args.dr1002,
            args.suts,
            dr1002_edition=args.dr1002_edition,
            suts_as_of=args.suts_as_of,
            valid_from=args.valid_from,
            valid_through=args.valid_through,
            crosswalk_path=args.crosswalk,
            dr1002_url=args.dr1002_url,
            suts_url=args.suts_url,
            tax_memo_path=args.tax_memo,
            tax_memo_edition=args.tax_memo_edition,
            tax_memo_url=args.tax_memo_url,
        )
        mode = 0o644 if args.public_artifact else 0o600
        _atomic_write_json(args.output, registry, mode=mode)
        if args.report_output:
            _atomic_write_json(args.report_output, report, mode=mode)
        print(json.dumps({
            'status': 'built',
            'output': str(args.output),
            'registry_sha256': registry['registry_sha256'],
            'completeness': registry['completeness'],
            'tax_memo_transitions': report['tax_memo_transitions'],
            'audit_notes': report['audit_notes'],
        }, indent=2))
        return 0

    registry = json.loads(args.registry.read_text(encoding='utf-8'))
    if args.command == 'verify':
        result = verify_registry_against_official_lists(
            registry,
            as_of=args.as_of,
            dr1002_path=args.dr1002,
            suts_path=args.suts,
            tax_memo_path=args.tax_memo,
            crosswalk_path=args.crosswalk,
        )
        print(json.dumps(result, indent=2))
        return 0

    probes = json.loads(args.probes.read_text(encoding='utf-8'))
    result = verify_crosswalk_probes(registry, probes, as_of=args.as_of)
    print(json.dumps(result, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
