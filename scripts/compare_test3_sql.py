#!/usr/bin/env python3
"""Compare private Test3 SQL row multisets; no row contents are printed.

This does not prove archive equivalence or independent restoration. Changed
tables remain explicit and need classification before consistency acceptance.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re


def summarize(rows):
    return {'rows': len(rows), 'sha256': hashlib.sha256(
        ''.join(sorted(rows)).encode()).hexdigest()}


def postgres(data):
    result, table, rows = {}, None, []
    for line in data.splitlines(keepends=True):
        if table is not None:
            if line.rstrip(b'\r\n') == bytes((92, 46)):
                if table in result:
                    raise ValueError('Duplicate COPY section')
                result[table] = summarize(rows)
                table, rows = None, []
            else:
                rows.append(hashlib.sha256(line.rstrip(b'\r\n')).hexdigest())
        elif line.startswith(b'COPY ') and line.rstrip().endswith(b' FROM stdin;'):
            table = line.strip().decode('utf-8')
    if table is not None:
        raise ValueError('Unterminated COPY')
    if not result:
        raise ValueError('No COPY sections')
    return result


MYSQL_RECORD = re.compile(
    rb'(?m)^USE [\x60]((?:[\x60][\x60]|[^\x60])*)[\x60];|'
    rb'^INSERT INTO [\x60]((?:[\x60][\x60]|[^\x60])*)[\x60]'
    rb'(?:[ ]*\([^;\n]*\))?[ ]+VALUES[ ]*')


def mariadb(data):
    """Frame extended INSERT tuples, including literal newlines inside strings."""
    tables, database, position = {}, None, 0
    while (match := MYSQL_RECORD.search(data, position)) is not None:
        if match.group(1) is not None:
            database = match.group(1).decode('utf-8')
            position = match.end()
            continue
        if database is None:
            raise ValueError('INSERT without explicit database')
        rows = tables.setdefault(database+'.'+match.group(2).decode('utf-8'), [])
        i, start, depth, quoted = match.end(), None, 0, False
        while i < len(data):
            char = data[i]
            if quoted:
                if char == 92:
                    i += 2
                    continue
                if char == 39:
                    if i+1 < len(data) and data[i+1] == 39:
                        i += 2
                        continue
                    quoted = False
            elif char == 39:
                quoted = True
            elif char == 40:
                if depth == 0:
                    start = i
                depth += 1
            elif char == 41:
                depth -= 1
                if depth < 0:
                    raise ValueError('Invalid INSERT tuple')
                if depth == 0:
                    rows.append(hashlib.sha256(data[start:i+1]).hexdigest())
                    start = None
            elif char == 59 and depth == 0:
                position = i+1
                break
            elif depth == 0 and char not in b', \r\n\t':
                raise ValueError('Unexpected INSERT syntax')
            i += 1
        else:
            raise ValueError('Unterminated INSERT')
        if quoted or depth or start is not None:
            raise ValueError('Unterminated SQL string/tuple')
    if not tables:
        raise ValueError('No INSERT tuples')
    return {table: summarize(rows) for table, rows in tables.items()}


def compare(left, right):
    manifests = [json.loads((root/'meta/recovery-bundle.json').read_text())
                 for root in (left, right)]
    if any(m.get('format_version') != 2 or
           m.get('capture', {}).get('test_only') is not True for m in manifests):
        raise ValueError('Only marked format-2 test captures may be compared')
    if {m['capture']['quiesce_mode'] for m in manifests} != {'global', 'grouped'}:
        raise ValueError('Require one grouped and one global capture')
    identity = lambda m: sorted((r['project'], r['service'], r['container_id'],
                                r['image_id'], r['running']) for r in m['services'])
    if identity(manifests[0]) != identity(manifests[1]):
        raise ValueError('Source container/image/running identities differ')
    names = [{p.name for p in (root/'db').glob('*.sql.gz')} for root in (left, right)]
    if not names[0] or names[0] != names[1]:
        raise ValueError('SQL payload coverage differs')
    report = {'same_source_inventory': True, 'databases': {}}
    for name in sorted(names[0]):
        parser = mariadb if 'all-databases' in name else postgres
        values = [parser(gzip.decompress((root/'db'/name).read_bytes()))
                  for root in (left, right)]
        changed = sorted(t for t in values[0].keys() | values[1].keys()
                         if values[0].get(t) != values[1].get(t))
        report['databases'][name] = {'left_tables_with_rows': len(values[0]),
            'right_tables_with_rows': len(values[1]), 'changed_tables': changed,
            'left_rows': sum(r['rows'] for r in values[0].values()),
            'right_rows': sum(r['rows'] for r in values[1].values())}
    report['changed_tables'] = sum(len(r['changed_tables']) for r in report['databases'].values())
    report['sql_rows_identical'] = report['changed_tables'] == 0
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('left', type=Path)
    parser.add_argument('right', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    result = compare(args.left, args.right)
    args.report.write_text(json.dumps(result, indent=2)+'\n')
    args.report.chmod(0o600)
    print(json.dumps({k: result[k] for k in
                      ('same_source_inventory', 'changed_tables', 'sql_rows_identical')}))
