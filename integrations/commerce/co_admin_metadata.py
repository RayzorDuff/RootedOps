#!/usr/bin/env python3
"""Minimal, automatically refreshed source-derived Colorado municipal administration metadata cache.

Responsibility boundary:
- Upstream Colorado GIS (`co_ttr.py`) owns address->jurisdiction resolution, tax rates,
  product taxability, and location codes.
- This module caches ONLY the narrow metadata not confirmed in `automation.rates.list`:
  municipality administration classification (`state_administered` vs `home_rule_suts` vs
  `home_rule_direct`) and effective-dated transitions derived directly from official CDOR
  publications (`https://tax.colorado.gov/DR1002` XLSX, `https://tax.colorado.gov/SUTS-Jurisdictions`,
  and optional `https://tax.colorado.gov/sales-tax-rate-changes` Tax Memo DOCX).
- Refreshes independently of individual customer orders (never fetches CDOR on checkout).
- Loaded atomically per request (mtime/inode check) with zero policy edits, zero service restarts,
  and zero software deployments when CDOR publishes updates or an effective date arrives.
- Never assumes an unknown municipality is `state_administered`: unmatched municipal GIS
  identities explicitly resolve as `unmatched` and fail closed.
"""
import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import fcntl
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
ERP_APP = ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'
if str(ERP_APP) not in sys.path:
    sys.path.insert(0, str(ERP_APP))

from rootedops_commerce.co_gis_policy import (  # noqa: E402
    MIN_AUTHORITATIVE_SELF_COLLECTING,
    MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL,
    authority_id,
    normalized_name,
)

CACHE_ENV = 'COMMERCE_CO_ADMIN_METADATA_CACHE'
DEFAULT_CACHE_PATH = Path('/var/lib/rootedops-tax-metadata/co-admin-metadata.json')
DEFAULT_STATE_NAME = 'co-admin-metadata-state.json'
DEFAULT_LOCK_NAME = 'tax-metadata.lock'
DEFAULT_MAX_AGE_DAYS = 14
DEFAULT_WARN_EXPIRY_DAYS = 14
BASE_RETRY_BACKOFF_SECONDS = 1800
MAX_RETRY_BACKOFF_SECONDS = 21600
ALLOWED_CDOR_HOST = 'tax.colorado.gov'
MAX_FETCH_BYTES = 16 * 1024 * 1024
LOOKUP_INDEX_URL = 'https://tax.colorado.gov/how-to-look-up-sales-use-tax-rates'
SUTS_URL = 'https://tax.colorado.gov/SUTS-Jurisdictions'
RATE_CHANGES_URL = 'https://tax.colorado.gov/sales-tax-rate-changes'
LOCATION_CODE_RE = re.compile(r'^[0-9]{2}-[0-9]{4}$')
RAW_SIX_DIGIT_RE = re.compile(r'^[0-9]{6}$')
ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
CONSOLIDATED_CITY_COUNTIES = frozenset({'DENVER', 'BROOMFIELD'})
MUNICIPAL_PREFIXES = ('CITY AND COUNTY OF ', 'CITY OF ', 'TOWN OF ')
COUNTY_PREFIXES = ('CITY AND COUNTY OF ',)
COUNTY_SUFFIX = ' COUNTY'

# Minimal official CDOR XLSX/HTML formatting quirks (abbreviations/typos in state source files).
XLSX_STRIP_SUFFIXES = (
    ' IN PIF', ' PIF', ' ARISTA LID', ' FLATIRON LID', ' LID', ' JEFFERSON', '-DOUGLAS',
)
XLSX_EXACT_RENAMES = {
    'CHERRY HILLS VLG': 'Cherry Hills Village',
    'GREEN MTN FALLS': 'Green Mountain Falls',
    'MT CRESTED BUTTE': 'Mt. Crested Butte',
    'WELD/LOCHBUIE RTD ONLY': 'Lochbuie',
    'WILLAMSBURG': 'Williamsburg',
}
SUTS_HTML_RENAMES = {
    'CASTLE PINE': 'Castle Pines',
    'MT CRESTED BUTTE': 'Mt. Crested Butte',
    'CAÑON CITY': 'Canon City',
}
# Canonical spelling/abbreviation normalizations applied identically at build and lookup time.
CANONICAL_TOKEN_EXPANSIONS = {
    'MT': 'MOUNT',
    'FT': 'FORT',
    'VLG': 'VILLAGE',
    'MTN': 'MOUNTAIN',
    'COLO': 'COLORADO',
}
CANONICAL_COMPACT_ALIASES = {
    'DEBEQUE': 'DE BEQUE',
    'LASALLE': 'LA SALLE',
}
MONTH_MAP = {
    'JAN': 1, 'JANUARY': 1, 'FEB': 2, 'FEBRUARY': 2, 'MAR': 3, 'MARCH': 3,
    'APR': 4, 'APRIL': 4, 'MAY': 5, 'JUN': 6, 'JUNE': 6,
    'JUL': 7, 'JULY': 7, 'AUG': 8, 'AUGUST': 8, 'SEP': 9, 'SEPTEMBER': 9,
    'OCT': 10, 'OCTOBER': 10, 'NOV': 11, 'NOVEMBER': 11, 'DEC': 12, 'DECEMBER': 12,
}


class _SameHostRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urljoin(req.full_url, newurl)
        parsed = urlparse(target)
        if parsed.scheme != 'https' or parsed.hostname != ALLOWED_CDOR_HOST:
            raise ValueError(f'Refused cross-host redirect outside {ALLOWED_CDOR_HOST}')
        return super().redirect_request(req, fp, code, msg, headers, target)


def _fold_ascii(text: str) -> str:
    decomposed = unicodedata.normalize('NFKD', text)
    return ''.join(ch for ch in decomposed if not unicodedata.combining(ch))


def canonical_municipality_key(name: str) -> str:
    """Fold prefixes, diacritics, punctuation, and standard CDOR abbreviations into one canonical key."""
    norm = normalized_name(_fold_ascii(name))
    for prefix in MUNICIPAL_PREFIXES:
        if norm.startswith(prefix):
            norm = norm[len(prefix):].strip()
    if norm in CANONICAL_COMPACT_ALIASES:
        norm = CANONICAL_COMPACT_ALIASES[norm]
    tokens = [CANONICAL_TOKEN_EXPANSIONS.get(tok, tok) for tok in norm.split()]
    return ' '.join(tokens)


def canonical_county_key(name: str) -> str:
    norm = normalized_name(_fold_ascii(name))
    for prefix in COUNTY_PREFIXES:
        if norm.startswith(prefix):
            norm = norm[len(prefix):].strip()
    if norm.endswith(COUNTY_SUFFIX):
        norm = norm[:-len(COUNTY_SUFFIX)].strip()
    return norm


