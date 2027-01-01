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
- `rollback` removes the authorization so financial, catalog and external writers
  cannot run (including after restore or reboot).
- `enroll`, `hold`, `resume`, `fence` and `standing` manage what an ordinary reboot
  brings back (commerce_standing.py). `boot-resume`, `boot-observe` and
  `deployment-timers` belong to the boot services and deploy_commerce.sh.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_ROOT = Path('/home/dankmushrooms/RootedOps')
PRODUCTION_USER = 'dankmushrooms'
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
from commerce_order_worker_env import ROLES, project as project_env  # noqa: E402
import commerce_component_deploy as scoped  # noqa: E402
import commerce_projection_refresh as projections  # noqa: E402
import commerce_standing as standing  # noqa: E402

SYSTEMD_UNITS = (
    'rootedops-order-receiver.service',
    'rootedops-order-operator.service',
    'rootedops-order-admission.service',
    'rootedops-order-admission.timer',
    'rootedops-checkout-tax.service',
    'rootedops-catalog-tax.service',
    'rootedops-catalog-tax.timer',
    'rootedops-catalog-participant@.service',
    'rootedops-catalog-requests.socket',
    'rootedops-catalog-requests@.service',
    'rootedops-catalog-metadata.socket',
    'rootedops-catalog-metadata@.service',
    'rootedops-tax-metadata.socket',
    'rootedops-tax-metadata@.service',
    'rootedops-postage-reconciliation.service',
    'rootedops-postage-reconciliation.timer',
    'rootedops-commerce-notifications.service',
    'rootedops-commerce-notifications.timer',
    'rootedops-stock-publisher.service',
    'rootedops-stock-publisher.timer',
    'rootedops-woo-scheduler.service',
    'rootedops-woo-scheduler.timer',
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
    'catalog-requests': ('catalog-requests-authorized',),
    'catalog-metadata': ('catalog-metadata-authorized',),
    'tax-metadata': ('tax-metadata-authorized',),
    'admission': ('commerce-order-worker-authorized',),
    'gift-admission': ('commerce-order-worker-authorized',),
    'postage': ('commerce-postage-authorized',),
    'notifications': ('commerce-notifications-authorized',),
    'stock': ('commerce-stock-authorized',),
    'woo-scheduler': ('commerce-woo-scheduler-authorized',),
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
    'catalog-requests': ('rootedops-catalog-requests.socket',),
    'catalog-metadata': ('rootedops-catalog-metadata.socket',),
    'tax-metadata': ('rootedops-tax-metadata.socket',),
    'admission': ('rootedops-order-admission.timer', 'rootedops-order-admission.service'),
    'gift-admission': ('rootedops-order-admission.timer', 'rootedops-order-admission.service'),
    'postage': ('rootedops-postage-reconciliation.timer', 'rootedops-postage-reconciliation.service'),
    'notifications': ('rootedops-commerce-notifications.timer', 'rootedops-commerce-notifications.service'),
    'stock': ('rootedops-stock-publisher.timer', 'rootedops-stock-publisher.service'),
    'woo-scheduler': ('rootedops-woo-scheduler.timer', 'rootedops-woo-scheduler.service'),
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


def render_unit(path: Path, runtime_root: Path, runtime_user: str) -> str:
    # Reject systemd escapes, substitutions and whitespace in interpolated settings.
    if not runtime_root.is_absolute() or not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(runtime_root)):
        raise ValueError('Use an absolute Git checkout path safe for systemd')
    if not re.fullmatch(r'[a-z_][a-z0-9_-]*', runtime_user):
        raise ValueError('Use an existing dedicated systemd execution identity')
    return (path.read_text().replace(str(PRODUCTION_ROOT), str(runtime_root))
            .replace(f'User={PRODUCTION_USER}\n', f'User={runtime_user}\n')
            .replace(f'Group={PRODUCTION_USER}\n', f'Group={runtime_user}\n'))


def install_units(repo: Path, systemd_dir: Path, *, dry_run: bool = False,
                  preserve_operator: bool = False, runtime_root: Path = PRODUCTION_ROOT,
                  runtime_user: str = PRODUCTION_USER) -> list:
    installed = []
    source_dir = repo / 'config' / 'systemd'
    for name in SYSTEMD_UNITS + standing.BOOT_UNITS:
        if preserve_operator and name == 'rootedops-order-operator.service':
            installed.append(dict(unit=name, preserved=True))
            continue
        src = source_dir / name
        if not src.is_file():
            raise FileNotFoundError(f'Missing systemd unit in repository: {name}')
        text = render_unit(src, runtime_root, runtime_user)
        if 'WantedBy=' in text and name not in standing.BOOT_UNITS:  # only enroll enables those two
            raise ValueError(f'Unit {name} must not define WantedBy= (writers must remain inactive on install)')
        dst = systemd_dir / name
        if not dry_run and (not dst.is_file() or dst.is_symlink() or dst.read_text() != text):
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
        'catalog-requests': 'commerce-catalog-requests.env',
        'catalog-metadata': 'commerce-catalog-metadata.env',
        'tax-metadata': 'commerce-tax-metadata.env',
        'postage': 'commerce-postage.env',
        'notifications': 'commerce-notifications.env',
        'stock': 'commerce-stock.env',
        'woo-scheduler': 'commerce-woo-scheduler.env',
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
        upgraded['shipment_delivery_enabled'] = False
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


