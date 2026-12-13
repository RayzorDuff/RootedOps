#!/usr/bin/env python3
"""Repeatable Git-managed deployment, migration, verification and fencing for Commerce Release B.

Separates installation, policy approval, activation and production verification:
- `install` stages systemd units and projects role-scoped .env files from the
  established private RootedOps .env without starting or enabling any writers.
- `migrate-config` upgrades a legacy commerce-order.json in place while
  preserving existing identities/cutoffs and keeping all writer flags disabled.
- `verify` checks installed revisions, unit hardening, config safety and
  volatile authorization state, emitting a redacted JSON readiness report.
- `activate` writes a single component's volatile /run authorization marker
  only when supplied with the exact reviewed policy SHA-256.
- `rollback` removes volatile authorization markers so financial, catalog and
  external writers cannot run (including after restore or reboot).
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from commerce_order_worker_env import ROLES, project as project_env  # noqa: E402

SYSTEMD_UNITS = (
    'rootedops-order-receiver.service',
    'rootedops-order-operator.service',
    'rootedops-order-admission.service',
    'rootedops-order-admission.timer',
    'rootedops-checkout-tax.service',
    'rootedops-catalog-tax.service',
    'rootedops-catalog-tax.timer',
    'rootedops-catalog-participant@.service',
)

COMPONENT_MARKERS = {
    'operator': ('commerce-order-operator-authorized',),
    'receiver': ('commerce-order-receiver-authorized',),
    'checkout-tax': ('commerce-checkout-tax-authorized',),
    'catalog-participants': (
        'catalog-participant-erp-authorized',
        'catalog-participant-worker-authorized',
        'catalog-participant-woo-authorized',
        'catalog-participant-checkout-authorized',
    ),
    'catalog-tax': ('catalog-tax-authorized',),
    'admission': ('commerce-order-worker-authorized',),
    'gift-admission': ('commerce-order-worker-authorized',),
}

COMPONENT_UNITS = {
    'operator': ('rootedops-order-operator.service',),
    'receiver': ('rootedops-order-receiver.service',),
    'checkout-tax': ('rootedops-checkout-tax.service',),
    'catalog-participants': (
        'rootedops-catalog-participant@erp.service',
        'rootedops-catalog-participant@worker.service',
        'rootedops-catalog-participant@woo.service',
        'rootedops-catalog-participant@checkout.service',
    ),
    'catalog-tax': ('rootedops-catalog-tax.timer', 'rootedops-catalog-tax.service'),
    'admission': ('rootedops-order-admission.timer', 'rootedops-order-admission.service'),
    'gift-admission': ('rootedops-order-admission.timer', 'rootedops-order-admission.service'),
}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_revision(repo: Path) -> str:
    try:
        result = subprocess.run(
            ['git', '-C', str(repo), 'rev-parse', 'HEAD'],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        return result.stdout.strip()
    except Exception:
        return 'unknown'


def atomic_write_private(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def install_units(repo: Path, systemd_dir: Path, *, dry_run: bool = False) -> list:
    installed = []
    source_dir = repo / 'config' / 'systemd'
    for name in SYSTEMD_UNITS:
        src = source_dir / name
        if not src.is_file():
            raise FileNotFoundError(f'Missing systemd unit in repository: {name}')
        text = src.read_text()
        if 'WantedBy=' in text:
            raise ValueError(f'Unit {name} must not define WantedBy= (writers must remain inactive on install)')
        dst = systemd_dir / name
        if not dry_run:
            systemd_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_private(dst, text, mode=0o644)
        installed.append(dict(unit=name, sha256=hashlib.sha256(text.encode()).hexdigest()))
    return installed


def project_roles(dotenv: Path, run_dir: Path, roles: list, *, dry_run: bool = False) -> list:
    projected = []
    role_files = {
        'receiver': 'commerce-order-receiver.env',
        'worker': 'commerce-order-worker.env',
        'gift-worker': 'commerce-order-worker.env',
        'operator': 'commerce-order-operator.env',
        'checkout-tax': 'commerce-checkout-tax.env',
        'catalog-tax': 'commerce-catalog-tax.env',
        'catalog-participant': 'commerce-catalog-participant.env',
    }
    for role in roles:
        if role not in ROLES:
            raise ValueError(f'Unsupported role: {role}')
        dst = run_dir / role_files[role]
        if not dry_run:
            run_dir.mkdir(parents=True, exist_ok=True)
            project_env(dotenv, dst, role)
        projected.append(dict(role=role, target=dst.name, projected=not dry_run))
    return projected


def migrate_legacy_config(source: Path, destination: Path, *, preserve_enabled: bool = False) -> dict:
    """Upgrade a legacy commerce-order.json to Release B schema safely."""
    mode = source.stat().st_mode
    if not stat.S_ISREG(mode) or stat.S_IMODE(mode) & 0o077:
        raise ValueError('Legacy configuration file must be private (0600)')
    legacy = json.loads(source.read_text())
    upgraded = deepcopy(legacy)
    upgraded.setdefault('site_key', 'danks.store')
    upgraded.setdefault('mode', 'review')
    # Never implicitly enable external writers or capture during migration.
    if not preserve_enabled:
        upgraded['automation_enabled'] = False
        upgraded['automatic_capture'] = False
        upgraded['publication_enabled'] = False
    upgraded.setdefault('operator_admission_enabled', False)
    upgraded.setdefault('channel_tax_policy', dict(
        enabled=False, version=2, site_key=upgraded['site_key'],
        prepayment_required=True, item_classes={}, destinations={},
    ))
    upgraded.setdefault('routine_order_policy', dict(enabled=False, version=1))
    upgraded['release_b_schema_version'] = 1
    atomic_write_private(destination, json.dumps(upgraded, indent=2, sort_keys=True) + '\n', mode=0o600)
    return dict(
        migrated=True,
        site_key=upgraded['site_key'],
        mode=upgraded['mode'],
        automation_enabled=bool(upgraded.get('automation_enabled')),
        automatic_capture=bool(upgraded.get('automatic_capture')),
        publication_enabled=bool(upgraded.get('publication_enabled')),
        config_sha256=sha256_file(destination),
    )


def build_readiness_report(repo: Path, systemd_dir: Path, run_dir: Path,
                           config_path: Path = None, mp_repo: Path = None) -> dict:
    """Produce a redacted readiness report with zero secrets or customer data."""
    units = {}
    for name in SYSTEMD_UNITS:
        installed = systemd_dir / name
        repo_unit = repo / 'config' / 'systemd' / name
        units[name] = dict(
            installed=installed.is_file(),
            matches_repo=(installed.is_file() and repo_unit.is_file()
                          and sha256_file(installed) == sha256_file(repo_unit)),
        )
    all_markers = sorted({m for markers in COMPONENT_MARKERS.values() for m in markers})
    active_markers = [m for m in all_markers if (run_dir / m).exists()]
    config_summary = dict(present=False)
    if config_path and config_path.is_file():
        cfg_mode = stat.S_IMODE(config_path.stat().st_mode)
        cfg = json.loads(config_path.read_text())
        config_summary = dict(
            present=True,
            private_permissions=(cfg_mode & 0o077) == 0,
            config_sha256=sha256_file(config_path),
            site_key=cfg.get('site_key'),
            mode=cfg.get('mode'),
            automation_enabled=bool(cfg.get('automation_enabled')),
            automatic_capture=bool(cfg.get('automatic_capture')),
            publication_enabled=bool(cfg.get('publication_enabled')),
            channel_tax_enabled=bool(cfg.get('channel_tax_policy', {}).get('enabled')),
            routine_order_enabled=bool(cfg.get('routine_order_policy', {}).get('enabled')),
            gift_only=bool(cfg.get('routine_order_policy', {}).get('gift_only')),
        )
    erp_app = repo / 'frappe' / 'apps' / 'rootedops_commerce'
    report = dict(
        release='commerce-release-b',
        generated_at=datetime.now(timezone.utc).isoformat(),
        rootedops_revision=git_revision(repo),
        mushroomprocess_revision=git_revision(mp_repo) if mp_repo and mp_repo.exists() else None,
        erp_app_present=erp_app.is_dir(),
        units=units,
        all_units_match=all(u['matches_repo'] for u in units.values()),
        active_authorization_markers=active_markers,
        writers_fenced=(len(active_markers) == 0),
        config=config_summary,
    )
    return report


def activate_component(component: str, run_dir: Path, config_path: Path, confirm_sha256: str) -> dict:
    if component not in COMPONENT_MARKERS:
        raise ValueError(f'Unknown component: {component}')
    if not config_path.is_file():
        raise FileNotFoundError('Reviewed configuration file is required before activation')
    if stat.S_IMODE(config_path.stat().st_mode) & 0o077:
        raise ValueError('Reviewed configuration file must be private (0600)')
    actual = sha256_file(config_path)
    if actual != confirm_sha256:
        raise ValueError('Policy SHA-256 mismatch; review current configuration before activating')
    run_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for marker in COMPONENT_MARKERS[component]:
        target = run_dir / marker
        atomic_write_private(target, f'{component}:{actual}\n', mode=0o600)
        written.append(marker)
    return dict(
        activated=component,
        policy_sha256=actual,
        markers=written,
        systemd_start_commands=[f'sudo systemctl start {u}' for u in COMPONENT_UNITS[component]],
    )


def rollback_component(component: str, run_dir: Path) -> dict:
    if component == 'all':
        targets = sorted({m for markers in COMPONENT_MARKERS.values() for m in markers})
        units = []
        for comp in ('admission', 'catalog-tax', 'catalog-participants', 'checkout-tax', 'receiver', 'operator'):
            units.extend(COMPONENT_UNITS[comp])
    elif component in COMPONENT_MARKERS:
        targets = list(COMPONENT_MARKERS[component])
        units = list(COMPONENT_UNITS[component])
    else:
        raise ValueError(f'Unknown component: {component}')
    removed = []
    for marker in targets:
        path = run_dir / marker
        if path.exists():
            path.unlink()
            removed.append(marker)
    remaining = [m for m in targets if (run_dir / m).exists()]
    return dict(
        rolled_back=component,
        removed_markers=removed,
        remaining_markers=remaining,
        writers_fenced=(len(remaining) == 0),
        systemd_stop_commands=[f'sudo systemctl stop {u}' for u in units],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--systemd-dir', type=Path, default=Path('/etc/systemd/system'))
    parser.add_argument('--run-dir', type=Path, default=Path('/run/rootedops'))
    sub = parser.add_subparsers(dest='command', required=True)

    inst = sub.add_parser('install', help='Install units and project role .env files without activating writers')
    inst.add_argument('--dotenv', type=Path, help='Private RootedOps .env file')
    inst.add_argument('--roles', nargs='*', default=[], choices=sorted(ROLES))
    inst.add_argument('--dry-run', action='store_true')

    mig = sub.add_parser('migrate-config', help='Upgrade legacy commerce-order.json to Release B schema')
    mig.add_argument('source', type=Path)
    mig.add_argument('destination', type=Path)

    ver = sub.add_parser('verify', help='Verify installation and emit redacted readiness report')
    ver.add_argument('--config', type=Path)
    ver.add_argument('--mp-repo', type=Path)

    act = sub.add_parser('activate', help='Write volatile authorization marker for one reviewed component')
    act.add_argument('--component', required=True, choices=sorted(COMPONENT_MARKERS))
    act.add_argument('--config', type=Path, required=True)
    act.add_argument('--confirm-policy-sha256', required=True)

    rb = sub.add_parser('rollback', help='Remove volatile authorization markers to fence writers')
    rb.add_argument('--component', default='all', choices=['all'] + sorted(COMPONENT_MARKERS))

    args = parser.parse_args()
    if args.command == 'install':
        units = install_units(args.repo, args.systemd_dir, dry_run=args.dry_run)
        roles = project_roles(args.dotenv, args.run_dir, args.roles, dry_run=args.dry_run) if args.dotenv else []
        print(json.dumps(dict(installed_units=units, projected_roles=roles, writers_activated=False), indent=2, sort_keys=True))
    elif args.command == 'migrate-config':
        print(json.dumps(migrate_legacy_config(args.source, args.destination), indent=2, sort_keys=True))
    elif args.command == 'verify':
        print(json.dumps(build_readiness_report(args.repo, args.systemd_dir, args.run_dir,
                                                config_path=args.config, mp_repo=args.mp_repo), indent=2, sort_keys=True))
    elif args.command == 'activate':
        print(json.dumps(activate_component(args.component, args.run_dir, args.config,
                                            args.confirm_policy_sha256), indent=2, sort_keys=True))
    elif args.command == 'rollback':
        print(json.dumps(rollback_component(args.component, args.run_dir), indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