def cache_seal(cache: dict) -> str:
    """Compute tamper-evident SHA-256 over the source-derived metadata cache payload."""
    payload = {
        key: cache[key]
        for key in (
            'schema_version', 'generated_at', 'valid_from', 'valid_through',
            'sources', 'municipalities', 'consolidated_counties', 'completeness',
        )
        if key in cache
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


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


def _clean_xlsx_location_name(raw_loc: str) -> str:
    s = re.sub(r'\s+', ' ', raw_loc.strip())
    if s.upper() in XLSX_EXACT_RENAMES:
        return XLSX_EXACT_RENAMES[s.upper()]
    s = re.sub(r'\s*\([^)]*\)', '', s).strip()
    changed = True
    while changed:
        changed = False
        upper = s.upper()
        for suffix in XLSX_STRIP_SUFFIXES:
            if upper.endswith(suffix):
                s = s[:len(s) - len(suffix)].strip()
                changed = True
                break
    s = re.sub(r'\s+', ' ', s).strip()
    if s.upper() in XLSX_EXACT_RENAMES:
        return XLSX_EXACT_RENAMES[s.upper()]
    return _title_display(s)


def _read_xlsx_sheet_rows(raw_bytes: bytes) -> list[list[str]]:
    import io

    ns = {'main': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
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
            raise ValueError('DR 1002 XLSX contains no worksheets')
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


def parse_dr1002_xlsx_bytes(raw: bytes) -> tuple[list[dict], list[str]]:
    """Parse official CDOR DR 1002 XLSX bytes into normalized municipality administration rows."""
    sheet_rows = _read_xlsx_sheet_rows(raw)
    if len(sheet_rows) < 2:
        raise ValueError('DR 1002 XLSX has no data rows')
    header = [re.sub(r'\s+', ' ', h).strip().lower() for h in sheet_rows[0]]
    try:
        loc_col = next(i for i, h in enumerate(header) if 'location code' in h)
        code_col = next(i for i, h in enumerate(header) if 'jurisdiction' in h and 'code' in h)
        sc_col = next(i for i, h in enumerate(header) if 'self' in h and 'home rule' in h)
        first_tt_col = next(i for i, h in enumerate(header) if h == 'tax type')
    except StopIteration as err:
        raise ValueError(f'DR 1002 XLSX missing expected columns: {header[:10]}') from err

    notes = []
    raw_city_entries = []
    sc_canonicals = set()
    for row in sheet_rows[1:]:
        loc = row[loc_col].strip() if len(row) > loc_col else ''
        if not loc:
            continue
        code = _format_location_code(row[code_col] if len(row) > code_col else '')
        sc_flag = row[sc_col].strip() if len(row) > sc_col else ''
        tax_types = [
            row[i].strip() for i in range(first_tt_col, len(row), 3)
            if i < len(row) and row[i].strip()
        ]
        has_city = any(t.lower() == 'city' for t in tax_types)
        if not has_city:
            if sc_flag:
                if loc.upper().startswith('UNINCORPORATED'):
                    notes.append(f'Skipped non-municipal DR 1002 row {code} ({loc!r}) marked self-collected without City tax')
                    continue
                raise ValueError(f'Unexpected non-city DR 1002 row marked self-collected: {code} {loc!r}')
            continue
        if loc.upper().startswith('UNINCORPORATED'):
            raise ValueError(f'Unexpected UNINCORPORATED row carrying City tax: {code} {loc!r}')

        clean_name = _clean_xlsx_location_name(loc)
        canon = canonical_municipality_key(clean_name)
        is_sc = bool(sc_flag)
        if is_sc:
            sc_canonicals.add(canon)
        raw_city_entries.append({
            'municipality': clean_name,
            'canonical': canon,
            'location_code': code,
            'is_sc': is_sc,
            'raw_location_code': loc,
        })

    normalized_rows = []
    for item in raw_city_entries:
        is_sc = item['is_sc']
        if not is_sc and item['canonical'] in sc_canonicals:
            is_sc = True
            notes.append(
                f"Sub-row {item['location_code']} ({item['raw_location_code']!r}) had blank Self Collected flag; "
                f"preserved self_collecting from primary municipality {item['municipality']!r}"
            )
        normalized_rows.append({
            'municipality': item['municipality'],
            'location_code': item['location_code'],
            'administration': 'self_collecting' if is_sc else 'state_administered',
        })
    return normalized_rows, notes


class _SutsHtmlParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_main = False
        self.section = None
        self.in_tag = None
        self.buf = []
        self.combined = []
        self.municipalities = []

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
                self.section = 'sales' if text == 'Sales Tax' else 'other'
            elif tag == 'h3':
                if text == 'Combined City & County Jurisdictions':
                    self.section = 'combined'
                elif text == 'Municipalities':
                    self.section = 'municipalities'
                elif text in ('Counties', 'Special Districts'):
                    self.section = text.lower()
            elif tag == 'h6' and self.section == 'combined' and text:
                self.combined.append(text)
            elif tag == 'li' and self.section == 'municipalities' and text:
                self.municipalities.append(text)
            self.in_tag = None
            self.buf = []

    def handle_data(self, data):
        if self.in_tag:
            self.buf.append(data)


def parse_suts_html_bytes(raw: bytes) -> list[dict]:
    """Parse official CDOR SUTS-Jurisdictions HTML into participating municipality rows."""
    parser = _SutsHtmlParser()
    parser.feed(raw.decode('utf-8', errors='strict'))
    if not parser.municipalities:
        raise ValueError('SUTS HTML did not contain Sales Tax Municipalities list')
    rows = []
    seen = set()
    for name in parser.combined:
        clean = SUTS_HTML_RENAMES.get(name.upper(), name)
        key = clean.upper()
        if key not in seen:
            seen.add(key)
            rows.append({'jurisdiction': f'{clean}*', 'participating': 'yes'})
    for raw_item in parser.municipalities:
        cleaned = re.sub(r'\s*\*coming soon.*$', '', raw_item, flags=re.I).strip()
        starred = cleaned.endswith('*')
        base = SUTS_HTML_RENAMES.get(cleaned.rstrip('*').strip().upper(), cleaned.rstrip('*').strip())
        key = base.upper()
        if key not in seen:
            seen.add(key)
            rows.append({'jurisdiction': f'{base}*' if starred else base, 'participating': 'yes'})
    return rows


def parse_tax_memo_docx_bytes(raw: bytes) -> dict:
    """Parse official CDOR Tax_Memo_*.docx effective-dated municipal administration changes."""
    import io

    ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        root = ET.fromstring(zf.read('word/document.xml'))
    body = root.find('w:body', ns)
    if body is None:
        raise ValueError('CDOR Tax Memo DOCX has no document body')

    section = None
    subject = ''
    effective_date = None
    to_state_administered = []
    new_state_municipalities = []
    total_rows = 0

    for child in body:
        tag = child.tag.split('}')[-1]
        if tag == 'p':
            txt = re.sub(r'\s+', ' ', ''.join(t.text or '' for t in child.findall('.//w:t', ns))).strip()
            upper = txt.upper()
            if upper.startswith('SUBJECT:'):
                subject = txt
                m = re.search(r'EFFECTIVE[^\d]*(\d{2})/(\d{2})/(\d{4})', upper)
                if m:
                    effective_date = f'{m.group(3)}-{m.group(1)}-{m.group(2)}'
            elif upper == 'STATE COLLECTED':
                section = 'state_collected'
            elif upper == 'SELF-COLLECTED':
                section = 'self_collected'
            elif upper in ('SPECIAL DISTRICTS',) or upper.startswith('EXEMPTIONS'):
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
            if tbl_rows[0][0].strip().lower() != 'city tax':
                total_rows += max(0, len(tbl_rows) - 1)
                continue
            for r in tbl_rows[1:]:
                total_rows += 1
                label = r[0].strip()
                m = re.match(r'^([^(]+?)(?:\s*\(([^)]*)\))?$', label)
                if not m:
                    continue
                city_raw = m.group(1).strip()
                note = (m.group(2) or '').strip().lower()
                city_name = re.sub(r'\s+City$', '', city_raw) if city_raw.lower() == 'pueblo city' else city_raw
                canon = canonical_municipality_key(city_name)
                if section == 'state_collected':
                    if 'state collected' in note:
                        to_state_administered.append({'name': city_name, 'canonical': canon, 'note': label})
                    elif 'new tax district' in note:
                        new_state_municipalities.append({'name': city_name, 'canonical': canon, 'note': label})

    return {
        'subject': subject,
        'effective_date': effective_date,
        'record_count': total_rows,
        'to_state_administered': to_state_administered,
        'new_state_municipalities': new_state_municipalities,
    }


def _parse_tabular_bytes(raw: bytes, *, is_json: bool = False) -> list[dict]:
    text = raw.decode('utf-8-sig')
    if is_json:
        parsed = json.loads(text)
        rows = parsed.get('rows') if isinstance(parsed, dict) else parsed
        if not isinstance(rows, list):
            raise ValueError('JSON input must be a list or object with "rows"')
        return rows
    reader = csv.DictReader(text.splitlines())
    if not reader.fieldnames:
        raise ValueError('CSV input has no header')
    rows = []
    for raw_row in reader:
        cleaned = {str(k).strip().lower().replace(' ', '_'): (v.strip() if isinstance(v, str) else v)
                   for k, v in raw_row.items() if k is not None}
        if any(v for v in cleaned.values()):
            rows.append(cleaned)
    return rows


def _parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or '').strip().lower()
    if text in ('true', 'yes', 'y', '1', 'participating', 'suts', '*'):
        return True
    if text in ('false', 'no', 'n', '0', 'non-participating', 'direct', ''):
        return False
    raise ValueError(f'Unrecognized boolean flag: {value!r}')


def _parse_admin_kind(row: dict) -> str:
    raw = str(
        row.get('administration') or row.get('admin_type') or row.get('collection_type') or ''
    ).strip().lower()
    if raw in ('self_collecting', 'self-collecting', 'home_rule', 'home-rule', 'no', 'false', 'n'):
        return 'self_collecting'
    if raw in ('state_administered', 'state-administered', 'state_collected', 'state-collected', 'yes', 'true', 'y'):
        return 'state_administered'
    raise ValueError(f'Unrecognized DR 1002 administration value: {raw!r}')


def _pick_name(row: dict) -> str:
    for key in ('municipality', 'jurisdiction', 'city', 'name', 'authority'):
        val = str(row.get(key) or '').strip()
        if val:
            return val
    raise ValueError(f'Missing authority name in row: {row!r}')


def infer_dr1002_window_from_url(url: str) -> tuple[str, str, str]:
    """Infer (edition, valid_from, valid_through) from an official CDOR DR 1002 XLSX filename."""
    m = re.search(r'(Jan|July|Jul)[a-z]*-(Jun|June|Dec|December)[a-z]*[_-]?(20\d{2})', url, re.I)
    if not m:
        raise ValueError(f'Could not infer DR 1002 effective window from URL {url!r}')
    start_m = MONTH_MAP[m.group(1).upper()]
    end_m = MONTH_MAP[m.group(2).upper()]
    year = int(m.group(3))
    if start_m == 1 and end_m == 6:
        return f'{year}-H1', f'{year}-01-01', f'{year}-06-30'
    if start_m == 7 and end_m == 12:
        return f'{year}-H2', f'{year}-07-01', f'{year}-12-31'
    raise ValueError(f'Unsupported DR 1002 month range {start_m}..{end_m} in {url!r}')


def next_half_year_end(effective_date: str) -> str:
    d = date.fromisoformat(effective_date)
    if d.month <= 6:
        return f'{d.year}-06-30'
    return f'{d.year}-12-31'


def build_metadata_cache(
    *,
    dr1002_raw: bytes,
    dr1002_rows: list[dict],
    dr1002_url: str,
    dr1002_edition: str,
    suts_raw: bytes,
    suts_rows: list[dict],
    suts_url: str,
    valid_from: str,
    valid_through: str,
    generated_at: str | None = None,
    tax_memo_raw: bytes | None = None,
    tax_memo_delta: dict | None = None,
    tax_memo_url: str | None = None,
    tax_memo_effective_date: str | None = None,
    tax_memo_valid_through: str | None = None,
    enforce_minimums: bool = True,
) -> dict:
    """Compile a minimal, sealed, effective-dated Colorado municipal administration metadata cache."""
    if not ISO_DATE_RE.fullmatch(valid_from) or not ISO_DATE_RE.fullmatch(valid_through) or valid_through < valid_from:
        raise ValueError('Invalid valid_from/valid_through window for metadata cache')
    gen_ts = generated_at or datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    self_collecting = {}
    state_administered = {}
    for row in dr1002_rows:
        name = _pick_name(row)
        admin = _parse_admin_kind(row)
        canon = canonical_municipality_key(name)
        target = self_collecting if admin == 'self_collecting' else state_administered
        other = state_administered if admin == 'self_collecting' else self_collecting
        if canon in other:
            raise ValueError(f'Conflicting DR 1002 classification for {name!r}')
        target.setdefault(canon, name)

    suts_participating = set()
    suts_home_rule = set()
    for row in suts_rows:
        raw_name = _pick_name(row)
        if not _parse_bool(row.get('participating', 'yes')):
            continue
        starred = raw_name.endswith('*')
        clean_name = raw_name.rstrip('*').strip()
        canon = canonical_municipality_key(clean_name)
        suts_participating.add(canon)
        if starred:
            suts_home_rule.add(canon)

    orphans = sorted(c for c in suts_home_rule if c not in self_collecting and c not in state_administered)
    if orphans:
        raise ValueError(f'SUTS home-rule participants missing from DR 1002: {orphans}')

    base_suts = 0
    base_direct = 0
    municipalities = {}
    for canon, display in sorted(self_collecting.items()):
        route = 'home_rule_suts' if canon in suts_participating else 'home_rule_direct'
        if route == 'home_rule_suts':
            base_suts += 1
        else:
            base_direct += 1
        municipalities[canon] = {
            'name': display,
            'periods': [{'valid_from': valid_from, 'valid_through': valid_through, 'route': route}],
        }
    for canon, display in sorted(state_administered.items()):
        municipalities[canon] = {
            'name': display,
            'periods': [{'valid_from': valid_from, 'valid_through': valid_through, 'route': 'state_administered'}],
        }

    if enforce_minimums:
        if len(self_collecting) < MIN_AUTHORITATIVE_SELF_COLLECTING:
            raise ValueError(
                f'Incomplete DR 1002 self-collecting coverage: {len(self_collecting)} < {MIN_AUTHORITATIVE_SELF_COLLECTING}'
            )
        if len(state_administered) < MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL:
            raise ValueError(
                f'Incomplete DR 1002 state-administered coverage: {len(state_administered)} < {MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL}'
            )

    overall_valid_through = valid_through
    sources = {
        'dr1002': {
            'url': dr1002_url,
            'edition': dr1002_edition,
            'sha256': hashlib.sha256(dr1002_raw).hexdigest(),
            'record_count': len(dr1002_rows),
        },
        'suts': {
            'url': suts_url,
            'fetched_at': gen_ts,
            'sha256': hashlib.sha256(suts_raw).hexdigest(),
            'record_count': len(suts_rows),
        },
    }

    # Optional effective-dated Tax Memo transitions (e.g. Gypsum -> state_administered and Sugar City on 2027-01-01).
    if tax_memo_raw is not None and tax_memo_delta is not None:
        eff = tax_memo_effective_date or tax_memo_delta.get('effective_date')
        if not eff or not ISO_DATE_RE.fullmatch(eff):
            raise ValueError('CDOR Tax Memo requires an explicit effective_date (YYYY-MM-DD)')
        next_end = tax_memo_valid_through or next_half_year_end(eff)
        if next_end < eff:
            raise ValueError('CDOR Tax Memo valid_through precedes effective_date')
        if next_end > overall_valid_through:
            overall_valid_through = next_end
        transitions = {item['canonical']: item['name'] for item in tax_memo_delta.get('to_state_administered', [])}
        additions = {item['canonical']: item['name'] for item in tax_memo_delta.get('new_state_municipalities', [])}

        # Extend unchanged municipalities across the memo's effective window; split transitioning ones cleanly.
        for canon, entry in municipalities.items():
            base_period = entry['periods'][0]
            if canon in transitions:
                # Preserve original route strictly before eff, switch to state_administered on eff..next_end.
                prev_end = date.fromordinal(date.fromisoformat(eff).toordinal() - 1).isoformat()
                if prev_end >= base_period['valid_from']:
                    base_period['valid_through'] = min(base_period['valid_through'], prev_end)
                    entry['periods'].append({
                        'valid_from': eff,
                        'valid_through': next_end,
                        'route': 'state_administered',
                    })
                else:
                    base_period['route'] = 'state_administered'
                    base_period['valid_through'] = max(base_period['valid_through'], next_end)
            else:
                base_period['valid_through'] = max(base_period['valid_through'], next_end)

        for canon, display in sorted(additions.items()):
            if canon not in municipalities:
                municipalities[canon] = {
                    'name': display,
                    'periods': [{'valid_from': eff, 'valid_through': next_end, 'route': 'state_administered'}],
                }

        sources['tax_memo'] = {
            'url': tax_memo_url or RATE_CHANGES_URL,
            'effective_date': eff,
            'sha256': hashlib.sha256(tax_memo_raw).hexdigest(),
            'record_count': int(tax_memo_delta.get('record_count', 0)),
        }

    consolidated_counties = {}
    for city_county in sorted(CONSOLIDATED_CITY_COUNTIES):
        if city_county in municipalities:
            consolidated_counties[city_county] = {
                'name': municipalities[city_county]['name'],
                'periods': [dict(p) for p in municipalities[city_county]['periods']],
            }

    cache = {
        'schema_version': 2,
        'generated_at': gen_ts,
        'valid_from': valid_from,
        'valid_through': overall_valid_through,
        'sources': sources,
        'municipalities': municipalities,
        'consolidated_counties': consolidated_counties,
        'completeness': {
            'self_collecting_total': len(self_collecting),
            'home_rule_suts_count': base_suts,
            'home_rule_direct_count': base_direct,
            'state_administered_municipal_count': len(state_administered),
        },
    }
    cache['cache_sha256'] = cache_seal(cache)
    return cache


def validate_metadata_cache(cache: dict, *, day: str | None = None, max_age_days: int | None = None,
                            enforce_minimums: bool = True) -> dict:
    """Verify tamper-evident seal, provenance, completeness, and optional freshness/window."""
    if not isinstance(cache, dict) or cache.get('schema_version') != 2:
        raise ValueError('Colorado administration metadata cache schema_version=2 required')
    seal = cache.get('cache_sha256')
    if not isinstance(seal, str) or not SHA256_RE.fullmatch(seal) or seal != cache_seal(cache):
        raise ValueError('Colorado administration metadata cache integrity seal mismatch')
    sources = cache.get('sources')
    if not isinstance(sources, dict) or not {'dr1002', 'suts'} <= set(sources):
        raise ValueError('Colorado administration metadata cache missing DR 1002 or SUTS provenance')
    for src_name in ('dr1002', 'suts'):
        src = sources[src_name]
        if (not isinstance(src, dict)
                or not isinstance(src.get('sha256'), str) or not SHA256_RE.fullmatch(src['sha256'])
                or type(src.get('record_count')) is not int or src['record_count'] <= 0):
            raise ValueError(f'Invalid {src_name} provenance in administration metadata cache')

    valid_from = cache.get('valid_from')
    valid_through = cache.get('valid_through')
    if (not isinstance(valid_from, str) or not ISO_DATE_RE.fullmatch(valid_from)
            or not isinstance(valid_through, str) or not ISO_DATE_RE.fullmatch(valid_through)
            or valid_through < valid_from):
        raise ValueError('Invalid effective window in administration metadata cache')

    gen_raw = cache.get('generated_at')
    if not isinstance(gen_raw, str):
        raise ValueError('Missing generated_at timestamp in administration metadata cache')
    try:
        gen_dt = datetime.fromisoformat(gen_raw.replace('Z', '+00:00'))
    except ValueError as err:
        raise ValueError('Invalid generated_at timestamp in administration metadata cache') from err
    if gen_dt.tzinfo is None:
        raise ValueError('generated_at timestamp must include UTC timezone')

    comp = cache.get('completeness')
    if not isinstance(comp, dict):
        raise ValueError('Missing completeness summary in administration metadata cache')
    sc_total = comp.get('self_collecting_total')
    sa_total = comp.get('state_administered_municipal_count')
    if type(sc_total) is not int or type(sa_total) is not int:
        raise ValueError('Invalid completeness counts in administration metadata cache')
    if enforce_minimums and (sc_total < MIN_AUTHORITATIVE_SELF_COLLECTING
                             or sa_total < MIN_AUTHORITATIVE_STATE_ADMIN_MUNICIPAL):
        raise ValueError('Administration metadata cache fails minimum statewide completeness bounds')

    if day is not None:
        if not ISO_DATE_RE.fullmatch(day):
            raise ValueError('Invalid lookup date')
        if not (valid_from <= day <= valid_through):
            raise ValueError('Colorado administration metadata cache is outside its effective window')
        if max_age_days is not None:
            age_days = (date.fromisoformat(day) - gen_dt.date()).days
            if age_days > max_age_days or age_days < -1:
                raise ValueError('Colorado administration metadata cache exceeds freshness limit')
    return cache


def lookup_in_cache(cache: dict, level: str, name: str, day: str) -> dict | None:
    """Resolve effective-dated route for one authority name on `day`, or None if unmatched."""
    if level == 'municipal':
        key = canonical_municipality_key(name)
        entry = (cache.get('municipalities') or {}).get(key)
    elif level == 'county':
        key = canonical_county_key(name)
        entry = (cache.get('consolidated_counties') or {}).get(key)
    else:
        return None
    if not isinstance(entry, dict):
        return None
    for period in entry.get('periods') or ():
        if period['valid_from'] <= day <= period['valid_through']:
            return {
                'name': entry['name'],
                'route': period['route'],
                'effective_from': period['valid_from'],
                'effective_through': period['valid_through'],
            }
    return None


def resolve_admin_evidence(evidence: dict, day: str, *, cache: dict | None = None,
                           max_age_days: int | None = DEFAULT_MAX_AGE_DAYS,
                           enforce_minimums: bool = True) -> dict:
    """Build compact per-transaction `co_gis_admin` evidence from upstream GIS or verified metadata cache.

    Precedence:
      1. Authoritative upstream GIS administration metadata (if every municipal/consolidated
         authority carries a complete `upstream_administration` route in `evidence`).
      2. Verified, fresh source-derived CDOR metadata cache (`cdor_metadata_cache`).
    Never guesses `state_administered` for an unmatched municipality.
    """
    determinations = evidence.get('determinations') or {}
    observed = {}  # 'level:id' -> (level, name, upstream_admin)
    for det in determinations.values():
        for row in det.get('taxes') or ():
            jkey = f"{row['level']}:{row['id']}"
            observed[jkey] = (row['level'], row['name'], row.get('upstream_administration'))

    # Determine whether upstream GIS completely classified every municipal/county authority.
    upstream_complete = True
    for jkey, (level, name, up_admin) in observed.items():
        if level == 'municipal':
            if up_admin not in ('state_administered', 'home_rule_suts', 'home_rule_direct'):
                upstream_complete = False
                break
        elif level == 'county' and canonical_county_key(name) in CONSOLIDATED_CITY_COUNTIES:
            if up_admin not in ('state_administered', 'home_rule_suts', 'home_rule_direct'):
                upstream_complete = False
                break

    if upstream_complete and any(level == 'municipal' for level, _, _ in observed.values()):
        classifications = {}
        for jkey, (level, name, up_admin) in sorted(observed.items()):
            if up_admin in ('state_administered', 'home_rule_suts', 'home_rule_direct'):
                classifications[jkey] = {
                    'name': name,
                    'route': up_admin,
                    'effective_from': day,
                    'effective_through': day,
                    'origin': 'upstream_gis',
                }
        return {
            'version': 1,
            'source': 'upstream_gis',
            'valid_from': day,
            'valid_through': day,
            'classifications': classifications,
        }

    # Check if any observed authority requires cache resolution (municipal or consolidated city-county).
    needs_cache = any(
        level == 'municipal' or (level == 'county' and canonical_county_key(name) in CONSOLIDATED_CITY_COUNTIES)
        for level, name, _ in observed.values()
    )
    if cache is None:
        if not needs_cache:
            return {
                'version': 1,
                'source': 'upstream_gis',
                'valid_from': day,
                'valid_through': day,
                'classifications': {},
            }
        raise LookupError('administration_metadata_unavailable')

    try:
        validate_metadata_cache(cache, day=day, max_age_days=max_age_days, enforce_minimums=enforce_minimums)
    except ValueError as err:
        msg = str(err).lower()
        if 'freshness' in msg:
            raise LookupError('administration_metadata_stale') from err
        if 'effective window' in msg:
            raise LookupError('administration_metadata_expired') from err
        raise LookupError('administration_metadata_invalid') from err

    classifications = {}
    for jkey, (level, name, up_admin) in sorted(observed.items()):
        if up_admin in ('state_administered', 'home_rule_suts', 'home_rule_direct'):
            classifications[jkey] = {
                'name': name,
                'route': up_admin,
                'effective_from': day,
                'effective_through': day,
                'origin': 'upstream_gis',
            }
            continue
        if level in ('municipal', 'county'):
            matched = lookup_in_cache(cache, level, name, day)
            if matched is not None:
                classifications[jkey] = {
                    'name': name,
                    'route': matched['route'],
                    'effective_from': matched['effective_from'],
                    'effective_through': matched['effective_through'],
                    'origin': 'cdor_metadata_cache',
                }
            elif level == 'municipal':
                classifications[jkey] = {
                    'name': name,
                    'route': 'unmatched',
                    'effective_from': day,
                    'effective_through': day,
                    'origin': 'cdor_metadata_cache',
                }

    return {
        'version': 1,
        'source': 'cdor_metadata_cache',
        'cache_sha256': cache['cache_sha256'],
        'generated_at': cache['generated_at'],
        'valid_from': cache['valid_from'],
        'valid_through': cache['valid_through'],
        'sources': {
            k: {'sha256': v['sha256'], 'record_count': v['record_count']}
            for k, v in cache['sources'].items()
        },
        'classifications': classifications,
    }


def state_path_for_cache(cache_path: Path | str) -> Path:
    p = Path(cache_path)
    return p.parent / DEFAULT_STATE_NAME


def _load_lifecycle_state(state_path: Path) -> dict:
    try:
        raw = state_path.read_text(encoding='utf-8')
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


def compute_alert_status(cache_status: str, *, days_until_expiry: int | None,
                         warn_expiry_days: int, consecutive_failures: int,
                         last_error: str | None) -> dict:
    codes = []
    level = 'ok'
    if cache_status in ('missing', 'invalid', 'expired', 'stale'):
        codes.append(f'cache_{cache_status}')
        level = 'error'
    if days_until_expiry is not None and 0 <= days_until_expiry <= warn_expiry_days:
        codes.append('cache_expiring_soon')
        if level == 'ok':
            level = 'warning'
    if consecutive_failures >= 3:
        codes.append('refresh_failing_repeatedly')
        level = 'error'
    elif consecutive_failures > 0:
        codes.append('refresh_retry_pending')
        if level == 'ok':
            level = 'warning'
    if level == 'error':
        action = (
            'Inspect n8n workflow RoTaxMeta0000001 and rootedops-tax-metadata.socket health; '
            'verify tax.colorado.gov reachability and cache permissions.'
        )
    elif level == 'warning':
        action = (
            'Monitor automatic retry or upcoming CDOR DR 1002 publication; '
            'last-known-good metadata remains active within its approved bounds.'
        )
    else:
        action = None
    return {
        'level': level,
        'codes': codes,
        'action': action,
        'last_error': last_error if consecutive_failures > 0 else None,
    }


class AdminMetadataCache:
    """Atomic, mtime/inode-checked file loader for `checkout_tax.py` (reloads with zero restart)."""

    def __init__(self, path: Path | str, *, enforce_minimums: bool = True, state_path: Path | str | None = None):
        self.path = Path(path)
        self.state_path = Path(state_path) if state_path is not None else state_path_for_cache(self.path)
        self._enforce_minimums = enforce_minimums
        self._stat_key = None
        self._cached = None

    def load(self) -> dict | None:
        try:
            st = os.stat(self.path)
        except OSError:
            self._stat_key = None
            self._cached = None
            return None
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        if key != self._stat_key or self._cached is None:
            try:
                raw = self.path.read_text(encoding='utf-8')
                self._cached = json.loads(raw)
                self._stat_key = key
            except (OSError, ValueError):
                self._stat_key = None
                self._cached = None
                return None
        return self._cached

    def resolve(self, evidence: dict, day: str, *, max_age_days: int | None = DEFAULT_MAX_AGE_DAYS) -> dict:
        cache = self.load()
        return resolve_admin_evidence(
            evidence, day, cache=cache, max_age_days=max_age_days,
            enforce_minimums=self._enforce_minimums,
        )

    def health_status(self, day: str, *, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
                      warn_expiry_days: int = DEFAULT_WARN_EXPIRY_DAYS) -> dict:
        state = _load_lifecycle_state(self.state_path)
        failures = int(state.get('consecutive_failures') or 0)
        last_error = state.get('last_error')
        lifecycle = {
            'last_attempt_at': state.get('last_attempt_at'),
            'last_success_at': state.get('last_success_at'),
            'last_outcome': state.get('last_outcome'),
            'last_error': last_error,
            'consecutive_failures': failures,
            'next_retry_after': state.get('next_retry_after'),
            'next_scheduled_run_at': state.get('next_scheduled_run_at'),
            'last_correlation_id': state.get('last_correlation_id'),
        }
        cache = self.load()
        if cache is None:
            alert = compute_alert_status('missing', days_until_expiry=None,
                                         warn_expiry_days=warn_expiry_days,
                                         consecutive_failures=failures, last_error=last_error)
            return {'status': 'missing', 'path_configured': True, 'max_age_days': max_age_days,
                    **lifecycle, 'alert': alert}
        try:
            validate_metadata_cache(cache, day=None, max_age_days=None, enforce_minimums=self._enforce_minimums)
        except ValueError:
            alert = compute_alert_status('invalid', days_until_expiry=None,
                                         warn_expiry_days=warn_expiry_days,
                                         consecutive_failures=failures, last_error=last_error)
            return {'status': 'invalid', 'path_configured': True, 'max_age_days': max_age_days,
                    **lifecycle, 'alert': alert}
        gen_dt = datetime.fromisoformat(cache['generated_at'].replace('Z', '+00:00'))
        ref_date = date.fromisoformat(day)
        age_days = (ref_date - gen_dt.date()).days
        valid_through_date = date.fromisoformat(cache['valid_through'])
        days_until_expiry = (valid_through_date - ref_date).days
        if not (cache['valid_from'] <= day <= cache['valid_through']):
            status = 'expired'
        elif age_days > max_age_days or age_days < -1:
            status = 'stale'
        else:
            status = 'fresh'
        alert = compute_alert_status(status, days_until_expiry=days_until_expiry,
                                     warn_expiry_days=warn_expiry_days,
                                     consecutive_failures=failures, last_error=last_error)
        return {
            'status': status,
            'source': 'cdor_metadata_cache',
            'generated_at': cache['generated_at'],
            'valid_from': cache['valid_from'],
            'valid_through': cache['valid_through'],
            'days_until_expiry': days_until_expiry,
            'age_days': age_days,
            'max_age_days': max_age_days,
            'cache_sha256': cache['cache_sha256'],
            'sources': {
                k: {field: v[field] for field in ('edition', 'effective_date', 'sha256', 'record_count') if field in v}
                for k, v in cache['sources'].items()
            },
            'completeness': cache['completeness'],
            **lifecycle,
            'alert': alert,
        }


def _fetch_cdor_bytes(url: str, *, opener=None) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname != ALLOWED_CDOR_HOST:
        raise ValueError(f'Refused fetch outside https://{ALLOWED_CDOR_HOST}')
    if opener is not None:
        req = Request(url, headers={'Accept': '*/*', 'User-Agent': 'RootedOps-CO-Admin-Metadata/2'})
        with opener.open(req, timeout=20) as resp:
            data = resp.read(MAX_FETCH_BYTES + 1)
        if len(data) > MAX_FETCH_BYTES:
            raise ValueError(f'Response from {url} exceeded {MAX_FETCH_BYTES} bytes')
        return data
    curl_bin = shutil.which('curl')
    if curl_bin:
        proc = subprocess.run(
            [
                curl_bin, '--fail', '--silent', '--show-error', '--location',
                '--proto', '=https', '--proto-redir', '=https',
                '--max-redirs', '5', '--max-time', '25',
                '--max-filesize', str(MAX_FETCH_BYTES),
                url,
            ],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise ValueError(f'Failed to fetch {url}: {proc.stderr.decode("utf-8", errors="replace").strip()}')
        if len(proc.stdout) > MAX_FETCH_BYTES:
            raise ValueError(f'Response from {url} exceeded {MAX_FETCH_BYTES} bytes')
        return proc.stdout
    client = build_opener(ProxyHandler({}), _SameHostRedirectHandler)
    req = Request(url, headers={'Accept': '*/*', 'User-Agent': 'RootedOps-CO-Admin-Metadata/2'})
    with client.open(req, timeout=20) as resp:
        data = resp.read(MAX_FETCH_BYTES + 1)
    if len(data) > MAX_FETCH_BYTES:
        raise ValueError(f'Response from {url} exceeded {MAX_FETCH_BYTES} bytes')
    return data


def discover_official_dr1002_url(index_html: bytes) -> str:
    text = index_html.decode('utf-8', errors='replace')
    matches = re.findall(r'href="([^"]*Colorado_Jurisdiction_Codes_Rates_[^"]+\.xlsx)"', text, re.I)
    if not matches:
        raise ValueError('Could not discover official DR 1002 XLSX link from CDOR lookup page')
    # Choose the latest period by (year, half_year).
    best = None
    for href in matches:
        full = urljoin(LOOKUP_INDEX_URL, href)
        try:
            edition, vf, vt = infer_dr1002_window_from_url(full)
        except ValueError:
            continue
        if best is None or (vf, vt) > (best[1], best[2]):
            best = (full, vf, vt, edition)
    if best is None:
        raise ValueError('No parseable DR 1002 XLSX period discovered on CDOR lookup page')
    return best[0]


def discover_official_tax_memo_url(changes_html: bytes) -> str | None:
    text = changes_html.decode('utf-8', errors='replace')
    matches = re.findall(r'href="([^"]*Tax_Memo_[^"]+\.docx)"', text, re.I)
    if not matches:
        return None
    return urljoin(RATE_CHANGES_URL, matches[0])


def atomic_write_json(path: Path, payload: dict, *, mode: int = 0o640) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, indent=2, sort_keys=True) + '\n'
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.co-admin-metadata-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        Path(tmp).unlink(missing_ok=True)


def run_managed_refresh(
    *,
    cache_path: Path,
    state_path: Path | None = None,
    lock_path: Path | None = None,
    interval_seconds: int = 21600,
    max_age_hours: int = 20,
    warn_expiry_days: int = DEFAULT_WARN_EXPIRY_DAYS,
    force: bool = False,
    reason: str = 'scheduled',
    correlation_id: str | None = None,
    now_dt: datetime | None = None,
    refresher=None,
    enforce_minimums: bool = True,
) -> tuple[int, dict]:
    """Execute one locked, backoff-aware, last-known-good-preserving metadata refresh cycle.

    Returns ``(http_status, sanitized_body)`` suitable for n8n orchestration and monitoring.
    """
    cache_path = Path(cache_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_state = Path(state_path) if state_path is not None else state_path_for_cache(cache_path)
    resolved_lock = Path(lock_path) if lock_path is not None else (cache_path.parent / DEFAULT_LOCK_NAME)
    current_dt = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = current_dt.strftime('%Y-%m-%dT%H:%M:%SZ')
    today = current_dt.date().isoformat()
    next_run_iso = (current_dt + timedelta(seconds=interval_seconds)).strftime('%Y-%m-%dT%H:%M:%SZ')

    lock_fd = open(resolved_lock, 'a', encoding='utf-8')
    try:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 409, {
                'component': 'tax_metadata',
                'status': 'busy',
                'detail': 'Another Colorado tax metadata refresh is already in progress',
                'correlation_id': correlation_id,
            }

        state = _load_lifecycle_state(resolved_state)
        loader = AdminMetadataCache(cache_path, enforce_minimums=enforce_minimums, state_path=resolved_state)
        existing_cache = loader.load()
        existing_valid = False
        existing_age_hours = None
        existing_sha = None
        if existing_cache is not None:
            try:
                validate_metadata_cache(existing_cache, day=today, max_age_days=None,
                                        enforce_minimums=enforce_minimums)
                existing_valid = True
                existing_sha = existing_cache['cache_sha256']
                gen_dt = datetime.fromisoformat(existing_cache['generated_at'].replace('Z', '+00:00'))
                existing_age_hours = max(0.0, (current_dt - gen_dt).total_seconds() / 3600.0)
            except ValueError:
                existing_valid = False

        # Respect exponential backoff after transient upstream failures unless explicitly forced.
        next_retry_raw = state.get('next_retry_after')
        if next_retry_raw and not force:
            try:
                retry_dt = datetime.fromisoformat(str(next_retry_raw).replace('Z', '+00:00'))
                if current_dt < retry_dt:
                    state['next_scheduled_run_at'] = next_run_iso
                    state['last_correlation_id'] = correlation_id
                    atomic_write_json(resolved_state, state)
                    health = loader.health_status(today, warn_expiry_days=warn_expiry_days)
                    return 200, {
                        'component': 'tax_metadata',
                        'status': 'backoff',
                        'reason': reason,
                        'correlation_id': correlation_id,
                        'observed_at': now_iso,
                        'next_retry_after': next_retry_raw,
                        'last_error': state.get('last_error'),
                        'consecutive_failures': int(state.get('consecutive_failures') or 0),
                        'last_known_good_preserved': existing_valid,
                        'cache': health,
                    }
            except ValueError:
                pass

        # Skip redundant upstream fetches when the cache is already valid and within max_age_hours.
        if existing_valid and not force and existing_age_hours is not None and existing_age_hours < max_age_hours:
            state['next_scheduled_run_at'] = next_run_iso
            state['last_correlation_id'] = correlation_id
            state['last_outcome'] = 'idle'
            atomic_write_json(resolved_state, state)
            health = loader.health_status(today, warn_expiry_days=warn_expiry_days)
            expiring = health.get('days_until_expiry') is not None and health['days_until_expiry'] <= warn_expiry_days
            return 200, {
                'component': 'tax_metadata',
                'status': 'attention' if expiring else 'idle',
                'refreshed': False,
                'changed': False,
                'reason': reason,
                'correlation_id': correlation_id,
                'observed_at': now_iso,
                'next_scheduled_run_at': next_run_iso,
                'cache': health,
            }

        # Perform authoritative upstream refresh into cache_path (atomic write ONLY after validation).
        try:
            if refresher is not None:
                new_cache = refresher(cache_path)
                validate_metadata_cache(new_cache, day=None, max_age_days=None,
                                        enforce_minimums=enforce_minimums)
                if not cache_path.is_file() or json.loads(cache_path.read_text(encoding='utf-8')).get('cache_sha256') != new_cache['cache_sha256']:
                    atomic_write_json(cache_path, new_cache)
            else:
                new_cache = refresh_cache(output=cache_path, enforce_minimums=enforce_minimums)
            changed = existing_sha != new_cache['cache_sha256']
            state.update({
                'last_attempt_at': now_iso,
                'last_success_at': now_iso,
                'last_outcome': 'ok',
                'last_error': None,
                'consecutive_failures': 0,
                'next_retry_after': None,
                'next_scheduled_run_at': next_run_iso,
                'last_correlation_id': correlation_id,
                'last_reason': reason,
                'last_cache_sha256': new_cache['cache_sha256'],
            })
            atomic_write_json(resolved_state, state)
            health = loader.health_status(today, warn_expiry_days=warn_expiry_days)
            expiring = health.get('days_until_expiry') is not None and health['days_until_expiry'] <= warn_expiry_days
            return 200, {
                'component': 'tax_metadata',
                'status': 'attention' if expiring else 'ok',
                'refreshed': True,
                'changed': changed,
                'reason': reason,
                'correlation_id': correlation_id,
                'observed_at': now_iso,
                'next_scheduled_run_at': next_run_iso,
                'cache_sha256': new_cache['cache_sha256'],
                'valid_from': new_cache['valid_from'],
                'valid_through': new_cache['valid_through'],
                'completeness': new_cache['completeness'],
                'cache': health,
            }
        except Exception as exc:
            # Preserve existing last-known-good cache completely untouched!
            failures = int(state.get('consecutive_failures') or 0) + 1
            backoff_sec = min(BASE_RETRY_BACKOFF_SECONDS * (2 ** (failures - 1)), MAX_RETRY_BACKOFF_SECONDS)
            retry_iso = (current_dt + timedelta(seconds=backoff_sec)).strftime('%Y-%m-%dT%H:%M:%SZ')
            sanitized_err = f'{type(exc).__name__}: {str(exc)[:180]}'
            state.update({
                'last_attempt_at': now_iso,
                'last_outcome': 'error',
                'last_error': sanitized_err,
                'consecutive_failures': failures,
                'next_retry_after': retry_iso,
                'next_scheduled_run_at': next_run_iso,
                'last_correlation_id': correlation_id,
                'last_reason': reason,
            })
            atomic_write_json(resolved_state, state)
            health = loader.health_status(today, warn_expiry_days=warn_expiry_days)
            return 502, {
                'component': 'tax_metadata',
                'status': 'error',
                'refreshed': False,
                'reason': reason,
                'correlation_id': correlation_id,
                'observed_at': now_iso,
                'error': sanitized_err,
                'consecutive_failures': failures,
                'next_retry_after': retry_iso,
                'last_known_good_preserved': existing_valid,
                'cache': health,
            }
    finally:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        finally:
            lock_fd.close()


def refresh_cache(
    *,
    output: Path,
    dr1002_path: Path | None = None,
    suts_path: Path | None = None,
    tax_memo_path: Path | None = None,
    dr1002_url: str | None = None,
    dr1002_edition: str | None = None,
    valid_from: str | None = None,
    valid_through: str | None = None,
    tax_memo_effective_date: str | None = None,
    include_tax_memo: bool = True,
    enforce_minimums: bool = True,
    opener=None,
) -> dict:
    """Refresh the source-derived administration metadata cache from official CDOR sources or local files."""
    if dr1002_path is not None:
        dr_raw = dr1002_path.read_bytes()
        resolved_dr_url = dr1002_url or f'file://{dr1002_path.name}'
        if dr1002_path.suffix.lower() == '.xlsx':
            dr_rows, _ = parse_dr1002_xlsx_bytes(dr_raw)
        else:
            dr_rows = _parse_tabular_bytes(dr_raw, is_json=(dr1002_path.suffix.lower() == '.json'))
    else:
        if not dr1002_url:
            index_raw = _fetch_cdor_bytes(LOOKUP_INDEX_URL, opener=opener)
            dr1002_url = discover_official_dr1002_url(index_raw)
        resolved_dr_url = dr1002_url
        dr_raw = _fetch_cdor_bytes(resolved_dr_url, opener=opener)
        dr_rows, _ = parse_dr1002_xlsx_bytes(dr_raw)

    if not valid_from or not valid_through or not dr1002_edition:
        inferred_ed, inferred_vf, inferred_vt = infer_dr1002_window_from_url(resolved_dr_url)
        dr1002_edition = dr1002_edition or inferred_ed
        valid_from = valid_from or inferred_vf
        valid_through = valid_through or inferred_vt

    if suts_path is not None:
        suts_raw = suts_path.read_bytes()
        if suts_path.suffix.lower() in ('.html', '.htm'):
            suts_rows = parse_suts_html_bytes(suts_raw)
        else:
            suts_rows = _parse_tabular_bytes(suts_raw, is_json=(suts_path.suffix.lower() == '.json'))
    else:
        suts_raw = _fetch_cdor_bytes(SUTS_URL, opener=opener)
        suts_rows = parse_suts_html_bytes(suts_raw)

    memo_raw = None
    memo_delta = None
    memo_url = None
    if tax_memo_path is not None:
        memo_raw = tax_memo_path.read_bytes()
        memo_delta = parse_tax_memo_docx_bytes(memo_raw)
        memo_url = f'file://{tax_memo_path.name}'
    elif include_tax_memo and dr1002_path is None:
        changes_raw = _fetch_cdor_bytes(RATE_CHANGES_URL, opener=opener)
        memo_url = discover_official_tax_memo_url(changes_raw)
        if memo_url:
            memo_raw = _fetch_cdor_bytes(memo_url, opener=opener)
            memo_delta = parse_tax_memo_docx_bytes(memo_raw)
            eff = memo_delta.get('effective_date')
            # Only apply a memo that extends beyond or within the current DR 1002 window.
            if not eff or eff < valid_from:
                memo_raw = memo_delta = memo_url = None

    cache = build_metadata_cache(
        dr1002_raw=dr_raw,
        dr1002_rows=dr_rows,
        dr1002_url=resolved_dr_url,
        dr1002_edition=dr1002_edition,
        suts_raw=suts_raw,
        suts_rows=suts_rows,
        suts_url=SUTS_URL,
        valid_from=valid_from,
        valid_through=valid_through,
        tax_memo_raw=memo_raw,
        tax_memo_delta=memo_delta,
        tax_memo_url=memo_url,
        tax_memo_effective_date=tax_memo_effective_date,
        enforce_minimums=enforce_minimums,
    )
    validate_metadata_cache(cache, enforce_minimums=enforce_minimums)
    atomic_write_json(output, cache)
    return cache


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    p_ref = sub.add_parser('refresh', help='Fetch official CDOR DR 1002/SUTS (or local fixtures) and atomically write cache')
    p_ref.add_argument('--output', type=Path, required=True)
    p_ref.add_argument('--dr1002', type=Path)
    p_ref.add_argument('--suts', type=Path)
    p_ref.add_argument('--tax-memo', type=Path)
    p_ref.add_argument('--dr1002-url')
    p_ref.add_argument('--dr1002-edition')
    p_ref.add_argument('--valid-from')
    p_ref.add_argument('--valid-through')
    p_ref.add_argument('--tax-memo-effective-date')
    p_ref.add_argument('--no-tax-memo', action='store_true')

    p_ver = sub.add_parser('verify', help='Verify metadata cache seal, provenance, completeness, and freshness')
    p_ver.add_argument('--cache', type=Path, required=True)
    p_ver.add_argument('--as-of', default=datetime.now(timezone.utc).date().isoformat())
    p_ver.add_argument('--max-age-days', type=int, default=DEFAULT_MAX_AGE_DAYS)

    p_lkp = sub.add_parser('lookup', help='Inspect effective-dated administration classification for one municipality')
    p_lkp.add_argument('--cache', type=Path, required=True)
    p_lkp.add_argument('--municipality', required=True)
    p_lkp.add_argument('--as-of', default=datetime.now(timezone.utc).date().isoformat())

    args = parser.parse_args(argv)
    if args.command == 'refresh':
        cache = refresh_cache(
            output=args.output,
            dr1002_path=args.dr1002,
            suts_path=args.suts,
            tax_memo_path=args.tax_memo,
            dr1002_url=args.dr1002_url,
            dr1002_edition=args.dr1002_edition,
            valid_from=args.valid_from,
            valid_through=args.valid_through,
            tax_memo_effective_date=args.tax_memo_effective_date,
            include_tax_memo=not args.no_tax_memo,
        )
        print(json.dumps({
            'status': 'refreshed',
            'output': str(args.output),
            'cache_sha256': cache['cache_sha256'],
            'generated_at': cache['generated_at'],
            'valid_from': cache['valid_from'],
            'valid_through': cache['valid_through'],
            'completeness': cache['completeness'],
            'sources': cache['sources'],
        }, indent=2, sort_keys=True))
        return 0
    if args.command == 'verify':
        loader = AdminMetadataCache(args.cache)
        cache = loader.load()
        if cache is None:
            parser.exit(2, f'Cache file not found: {args.cache}\n')
        validate_metadata_cache(cache, day=args.as_of, max_age_days=args.max_age_days)
        print(json.dumps(loader.health_status(args.as_of, max_age_days=args.max_age_days), indent=2, sort_keys=True))
        return 0
    if args.command == 'lookup':
        cache = json.loads(args.cache.read_text(encoding='utf-8'))
        validate_metadata_cache(cache, day=args.as_of)
        hit = lookup_in_cache(cache, 'municipal', args.municipality, args.as_of)
        print(json.dumps({
            'municipality': args.municipality,
            'authority_id': f'municipal:{authority_id(args.municipality)}',
            'as_of': args.as_of,
            'matched': hit is not None,
            'classification': hit or {'route': 'unmatched'},
        }, indent=2, sort_keys=True))
        return 0
    return 1


if __name__ == '__main__':
    sys.exit(main())