def check_venv_psycopg(venv_dir: Path) -> dict:
    """Verify that the target virtual environment exists and can import psycopg."""
    python_bin = venv_dir / 'bin' / 'python'
    if not python_bin.is_file():
        return dict(ok=False, detail='missing_venv_python', version=None)
    res = subprocess.run(
        [str(python_bin), '-c', 'import psycopg; print(psycopg.__version__)'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    if res.returncode != 0:
        return dict(ok=False, detail='missing_psycopg', version=None)
    return dict(ok=True, detail='ok', version=res.stdout.strip())


def _safe_stat_file(path: Path):
    try:
        st = path.lstat()
        return stat.S_ISREG(st.st_mode), (stat.S_IMODE(st.st_mode) & 0o077) == 0
    except OSError:
        return False, False


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def detect_standalone_operator(systemd_dir: Path, etc_dir: Path,
                               standalone_root: Path = None) -> dict:
    """Detect an existing standalone Release A operator installation without reading secrets."""
    dropin_dir = systemd_dir / 'rootedops-order-operator.service.d'
    try:
        dropins = sorted(p.name for p in dropin_dir.glob('*.conf')) if dropin_dir.is_dir() else []
    except OSError:
        dropins = []
    op_cfg = etc_dir / 'commerce-order-operator.json'
    op_env = etc_dir / 'commerce-order-operator.env'
    cfg_present, cfg_private = _safe_stat_file(op_cfg)
    env_present, env_private = _safe_stat_file(op_env)
    venv_exists = bool(standalone_root and (standalone_root / '.venv/bin/python').is_file())
    runtime_exists = bool(standalone_root and _safe_is_dir(standalone_root))
    present = any((runtime_exists, cfg_present, env_present, bool(dropins)))
    return dict(
        present=present,
        runtime_dir_exists=runtime_exists,
        venv_exists=venv_exists,
        config_present=cfg_present,
        config_private=cfg_private,
        env_present=env_present,
        env_private=env_private,
        dropins=dropins,
    )


def validate_dotenv_for_roles(dotenv: Path, roles: list) -> dict:
    """Validate a private .env against requested roles in a temp dir without printing secrets."""
    if not dotenv.is_file() or (stat.S_IMODE(dotenv.stat().st_mode) & 0o077) != 0:
        return dict(ok=False, failed_roles=list(roles), error='dotenv_missing_or_not_private')
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for role in roles:
            try:
                project_env(dotenv, tmp_dir / f'{role}.env', role)
            except Exception:
                failed.append(role)
    return dict(ok=not failed, failed_roles=failed)


def detect_interrupted_activation(run_dir: Path) -> dict:
    """Detect partial marker sets (e.g. only 2 of 4 catalog participants) or missing env files."""
    partial_components = []
    for comp, markers in COMPONENT_MARKERS.items():
        present = [m for m in markers if (run_dir / m).exists()]
        if present and len(present) < len(markers):
            partial_components.append(comp)
    marker_env_map = {
        'commerce-order-operator-authorized': 'commerce-order-operator.env',
        'commerce-order-receiver-authorized': 'commerce-order-receiver.env',
        'commerce-order-worker-authorized': 'commerce-order-worker.env',
        'commerce-checkout-tax-authorized': 'commerce-checkout-tax.env',
        'commerce-postage-authorized': 'commerce-postage.env',
        'commerce-notifications-authorized': 'commerce-notifications.env',
        'commerce-stock-authorized': 'commerce-stock.env',
        'commerce-woo-scheduler-authorized': 'commerce-woo-scheduler.env',
        'catalog-requests-authorized': 'commerce-catalog-requests.env',
        'catalog-metadata-authorized': 'commerce-catalog-metadata.env',
    }
    missing_env_for_active = [
        env_name for marker, env_name in marker_env_map.items()
        if (run_dir / marker).exists() and _safe_stat_file(run_dir / env_name) != (True, True)
    ]
    return dict(
        interrupted=bool(partial_components or missing_env_for_active),
        partial_components=sorted(partial_components),
        missing_env_for_active=sorted(missing_env_for_active),
    )


def build_readiness_report(repo: Path, systemd_dir: Path, run_dir: Path,
                           config_path: Path = None, mp_repo: Path = None,
                           etc_dir: Path = Path('/etc/rootedops'),
                           standalone_root: Path = None, runtime_root: Path = PRODUCTION_ROOT,
                           runtime_user: str = PRODUCTION_USER) -> dict:
    """Produce a redacted readiness report with zero secrets or customer data."""
    units = {}
    for name in SYSTEMD_UNITS:
        installed = systemd_dir / name
        repo_unit = repo / 'config' / 'systemd' / name
        units[name] = dict(
            installed=installed.is_file(),
            matches_repo=(installed.is_file() and repo_unit.is_file()
                          and installed.read_text() == render_unit(repo_unit, runtime_root, runtime_user)),
        )
    all_markers = sorted({m for markers in COMPONENT_MARKERS.values() for m in markers})
    active_markers = [m for m in all_markers if (run_dir / m).exists()]
    interruption = detect_interrupted_activation(run_dir)
    standalone = detect_standalone_operator(systemd_dir, etc_dir, standalone_root)
    # A standalone drop-in may override a historical base unit. Require the
    # reviewed checkout command and credential binding, never a blanket exemption.
    op = 'rootedops-order-operator.service'
    if ('standalone.conf' in standalone['dropins'] and standalone['config_private']
            and units[op]['installed'] and not units[op]['matches_repo']):
        override = (systemd_dir / (op + '.d') / 'standalone.conf').read_text().splitlines()
        expected = render_unit(repo / 'config/systemd' / op, runtime_root, runtime_user)
        units[op]['supported_standalone'] = all(
            [line for line in override if line.startswith(key) and line != key] ==
            [line for line in expected.splitlines() if line.startswith(key)]
            for key in ('WorkingDirectory=', 'ExecStart=', 'LoadCredential='))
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
    erp_app = repo / 'erpnext' / 'apps' / 'rootedops_commerce'
    report = dict(
        release='commerce-release-b',
        generated_at=datetime.now(timezone.utc).isoformat(),
        rootedops_revision=git_revision(repo),
        mushroomprocess_revision=git_revision(mp_repo) if mp_repo and mp_repo.exists() else None,
        erp_app_present=erp_app.is_dir(),
        units=units,
        all_units_match=all(u['matches_repo'] or u.get('supported_standalone', False) for u in units.values()),
        active_authorization_markers=active_markers,
        writers_fenced=(len(active_markers) == 0),
        interrupted_activation=interruption['interrupted'],
        interruption_detail=interruption,
        standalone_operator=standalone,
        config=config_summary,
    )
    return report


def authorize_stock(config_path, projection, runtime_root, *, run=subprocess.run):
    """Marker text for the stock publisher, computed by the installed runtime that will check it."""
    result = run([str(runtime_root / '.commerce-venv/bin/python'), '-B',
                  str(runtime_root / 'scripts/commerce_stock_publish_local.py'),
                  '--authorize', str(projection), '--config', str(config_path)], text=True, capture_output=True)
    if result.returncode:
        # The last line names the failed check. A connection error may quote its DSN, so only pass on known refusals.
        last = (result.stderr.strip().splitlines() or [''])[-1]
        known = last.startswith(('Stock publication refused: ', 'ValueError: ', 'isolated_target.IsolatedTargetError: '))
        raise ValueError(last if known else 'The stock publication target could not be verified')
    return json.loads(result.stdout)


def projected_names(path: Path) -> set:
    """Setting names in a staged role projection. Values are never returned."""
    if _safe_stat_file(path) != (True, True):
        return set()
    return {line.partition('=')[0] for line in path.read_text().splitlines() if line.partition('=')[2]}


def check_operating_requirements(component: str, cfg: dict, run_dir: Path) -> None:
    """Refuse an activation whose enabled functions could only fail later in the unattended worker."""
    if component in ('admission', 'gift-admission') and cfg.get('shipment_delivery_enabled') is True:
        if not cfg.get('woo_origin'):
            raise ValueError('shipment_delivery_enabled requires the reviewed woo_origin')
        missing = {'COMMERCE_SHIPMENT_EVIDENCE_KEY', 'WOO_MP_AUTHORIZATION'} - projected_names(run_dir / 'commerce-order-worker.env')
        if missing:
            raise ValueError('shipment_delivery_enabled requires these staged settings: ' + ', '.join(sorted(missing)))
    if component == 'admission':
        from cash_orders import load_policy
        cash = (cfg.get('routine_order_policy') or {}).get('cash') or {}
        if cash.get('enabled') is True and cfg.get('cash_orders_enabled') is not True:
            raise ValueError('routine_order_policy.cash requires cash_orders_enabled')
        if load_policy(cfg):
            missing = {'COMMERCE_CASH_EVIDENCE_KEY', 'COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY',
                       'WOO_MP_AUTHORIZATION'} - projected_names(run_dir / 'commerce-order-worker.env')
            if missing:
                raise ValueError('routine_order_policy.cash requires these staged settings: ' + ', '.join(sorted(missing)))
    if component == 'notifications':
        from completion_policy import load, load_cash, load_paid, require_current
        policy = load(cfg)
        if policy:
            require_current(policy)
            if 'ROOTEDOPS_ZERO_BALANCE_KEY' not in projected_names(run_dir / 'commerce-notifications.env'):
                raise ValueError('zero_balance_completion requires DANK_MP_ZERO_BALANCE_KEY in the staged notifications settings')
        paid = load_paid(cfg)
        if paid:
            require_current(paid)
            if cfg.get('complete_orders') is not True:
                raise ValueError('paid_completion requires complete_orders and completion_start_iso')
            if 'ROOTEDOPS_PAID_COMPLETION_KEY' not in projected_names(run_dir / 'commerce-notifications.env'):
                raise ValueError('paid_completion requires DANK_MP_PAID_COMPLETION_KEY in the staged notifications settings')
        cash = load_cash(cfg)
        if cash:
            require_current(cash)
            if 'ROOTEDOPS_CASH_COMPLETION_KEY' not in projected_names(run_dir / 'commerce-notifications.env'):
                raise ValueError('cash_completion requires DANK_MP_CASH_COMPLETION_KEY in the staged notifications settings')
    if component == 'woo-scheduler':
        from commerce_woo_scheduler import validate
        validate(cfg)


def activate_component(component: str, run_dir: Path, config_path: Path, confirm_sha256: str, *,
                       etc_dir: Path = Path('/etc/rootedops'), runtime_root: Path = PRODUCTION_ROOT,
                       run=subprocess.run) -> dict:
    if component not in COMPONENT_MARKERS:
        raise ValueError(f'Unknown component: {component}')
    if not config_path.is_file():
        raise FileNotFoundError('Reviewed configuration file is required before activation')
    if stat.S_IMODE(config_path.stat().st_mode) & 0o077:
        raise ValueError('Reviewed configuration file must be private (0600)')
    actual = sha256_file(config_path)
    if actual != confirm_sha256:
        raise ValueError('Policy SHA-256 mismatch; review current configuration before activating')
    if component in CATALOG_ENDPOINTS:
        staged = run_dir / CATALOG_ENDPOINTS[component]
        if config_path.is_symlink() or staged.is_symlink() or config_path.resolve() != staged.resolve():
            raise ValueError('Review the exact projected catalog endpoint environment before activation')
    staged_configs = {
        'admission': 'commerce-order.json',
        'gift-admission': 'commerce-order.json',
        'checkout-tax': 'commerce-checkout-tax.json',
    }
    if component in staged_configs:
        staged = run_dir / staged_configs[component]
        if config_path.is_symlink() or staged.is_symlink() or config_path.resolve() != staged.resolve():
            raise ValueError('Review the exact staged service credential before activation')
        cfg = json.loads(config_path.read_text())
        tax = cfg.get('channel_tax_policy', {})
        if tax.get('enabled') is not True or not tax.get('policy_id'):
            raise ValueError('An enabled reviewed channel tax policy is required')
        if component == 'checkout-tax':
            if tax.get('prepayment_required') is not True or not cfg.get('mappings'):
                raise ValueError('Checkout requires prepayment verification and reviewed product mappings')
        else:
            routine = cfg.get('routine_order_policy', {})
            gift = component == 'gift-admission'
            if (routine.get('enabled') is not True or not routine.get('policy_id')
                    or routine.get('tax_policy_id') != tax['policy_id']
                    or (routine.get('gift_only') is True) != gift
                    or (tax.get('gift_only') is True) != gift
                    or (cfg.get('automatic_capture') is True) == gift
                    or cfg.get('automation_enabled') is not True
                    or (not gift and tax.get('prepayment_required') is not True)):
                raise ValueError('Worker requires a matching enabled ordinary or gift policy')
            if cfg.get('publication_enabled') is True and (run_dir / 'commerce-stock-authorized').exists():
                raise ValueError('publication_enabled also publishes stock, and the stock component is authorized. '
                                 'Use shipment_delivery_enabled instead')
    if component in ('admission', 'gift-admission', 'notifications', 'woo-scheduler'):
        check_operating_requirements(component, json.loads(config_path.read_text()), run_dir)
    text, target_identity = f'{component}:{actual}\n', None
    if component == 'stock':
        installed, projection = etc_dir / 'commerce-stock.json', run_dir / 'commerce-stock.env'
        if config_path.is_symlink() or installed.is_symlink() or config_path.resolve() != installed.resolve():
            raise ValueError(f'Review the exact installed stock policy before activation: {installed}')
        if _safe_stat_file(projection) != (True, True):
            raise ValueError('The private stock projection is not staged; run install --components stock first')
        order = run_dir / 'commerce-order.json'
        if ((run_dir / 'commerce-order-worker-authorized').exists() and order.is_file()
                and json.loads(order.read_text()).get('publication_enabled') is True):
            raise ValueError('The authorized order worker already publishes stock (publication_enabled). '
                             'Activate it with shipment_delivery_enabled first')
        approved = authorize_stock(installed, projection, runtime_root, run=run)
        text, target_identity = approved['authorization'], approved['target']
        if not text.startswith(f'stock:{actual}\n'):
            raise ValueError('The stock policy changed during activation; review it again')
    run_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for marker in COMPONENT_MARKERS[component]:
        target = run_dir / marker
        atomic_write_private(target, text, mode=0o600)
        written.append(marker)
    return dict(
        activated=component,
        policy_sha256=actual,
        markers=written,
        systemd_start_commands=[f'sudo systemctl start {u}' for u in COMPONENT_UNITS[component]],
        **({'target': target_identity} if target_identity else {}),
    )


CATALOG_ENDPOINTS = {
    'catalog-requests': 'commerce-catalog-requests.env',
    'catalog-metadata': 'commerce-catalog-metadata.env',
    'tax-metadata': 'commerce-tax-metadata.env',
}
CATALOG_PORTS = {'catalog-requests': 8104, 'catalog-metadata': 8105, 'tax-metadata': 8106}


def install_catalog_bind(systemd_dir: Path, bind_address: str, *, dry_run: bool = False) -> list:
    """Bind both catalog endpoint sockets to the reviewed private bridge address (drop-ins)."""
    if not validate_private_bind(bind_address):
        raise ValueError('Catalog endpoints bind only to a loopback or private bridge address')
    written = []
    for component, port in CATALOG_PORTS.items():
        unit = f'rootedops-{component}.socket'
        text = f'[Socket]\nListenStream=\nListenStream={bind_address}:{port}\n'
        target = systemd_dir / (unit + '.d') / 'bind.conf'
        if not dry_run and (not target.is_file() or target.read_text() != text):
            atomic_write_private(target, text, mode=0o644)
        written.append(dict(unit=unit, listen=f'{bind_address}:{port}'))
    return written


def rollback_component(component: str, run_dir: Path) -> dict:
    if component == 'all':
        targets = sorted({m for markers in COMPONENT_MARKERS.values() for m in markers})
        units = []
        for comp in ('stock', 'woo-scheduler', 'notifications', 'postage', 'admission', 'catalog-requests', 'catalog-metadata',
                     'tax-metadata', 'catalog-tax', 'catalog-participants', 'checkout-tax', 'receiver', 'operator'):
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


def validate_private_bind(bind_address: str) -> bool:
    """Allow only loopback or RFC1918 private bridge addresses (never 0.0.0.0 or public IPs)."""
    try:
        ip = ipaddress.ip_address(bind_address)
    except ValueError:
        return False
    return (ip.is_loopback or ip.is_private) and not ip.is_unspecified


def preflight_checks(repo: Path, systemd_dir: Path, run_dir: Path, *,
                     dotenv: Path = None, config_path: Path = None,
                     mp_repo: Path = None, operator_bind: str = '127.0.0.1',
                     appsmith_manifest: Path = None, venv_dir: Path = None,
                     roles: list = None, etc_dir: Path = Path('/etc/rootedops'),
                     standalone_root: Path = None) -> dict:
    """Run automated read-only preflight checks against installed runtime and source revisions."""
    checks = []
    checks.append(dict(name='python_version', ok=sys.version_info >= (3, 10),
                       detail=f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}'))
    ro_rev = git_revision(repo)
    checks.append(dict(name='rootedops_revision', ok=ro_rev != 'unknown', detail=ro_rev))
    if mp_repo is not None:
        mp_rev = git_revision(mp_repo)
        checks.append(dict(name='mushroomprocess_revision', ok=mp_rev != 'unknown', detail=mp_rev))
    if venv_dir is not None:
        venv_check = check_venv_psycopg(venv_dir)
        checks.append(dict(name='runtime_venv_psycopg', ok=venv_check['ok'], detail=venv_check))
    checks.append(dict(name='private_operator_bind', ok=validate_private_bind(operator_bind),
                       detail=operator_bind))
    fence_script = repo / 'backup' / 'commerce-timer-fence.sh'
    fence_ok = fence_script.is_file()
    if fence_ok:
        res = subprocess.run(['bash', '-n', str(fence_script)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        fence_ok = res.returncode == 0
    checks.append(dict(name='backup_timer_fence', ok=fence_ok, detail='backup/commerce-timer-fence.sh'))
    if dotenv is not None:
        dotenv_ok = dotenv.is_file() and (stat.S_IMODE(dotenv.stat().st_mode) & 0o077) == 0
        checks.append(dict(name='private_dotenv', ok=dotenv_ok, detail=dotenv.name))
        if roles:
            role_check = validate_dotenv_for_roles(dotenv, roles)
            checks.append(dict(name='dotenv_role_requirements', ok=role_check['ok'], detail=role_check))
    if config_path is not None:
        cfg_ok = config_path.is_file() and (stat.S_IMODE(config_path.stat().st_mode) & 0o077) == 0
        checks.append(dict(name='private_config', ok=cfg_ok, detail=config_path.name))
    standalone = detect_standalone_operator(systemd_dir, etc_dir, standalone_root)
    standalone_ok = True
    if standalone['present']:
        if standalone['config_present'] and not standalone['config_private']:
            standalone_ok = False
        if standalone['env_present'] and not standalone['env_private']:
            standalone_ok = False
    checks.append(dict(name='standalone_operator_preserved', ok=standalone_ok, detail=standalone))
    if appsmith_manifest is not None:
        manifest_ok = False
        ds_names = []
        if appsmith_manifest.is_file():
            manifest = json.loads(appsmith_manifest.read_text())
            ds_obj = manifest.get('datasources', {})
            ds_names = sorted(ds_obj.keys()) if isinstance(ds_obj, dict) else sorted(
                d.get('name', '') for d in ds_obj)
            manifest_ok = 'mushroomprocess-commerce-admission' in ds_names
        checks.append(dict(name='appsmith_datasource_manifest', ok=manifest_ok, detail=ds_names))
    return dict(
        phase='preflight',
        ok=all(c['ok'] for c in checks),
        checks=checks,
    )


def operational_acceptance(repo: Path, systemd_dir: Path, run_dir: Path, *,
                           config_path: Path = None, mp_repo: Path = None,
                           etc_dir: Path = Path('/etc/rootedops'),
                           standalone_root: Path = None, runtime_root: Path = PRODUCTION_ROOT,
                           runtime_user: str = PRODUCTION_USER) -> dict:
    """Run non-destructive post-install/activation acceptance checks and emit redacted summary."""
    report = build_readiness_report(repo, systemd_dir, run_dir, config_path=config_path,
                                    mp_repo=mp_repo, etc_dir=etc_dir, standalone_root=standalone_root,
                                    runtime_root=runtime_root, runtime_user=runtime_user)
    fence_script = repo / 'backup' / 'commerce-timer-fence.sh'
    fence_syntax = subprocess.run(['bash', '-n', str(fence_script)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    cfg_ok = config_path is None or report['config'].get('private_permissions', False)
    return dict(
        phase='accept',
        ok=bool(report['all_units_match'] and report['erp_app_present']
                and fence_syntax and cfg_ok and not report['interrupted_activation']),
        backup_timer_fence_valid=fence_syntax,
        readiness=report,
    )


# An authorization is never permission to start an inactive unit.
SCHEDULED = {
    'rootedops-order-admission': 'commerce-order-worker-authorized',
    'rootedops-stock-publisher': 'commerce-stock-authorized',
    'rootedops-commerce-notifications': 'commerce-notifications-authorized',
    'rootedops-woo-scheduler': 'commerce-woo-scheduler-authorized',
    'dank-usps-label@production': 'usps-production-authorized',
    'dank-usps-tracking@production': 'usps-tracking-production-authorized',
}
DAEMONS = {
    'rootedops-order-operator.service': 'commerce-order-operator-authorized',
    'rootedops-order-receiver.service': 'commerce-order-receiver-authorized',
    'rootedops-checkout-tax.service': 'commerce-checkout-tax-authorized',
    # Listening sockets; each connection starts one short-lived run.
    'rootedops-catalog-requests.socket': 'catalog-requests-authorized',
    'rootedops-catalog-metadata.socket': 'catalog-metadata-authorized',
    'rootedops-tax-metadata.socket': 'tax-metadata-authorized',
}


def upgrade_authorizations(run_dir, etc_dir, markers, blockers, finishing=()):
    """finishing: components whose recorded renewal was interrupted. This upgrade completes them."""
    policies = {
        'commerce-order-worker-authorized': ('admission', run_dir / 'commerce-order.json', 'worker'),
        'commerce-checkout-tax-authorized': ('checkout-tax', run_dir / 'commerce-checkout-tax.json', 'checkout-tax'),
        'commerce-notifications-authorized': ('notifications', etc_dir / 'commerce-notifications.json', 'notifications'),
        'commerce-woo-scheduler-authorized': ('woo-scheduler', etc_dir / 'commerce-woo-scheduler.json', 'woo-scheduler'),
        'catalog-requests-authorized': ('catalog-requests', run_dir / CATALOG_ENDPOINTS['catalog-requests'],
                                        'catalog-requests'),
        'catalog-metadata-authorized': ('catalog-metadata', run_dir / CATALOG_ENDPOINTS['catalog-metadata'],
                                        'catalog-metadata'),
        'tax-metadata-authorized': ('tax-metadata', run_dir / CATALOG_ENDPOINTS['tax-metadata'],
                                    'tax-metadata'),
    }
    roles = set()
    for marker in markers:
        path = run_dir / marker
        if _safe_stat_file(path) != (True, True):
            blockers.append('unsafe_authorization:' + marker)
            continue
        if marker in policies:
            component, policy, role = policies[marker]
            if component == 'admission' and path.read_bytes().startswith(b'gift-admission:'):
                component, role = 'gift-admission', 'gift-worker'
            if component not in finishing and (_safe_stat_file(policy) != (True, True)
                    or path.read_bytes().strip() != f'{component}:{sha256_file(policy)}'.encode()):
                blockers.append('active_authorization_markers')
            roles.add(role)
        elif marker == 'commerce-stock-authorized':
            # Three digests; the third needs the database and is checked again by every run.
            files = (('stock', etc_dir / 'commerce-stock.json'), ('projection', run_dir / 'commerce-stock.env'))
            approved = path.read_text().splitlines()
            if 'stock' in finishing:
                files = files[:1]
            if any(_safe_stat_file(f) != (True, True) or f'{name}:{sha256_file(f)}' not in approved for name, f in files):
                blockers.append('active_authorization_markers')
            roles.add('stock')
        elif marker == DAEMONS['rootedops-order-operator.service']:
            roles.add('operator')
        elif marker == DAEMONS['rootedops-order-receiver.service']:
            roles.add('receiver')
        elif marker in SCHEDULED.values():
            if _safe_stat_file(run_dir / 'mp-shipping.env') != (True, True):
                blockers.append('missing_private_shipping_projection')
        else:
            blockers.append('active_authorization_markers')
    if detect_interrupted_activation(run_dir)['interrupted']:
        blockers.append('interrupted_activation')
    return roles


def service_inventory(blockers):
    names = {n for n in SYSTEMD_UNITS if '@.' not in n} | set(COMPONENT_UNITS['catalog-participants'])
    names.update(base + suffix for base in SCHEDULED for suffix in ('.timer', '.service'))
    active = []
    for name in sorted(names):
        result = subprocess.run(['systemctl', 'show', '-p', 'LoadState', '-p', 'ActiveState',
                                 '-p', 'Result', name], capture_output=True, text=True)
        props = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        load, state = props.get('LoadState'), props.get('ActiveState')
        if (result.returncode or load not in ('loaded', 'not-found') or
                state not in ('inactive', 'active', 'activating', 'deactivating')):
            blockers.append('service_inventory_failed:' + name)
        elif state != 'inactive':
            if load != 'loaded' or (state != 'active' and name.removesuffix('.service') not in SCHEDULED):
                blockers.append('unstable_service:' + name)
            active.append(name)
        elif load == 'loaded' and props.get('Result') != 'success':
            blockers.append('unsuccessful_unit:' + name)
    return active


def host_install_plan(repo: Path, systemd_dir: Path, run_dir: Path, etc_dir: Path,
                      standalone_root: Path, dotenv: Path, roles: list,
                      runtime_root: Path = PRODUCTION_ROOT,
                      in_place_upgrade: bool = False, drift: dict = None) -> dict:
    """Read-only host inventory; never stop a service or print configuration values."""
    standalone = detect_standalone_operator(systemd_dir, etc_dir, standalone_root)
    preserve = standalone['present']
    blockers = []
    if preserve and (not standalone['config_private']
                     or standalone['env_present'] and not standalone['env_private']
                     or standalone_root is not None and not all(standalone[k] for k in (
                         'runtime_dir_exists', 'venv_exists', 'env_present'))):
        blockers.append('standalone_operator_incomplete')
    if preserve and not (systemd_dir / 'rootedops-order-operator.service').is_file():
        blockers.append('standalone_operator_unit_missing')
    markers = sorted(p.name for p in run_dir.glob('*authorized'))
    required = set(roles)
    if in_place_upgrade:
        if 'commerce-order-operator-authorized' in markers and not preserve:
            blockers.append('missing_operator_configuration')
        required.update(upgrade_authorizations(run_dir, etc_dir, markers, blockers, (drift or {}).get('finishing', ())))
        blockers += projections.blockers(drift) if drift else []
        if 'gift-worker' in required and 'worker' in required:
            blockers.append('conflicting_worker_projection')
    elif set(markers) - ({'commerce-order-operator-authorized'} if preserve else set()):
        blockers.append('active_authorization_markers')
    role_check = validate_dotenv_for_roles(dotenv, sorted(required)) if dotenv else dict(ok=False, failed_roles=roles)
    if not role_check['ok']:
        blockers.append('role_environment_requirements')
    runtime = check_venv_psycopg(runtime_root / '.commerce-venv')
    if not runtime['ok']:
        blockers.append('runtime_venv_not_ready')
    for name in ('integrations/commerce/production_order.py', 'scripts/commerce_catalog_participant.py',
                 'scripts/commerce_catalog_endpoint.py', 'integrations/commerce/catalog_automation.py',
                 'scripts/commerce_tax_metadata_endpoint.py', 'integrations/commerce/co_admin_metadata.py'):
        if not (runtime_root / name).is_file():
            blockers.append('runtime_source_missing:' + name)
    active = []
    if systemd_dir == Path('/etc/systemd/system'):
        active = service_inventory(blockers)
        allowed = dict(DAEMONS) if in_place_upgrade else {}
        if preserve:
            allowed['rootedops-order-operator.service'] = 'commerce-order-operator-authorized'
        if in_place_upgrade:
            for base, marker in SCHEDULED.items():
                allowed[base + '.timer'] = allowed[base + '.service'] = marker
        for name in active:
            if allowed.get(name) not in markers:
                blockers.append('unapproved_active_service:' + name)
        if not in_place_upgrade:
            sockets = subprocess.run(['ss', '-H', '-ltn', 'sport = :8102'],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            if sockets.returncode != 0:
                blockers.append('receiver_socket_probe_failed')
            elif sockets.stdout.strip():
                blockers.append('legacy_receiver_listener_requires_cutover')
    return dict(ok=not blockers, blockers=blockers, preserve_operator=preserve,
                standalone_operator=standalone, runtime_venv=runtime,
                role_requirements=role_check, authorization_markers=markers,
                active_services=active, runtime_settings=drift,
                planned_units=[n for n in SYSTEMD_UNITS if not
                               (preserve and n == 'rootedops-order-operator.service')])


STANDING_COMMANDS = {
    'enroll': lambda keeper, args: keeper.enroll(args.confirm_enrollment_sha256, args.drop),
    'projections': lambda keeper, args: projections.review(keeper),
    'hold': lambda keeper, args: keeper.change(args.component, 'held'),
    'resume': lambda keeper, args: keeper.change(args.component, 'running'),
    'fence': lambda keeper, args: keeper.fence(args.reason),
    'standing': lambda keeper, args: keeper.status(),
    'boot-resume': lambda keeper, args: keeper.resume(),
    'boot-observe': lambda keeper, args: keeper.observe(),
    'deployment-timers': lambda keeper, args: dict(timers=keeper.deployment(args.set)),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--systemd-dir', type=Path, default=Path('/etc/systemd/system'))
    parser.add_argument('--run-dir', type=Path, default=Path('/run/rootedops'))
    parser.add_argument('--etc-dir', type=Path, default=Path('/etc/rootedops'))
    parser.add_argument('--runtime-root', type=Path, default=PRODUCTION_ROOT, help='Installed Git checkout')
    parser.add_argument('--runtime-user', default=PRODUCTION_USER, help='Installed execution user and group')
    parser.add_argument('--state-dir', type=Path, default=standing.STATE_DIR, help='Private record of the standing authorizations')
    parser.add_argument('--standalone-root', type=Path, help='Optional existing historical operator runtime to preserve')
    sub = parser.add_subparsers(dest='command', required=True)

    pre = sub.add_parser('preflight', help='Run read-only preflight checks against installed runtime and revisions')
    pre.add_argument('--dotenv', type=Path)
    pre.add_argument('--config', type=Path)
    pre.add_argument('--mp-repo', type=Path)
    pre.add_argument('--venv', type=Path)
    pre.add_argument('--roles', nargs='*', default=[], choices=sorted(ROLES))
    pre.add_argument('--operator-bind', default='127.0.0.1')
    pre.add_argument('--appsmith-manifest', type=Path)

    plan = sub.add_parser('plan', help='Inspect host installation prerequisites without changes')
    plan.add_argument('--in-place-upgrade', action='store_true')
    plan.add_argument('--dotenv', type=Path, required=True)
    plan.add_argument('--roles', nargs='*', default=[], choices=sorted(ROLES))
    plan.add_argument('--components', nargs='+', choices=sorted(scoped.COMPONENT_UNIT_FILES),
                      help='Additive, component-scoped plan: only these units, projections and binds')
    plan.add_argument('--catalog-bind', help='Private address for the selected catalog endpoint sockets')
    plan.add_argument('--n8n-source', help='n8n container network (CIDR) that must reach the catalog endpoints')

    plan.add_argument('--stock-policy', type=Path, help='Proposed stock policy to compare with WordPress '
                      '(default: commerce-stock.json in --etc-dir)')

    inst = sub.add_parser('install', help='Install units and project role .env files without activating writers')
    inst.add_argument('--dotenv', type=Path, help='Private RootedOps .env file')
    inst.add_argument('--roles', nargs='*', default=[], choices=sorted(ROLES))
    inst.add_argument('--venv', type=Path, help='Verify runtime venv and psycopg before installing')
    inst.add_argument('--dry-run', action='store_true')
    inst.add_argument('--in-place-upgrade', action='store_true',
                      help='Allow existing authorized USPS label worker, operator API, and legacy :8102 receiver during in-place upgrade')
    inst.add_argument('--inbox-config', type=Path, help='Reviewed receiver configuration for inbox schema preparation')
    inst.add_argument('--inbox-operator-env', type=Path, help='Existing separate read-only operator projection')
    inst.add_argument('--catalog-bind', help='Private bridge address n8n uses to reach the catalog endpoints')
    inst.add_argument('--components', nargs='+', choices=sorted(scoped.COMPONENT_UNIT_FILES),
                      help='Additive, component-scoped install: writes only these units, projections and binds; '
                           'other services keep running')
    inst.add_argument('--n8n-source', help='n8n container network (CIDR) that must reach the catalog endpoints')

    inst.add_argument('--stock-policy', type=Path, help='As for plan')
    inst.add_argument('--caller-drains-workers', action='store_true',
                      help='Only with --dry-run: deploy_commerce.sh stops and drains the running timers before it installs')

    en = sub.add_parser('enable-catalog', help='Verify, authorize, start and health-check one catalog endpoint')
    en.add_argument('--component', required=True, choices=sorted(scoped.CATALOG_PORTS))
    en.add_argument('--confirm-projection-sha256', required=True)
    en.add_argument('--dotenv', type=Path, help='Private .env the staged projection must match (default: <repo>/.env)')

    dis = sub.add_parser('disable-catalog', help='Stop one catalog endpoint, drain running calls, remove its authorization')
    dis.add_argument('--component', required=True, choices=sorted(scoped.CATALOG_PORTS))

    cst = sub.add_parser('catalog-status', help='Read-only state of the catalog endpoints')
    cst.add_argument('--component', choices=sorted(scoped.CATALOG_PORTS))

    mig = sub.add_parser('migrate-config', help='Upgrade legacy commerce-order.json to Release B schema')
    mig.add_argument('source', type=Path)
    mig.add_argument('destination', type=Path)

    ver = sub.add_parser('verify', help='Verify installation and emit redacted readiness report')
    ver.add_argument('--config', type=Path)
    ver.add_argument('--mp-repo', type=Path)

    enr = sub.add_parser('enroll', help='Once per installation: review, then record, what a reboot brings back')
    enr.add_argument('--confirm-enrollment-sha256', help='Record exactly the enrollment that was reviewed; without it nothing changes')
    enr.add_argument('--drop', nargs='+', default=[], metavar='COMPONENT', choices=sorted(standing.UNITS),
                     help='Leave these out on purpose although they are authorized or were approved earlier')
    prj = sub.add_parser('projections', help='Read-only: runtime settings that differ from .env, and what an upgrade would renew')
    prj.add_argument('--dotenv', type=Path)
    for name, text in (('hold', 'Stop one component and keep it off across reboots; its authorization stays'),
                       ('resume', 'Start one held component')):
        sub.add_parser(name, help=text).add_argument('--component', required=True, choices=sorted(standing.UNITS))
    fen = sub.add_parser('fence', help='Before data is restored: stop all commerce units until enroll releases them')
    fen.add_argument('--reason', required=True)
    sub.add_parser('standing', help='Read-only: what the next reboot would do and what needs attention')
    sub.add_parser('boot-resume', help='Used by rootedops-commerce-resume.service')
    sub.add_parser('boot-observe', help='Used by rootedops-commerce-observe.service')
    dep = sub.add_parser('deployment-timers', help='Used by deploy_commerce.sh')
    dep.add_argument('--set', nargs='*', metavar='TIMER')

    act = sub.add_parser('activate', help='Write volatile authorization marker for one reviewed component')
    act.add_argument('--component', required=True, choices=sorted(COMPONENT_MARKERS))
    act.add_argument('--config', type=Path, required=True)
    act.add_argument('--confirm-policy-sha256', required=True)

    acc = sub.add_parser('accept', help='Run non-destructive operational acceptance verification')
    acc.add_argument('--config', type=Path)
    acc.add_argument('--mp-repo', type=Path)

    rb = sub.add_parser('rollback', help='Remove volatile authorization markers to fence writers')
    rb.add_argument('--component', default='all', choices=['all', *sorted(COMPONENT_MARKERS), *standing.USPS_MARKERS],
                    help='all leaves the independently authorized USPS workers alone')

    args = parser.parse_args()
    keeper = standing.Standing(state_dir=args.state_dir, run_dir=args.run_dir, etc_dir=args.etc_dir, runtime_root=args.runtime_root)

    if getattr(args, 'dotenv', None):
        keeper.dotenv = args.dotenv

    def drift():
        return projections.review(keeper, args.roles) if args.in_place_upgrade and args.dotenv else None

    def activate(component, *rest, **options):
        keeper.refuse_fenced()
        return activate_component(component, *rest, **options)

    def rollback(component, run_dir):
        keeper.forget(COMPONENT_MARKERS if component == 'all' else [component])
        if component in standing.USPS_MARKERS:
            keeper.revoke(standing.USPS_MARKERS[component])
            return dict(rolled_back=component, systemd_stop_commands=[f'sudo systemctl stop {u}' for u in standing.UNITS[component]])
        return rollback_component(component, run_dir)

    if args.command in STANDING_COMMANDS:
        try:
            res = STANDING_COMMANDS[args.command](keeper, args)
        except (standing.Refused, standing.Waiting) as exc:
            sys.exit(f'Stopped: {exc}')
        print(json.dumps(res, indent=2, sort_keys=True))
        if args.command == 'boot-resume' and not res['ok']:
            sys.exit(standing.WAITING if res['waiting'] else standing.REFUSED)
        sys.exit(0 if res.get('ok', True) or args.command == 'standing' else 1)
    if args.command == 'preflight':
        res = preflight_checks(args.repo, args.systemd_dir, args.run_dir,
                               dotenv=args.dotenv, config_path=args.config,
                               mp_repo=args.mp_repo, operator_bind=args.operator_bind,
                               appsmith_manifest=args.appsmith_manifest,
                               venv_dir=args.venv, roles=args.roles,
                               etc_dir=args.etc_dir, standalone_root=args.standalone_root)
        print(json.dumps(res, indent=2, sort_keys=True))
        sys.exit(0 if res['ok'] else 1)
    elif args.command in ('plan', 'install') and args.components:
        render = lambda path: render_unit(path, args.runtime_root, args.runtime_user)  # noqa: E731
        plan = scoped.scoped_plan(
            repo=args.repo, systemd_dir=args.systemd_dir, run_dir=args.run_dir, dotenv=args.dotenv,
            components=args.components, render=render, project=project_env, validate_roles=validate_dotenv_for_roles,
            runtime_root=args.runtime_root, check_runtime=check_venv_psycopg,
            catalog_bind=args.catalog_bind, n8n_source=args.n8n_source,
            stock_policy=args.stock_policy or args.etc_dir / 'commerce-stock.json')
        if args.command == 'install' and not args.dry_run and plan['ok']:
            plan['applied'] = scoped.scoped_install(
                plan, repo=args.repo, systemd_dir=args.systemd_dir, run_dir=args.run_dir, dotenv=args.dotenv,
                project=project_env, atomic_write=atomic_write_private, render=render,
                catalog_bind=args.catalog_bind)
        elif args.command == 'install':
            plan['applied'] = None
        print(json.dumps(plan, indent=2, sort_keys=True))
        sys.exit(0 if plan['ok'] else 1)
    elif args.command == 'enable-catalog':
        render = lambda path: render_unit(path, args.runtime_root, args.runtime_user)  # noqa: E731
        res = scoped.enable_catalog(args.component, repo=args.repo, systemd_dir=args.systemd_dir,
                                    run_dir=args.run_dir, confirm_sha256=args.confirm_projection_sha256,
                                    render=render, activate=activate, rollback=rollback,
                                    dotenv=args.dotenv or next(filter(Path.is_file, [args.repo / '.env']), None), project=project_env)
        if res['enabled']:
            res['standing'] = keeper.record(args.component)
        print(json.dumps(res, indent=2, sort_keys=True))
        sys.exit(0 if res['enabled'] else 1)
    elif args.command == 'disable-catalog':
        res = scoped.disable_catalog(args.component, run_dir=args.run_dir, rollback=rollback)
        print(json.dumps(res, indent=2, sort_keys=True))
        sys.exit(0 if res['writers_fenced'] and res['drained'] else 1)
    elif args.command == 'catalog-status':
        render = lambda path: render_unit(path, args.runtime_root, args.runtime_user)  # noqa: E731
        components = [args.component] if args.component else sorted(scoped.CATALOG_PORTS)
        print(json.dumps([scoped.catalog_status(c, repo=args.repo, systemd_dir=args.systemd_dir,
                                                run_dir=args.run_dir, render=render) for c in components],
                         indent=2, sort_keys=True))
    elif args.command == 'plan':
        result = host_install_plan(args.repo, args.systemd_dir, args.run_dir,
                                   args.etc_dir, args.standalone_root, args.dotenv, args.roles,
                                   runtime_root=args.runtime_root, in_place_upgrade=args.in_place_upgrade, drift=drift())
        print(json.dumps(result, indent=2, sort_keys=True))
        sys.exit(0 if result['ok'] else 1)
    elif args.command == 'install':
        plan = host_install_plan(args.repo, args.systemd_dir, args.run_dir,
                                 args.etc_dir, args.standalone_root, args.dotenv, args.roles,
                                 runtime_root=args.runtime_root,
                                 in_place_upgrade=args.in_place_upgrade, drift=drift())
        install_units(args.repo, args.systemd_dir, dry_run=True, preserve_operator=plan['preserve_operator'],
                      runtime_root=args.runtime_root, runtime_user=args.runtime_user)
        # A full install rewrites every unit, so running scheduled workers must be drained
        # first. The dry run reports the same blocker the real install enforces.
        if (args.in_place_upgrade and any(name not in DAEMONS for name in plan['active_services'])
                and not (args.dry_run and args.caller_drains_workers)):
            plan['blockers'].append('drain_scheduled_workers_before_install')
            plan['ok'] = False
            plan['hint'] = ('Use --components to install only the selected components without draining '
                            'unrelated services')
        if args.dry_run or not plan['ok']:
            print(json.dumps(plan, indent=2, sort_keys=True))
            sys.exit(0 if plan['ok'] else 1)
        if args.venv:
            vc = check_venv_psycopg(args.venv)
            if not vc['ok']:
                raise RuntimeError(f"Target runtime venv check failed: {vc['detail']}")
        inbox_roles = {'receiver', 'worker', 'gift-worker'} & set(args.roles)
        if inbox_roles and not args.in_place_upgrade:
            if not args.inbox_config or not args.dotenv:
                parser.error('Inbox roles require the reviewed receiver configuration and private dotenv')
            command = [
                str((args.venv or args.runtime_root / '.commerce-venv') / 'bin/python'),
                '-B', str(args.repo / 'scripts/commerce_inbox_schema.py'),
                '--dotenv', str(args.dotenv), '--receiver-config', str(args.inbox_config),
            ]
            operator_env = args.inbox_operator_env or args.run_dir / 'commerce-order-operator.env'
            if args.inbox_operator_env or operator_env.is_file():
                command.extend(['--operator-env', str(operator_env)])
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        standalone = detect_standalone_operator(args.systemd_dir, args.etc_dir, args.standalone_root)
        units = install_units(args.repo, args.systemd_dir, dry_run=args.dry_run,
                              preserve_operator=plan['preserve_operator'], runtime_root=args.runtime_root,
                              runtime_user=args.runtime_user)
        roles = project_roles(args.dotenv, args.run_dir, args.roles, dry_run=args.dry_run) if args.dotenv else []
        checkout = (scoped.refresh_checkout_catalog(args.dotenv, args.run_dir, project_env)
                    if args.dotenv and args.in_place_upgrade else 'not_applicable')
        try:
            renewed = projections.refresh(keeper, args.roles) if args.dotenv and args.in_place_upgrade else dict(refreshed={}, endpoints_started=[])
        except (standing.Refused, standing.Waiting) as exc:
            sys.exit(f'Stopped: {exc}')
        kept_standing = {}
        if args.in_place_upgrade and keeper.enrolled():
            # The reviewed upgrade wrote these runtime files again, and the caller restarts their services.
            kept = keeper.load()['components']
            for component in [c for c in kept if set(scoped.COMPONENT_ROLES.get(c, ())) & set(args.roles)
                              or c == 'checkout-tax' and checkout == 'refreshed' or c in renewed['refreshed']]:
                kept_standing[component] = keeper.record(component, keep_units=True)
                if not kept_standing[component]['survives_reboot']:
                    print(f"WARNING: a reboot would leave {component} off: {kept_standing[component]['reason']}", file=sys.stderr)
        binds = install_catalog_bind(args.systemd_dir, args.catalog_bind, dry_run=args.dry_run) if args.catalog_bind else []
        print(json.dumps(dict(installed_units=units, projected_roles=roles, catalog_endpoint_binds=binds,
                              checkout_catalog=checkout, renewed_settings=renewed, standing=kept_standing,
                              standalone_operator_preserved=standalone['present'],
                              inbox_schema_prepared=bool(inbox_roles and not args.in_place_upgrade), writers_activated=False), indent=2, sort_keys=True))
    elif args.command == 'migrate-config':
        print(json.dumps(migrate_legacy_config(args.source, args.destination), indent=2, sort_keys=True))
    elif args.command == 'verify':
        print(json.dumps(build_readiness_report(args.repo, args.systemd_dir, args.run_dir,
                                                config_path=args.config, mp_repo=args.mp_repo,
                                                etc_dir=args.etc_dir, standalone_root=args.standalone_root,
                                                runtime_root=args.runtime_root, runtime_user=args.runtime_user),
                         indent=2, sort_keys=True))
    elif args.command == 'activate':
        res = activate(args.component, args.run_dir, args.config, args.confirm_policy_sha256,
                       etc_dir=args.etc_dir, runtime_root=args.runtime_root)
        res['standing'] = keeper.record(args.component)
        if res['standing']['survives_reboot']:
            res['next_step'] = f'Start it, now and after every reboot: resume --component {args.component}'
        print(json.dumps(res, indent=2, sort_keys=True))
    elif args.command == 'accept':
        res = operational_acceptance(args.repo, args.systemd_dir, args.run_dir,
                                     config_path=args.config, mp_repo=args.mp_repo,
                                     etc_dir=args.etc_dir, standalone_root=args.standalone_root,
                                     runtime_root=args.runtime_root, runtime_user=args.runtime_user)
        print(json.dumps(res, indent=2, sort_keys=True))
        sys.exit(0 if res['ok'] else 1)
    elif args.command == 'rollback':
        print(json.dumps(rollback(args.component, args.run_dir), indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
