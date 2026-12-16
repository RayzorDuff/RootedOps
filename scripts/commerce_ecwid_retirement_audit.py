#!/usr/bin/env python3
"""Read-only Ecwid retirement gate verifier (Work Package G6).

Evaluates repository and operator-supplied evidence for each Ecwid retirement gate
without modifying production services, credentials, or external subscriptions.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

REQUIRED_ARCHIVE_FILES = (
    'ecwid-orders.json',
    'ecwid-products.json',
    'ecwid-customers.json',
)

OPERATOR_ATTESTATION_GATES = (
    ('clover_continuity_confirmed', 'Merchant-specific Clover continuity confirmation after Ecwid-only cancellation (#26)'),
    ('google_meta_feeds_cutover_verified', 'Google Merchant Center and Meta catalog replacement feeds verified (#155)'),
    ('customer_accounts_verified', 'Migrated WooCommerce customer password setup and order history verified (#156)'),
    ('historical_accounting_reconciled', 'Historical Ecwid orders/refunds/tenders reconciled with ERPNext without duplicate postings (#131)'),
    ('physical_fulfillment_accepted', 'End-to-end WooCommerce checkout through physical fulfillment, postage, tracking and customer email accepted'),
    ('open_ecwid_orders_closed', 'All open Ecwid orders fulfilled, refunded, or dispositioned'),
    ('deployment_recovery_qualified', 'Persistent ERPNext image and populated Test3 restore recovery qualified (#239, #264)'),
)


def parse_env_flag(env_path: Path, key: str):
    if not env_path or not env_path.is_file():
        return None
    for line in env_path.read_text().splitlines():
        name, sep, val = line.partition('=')
        if sep and name.strip() == key:
            return val.strip()
    return None


def verify_archive_manifest(archive_dir: Path) -> dict:
    if not archive_dir or not archive_dir.is_dir():
        return dict(ok=False, reason='archive_directory_missing', verified_files=[])
    sums_path = archive_dir / 'SHA256SUMS'
    if not sums_path.is_file():
        return dict(ok=False, reason='sha256sums_missing', verified_files=[])
    recorded = {}
    for line in sums_path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        match = re.match(r'^([a-f0-9]{64})\s+\*?(.+)$', line)
        if not match:
            return dict(ok=False, reason='malformed_sha256sums', verified_files=[])
        recorded[match.group(2)] = match.group(1)
    missing = [name for name in REQUIRED_ARCHIVE_FILES if name not in recorded]
    if missing:
        return dict(ok=False, reason='missing_required_archive_files', missing=missing, verified_files=[])
    verified = []
    for name, expected in sorted(recorded.items()):
        target = (archive_dir / name).resolve()
        if not target.is_relative_to(archive_dir.resolve()) or not target.is_file():
            return dict(ok=False, reason=f'missing_file:{name}', verified_files=verified)
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual != expected:
            return dict(ok=False, reason=f'checksum_mismatch:{name}', verified_files=verified)
        verified.append(name)
    return dict(ok=True, verified_files=verified)


def inspect_n8n_ecwid_workflows(mp_repo: Path) -> dict:
    if not mp_repo or not (mp_repo / 'n8n' / 'workflows').is_dir():
        return dict(ok=False, reason='mp_workflows_unavailable', active_ecwid_workflows=[])
    active = []
    inspected = []
    for wf in sorted((mp_repo / 'n8n' / 'workflows').glob('*.json')):
        text = wf.read_text()
        if 'app.ecwid.com' not in text and 'ecwid/order_updated' not in text:
            continue
        data = json.loads(text)
        inspected.append(wf.name)
        if data.get('active') is True:
            active.append(wf.name)
    return dict(ok=len(active) == 0, inspected=inspected, active_ecwid_workflows=active)


def evaluate_gates(*, env_path: Path = None, mp_repo: Path = None,
                   archive_dir: Path = None, attestations_path: Path = None) -> dict:
    gates = []
    ecwid_flag = parse_env_flag(env_path, 'MP_SYNC_ECWID_ENABLED') if env_path else None
    gates.append(dict(
        gate='ecwid_writer_flag_disabled',
        ok=(ecwid_flag is not None and ecwid_flag.lower() == 'false'),
        detail=f'MP_SYNC_ECWID_ENABLED={ecwid_flag or "<unset>"}',
    ))

    wf = inspect_n8n_ecwid_workflows(mp_repo) if mp_repo else dict(ok=False, reason='not_checked')
    gates.append(dict(gate='n8n_ecwid_writers_inactive', ok=bool(wf.get('ok')), detail=wf))

    arch = verify_archive_manifest(archive_dir) if archive_dir else dict(ok=False, reason='not_provided')
    gates.append(dict(gate='final_ecwid_archive_verified', ok=bool(arch.get('ok')), detail=arch))

    attestations = {}
    if attestations_path and attestations_path.is_file():
        attestations = json.loads(attestations_path.read_text())
    for key, desc in OPERATOR_ATTESTATION_GATES:
        entry = attestations.get(key) if isinstance(attestations, dict) else None
        ok = (
            isinstance(entry, dict)
            and entry.get('approved') is True
            and bool(str(entry.get('reference') or '').strip())
            and bool(str(entry.get('verified_at') or '').strip())
        )
        gates.append(dict(
            gate=key,
            ok=ok,
            description=desc,
            reference=(entry.get('reference') if isinstance(entry, dict) else None),
        ))

    blockers = [g['gate'] for g in gates if not g['ok']]
    return dict(
        decision='READY' if not blockers else 'NOT_READY',
        ready=(len(blockers) == 0),
        blocker_count=len(blockers),
        blockers=blockers,
        gates=gates,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path)
    parser.add_argument('--mp-repo', type=Path)
    parser.add_argument('--archive-dir', type=Path)
    parser.add_argument('--attestations', type=Path)
    args = parser.parse_args()
    report = evaluate_gates(
        env_path=args.env_file,
        mp_repo=args.mp_repo,
        archive_dir=args.archive_dir,
        attestations_path=args.attestations,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    sys.exit(0 if report['ready'] else 1)


if __name__ == '__main__':
    main()
