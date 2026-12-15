#!/usr/bin/env python3
"""Review or stage existing pilot credentials into the persistent dotenv.

Never aliases names, rotates credentials, overwrites an existing value, imports
operator read-only DSNs as worker DSNs, or writes directly to the live dotenv.
"""
import argparse
import json
import os
from pathlib import Path
import re
import stat
from commerce_order_worker_env import ROLES

RECEIVER_KEYS = ROLES['receiver']['required']
WORKER_KEYS = ROLES['worker']['required'] | ROLES['worker']['optional']
KEY_PATTERN = re.compile(r'^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=\s*(.*)$')


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) & 0o077:
            raise ValueError('Expected private regular file')
        return stream.read()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def collect(path, allowed):
    data = json.loads(read_private(path), object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise ValueError('Expected JSON object')
    result = {}
    for key in sorted(allowed & data.keys()):
        value = data[key]
        if (not isinstance(value, str) or not value or value != value.strip()
                or any(c in value for c in ('\n', '\r', '\x00', '"', "'", '\\'))
                or value.startswith('#')):
            raise ValueError('Setting requires private review: ' + key)
        result[key] = value
    return result


def plan(dotenv, receiver, worker):
    original = read_private(dotenv)
    candidates = {}
    conflicts = set()
    for source in (collect(receiver, RECEIVER_KEYS), collect(worker, WORKER_KEYS)):
        for key, value in source.items():
            if key in candidates and candidates[key] != value:
                conflicts.add(key)
            candidates[key] = value
    existing = {}
    for line in original.splitlines():
        match = KEY_PATTERN.match(line)
        if match:
            key, value = match.groups()
            if key in candidates and key in existing:
                conflicts.add(key)
            existing[key] = value.strip()
    for key in candidates.keys() & existing.keys():
        if existing[key] not in ('', '""', "''") and candidates[key] != existing[key]:
            conflicts.add(key)
    additions = {k: v for k, v in candidates.items() if k not in existing}
    empty = {k for k, v in existing.items() if v in ('', '""', "''")}
    pending = candidates.keys() & empty
    report = dict(
        unconfigured_existing=sorted(pending),
        conflicts=sorted(conflicts),
        additions=sorted(additions),
        unchanged=sorted(candidates.keys() & existing.keys() - conflicts - empty),
        missing_by_role={role: sorted(spec['required'] - ((existing.keys() - empty) | candidates.keys()))
                         for role, spec in ROLES.items()},
    )
    return report, original, additions


def stage(dotenv, receiver, worker, output, *, verified_empty=()):
    report, original, additions = plan(dotenv, receiver, worker)
    pending = set(report['unconfigured_existing'])
    if report['conflicts'] or pending != set(verified_empty):
        raise ValueError('Conflicting or unconfigured existing values; review privately before staging')
    if pending:
        # Only explicitly reviewed empty assignments can be filled; preserve all other lines.
        values = collect(worker, WORKER_KEYS)
        values.update(collect(receiver, RECEIVER_KEYS))
        lines = []
        for line in original.splitlines(keepends=True):
            match = KEY_PATTERN.match(line.rstrip('\r\n'))
            if match and match.group(1) in pending:
                key = match.group(1)
                line = f'{key}={values[key]}\n'
            lines.append(line)
        original = ''.join(lines)
    if output.resolve() == dotenv.resolve():
        raise ValueError('Output must not be the live dotenv')
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(original)
            if original and not original.endswith('\n'):
                stream.write('\n')
            for key, value in sorted(additions.items()):
                stream.write(f'{key}={value}\n')
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dotenv', required=True, type=Path)
    parser.add_argument('--receiver', required=True, type=Path)
    parser.add_argument('--worker', required=True, type=Path)
    parser.add_argument('--stage', type=Path)
    parser.add_argument('--verified-empty', action='append', default=[],
                        choices=sorted(RECEIVER_KEYS | WORKER_KEYS),
                        help='Explicitly approved empty setting to fill from the pilot')
    args = parser.parse_args()
    try:
        report = (stage(args.dotenv, args.receiver, args.worker, args.stage,
                        verified_empty=args.verified_empty)
                  if args.stage else plan(args.dotenv, args.receiver, args.worker)[0])
    except (ValueError, OSError) as error:
        # Do not emit exception text from parsers or private input.
        print(json.dumps(dict(ok=False, error_type=type(error).__name__)))
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(bool(report['conflicts'] or (report['unconfigured_existing'] and not args.stage)))


if __name__ == '__main__':
    raise SystemExit(main())
