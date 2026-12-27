#!/usr/bin/env python3
"""Prepare coordinated standing-policy candidates and repeatable DR 1002/SUTS registry refreshes (#342).

Never modifies live configs in place, never invents ERP liability accounts, and never silently
broadens collection or paid-freight scope. All staged artifacts are written mode 0600 into an
explicit output directory and verified against commerce_policy_renewal.audit_configs().
"""
import argparse
from copy import deepcopy
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
ERP_APP = ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'
SCRIPTS = ROOT / 'scripts'
for p in (str(ERP_APP), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import commerce_policy_renewal as renewal  # noqa: E402
from rootedops_commerce.co_gis_policy import validate_dynamic_config  # noqa: E402


def canonical_sha256(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _atomic_write_private(path: Path, payload: dict) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    raw = json.dumps(payload, indent=2, sort_keys=True) + '\n'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(raw)
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _require_verified_account(account: str, label: str, verified_accounts: set[str]) -> str:
    clean = str(account or '').strip()
    if not clean:
        raise ValueError(f'{label} must be a non-empty ERPNext Liability account name')
    if clean not in verified_accounts:
        raise ValueError(f'{label} ({clean!r}) is not in the operator-verified ERPNext Liability account list')
    return clean


def _archive_section(target: dict, active_key: str, history_key: str, *, key_mode: str) -> str | None:
    active = target.get(active_key)
    if not isinstance(active, dict):
        return None
    hist = target.setdefault(history_key, {})
    if not isinstance(hist, dict):
        raise ValueError(f'{history_key} must be a JSON object')
    entry_key = canonical_sha256(active) if key_mode == 'sha256' else active.get('policy_id')
    if not entry_key:
        raise ValueError(f'Active {active_key} lacks an archive key')
    if entry_key in hist and hist[entry_key] != active:
        raise ValueError(f'Conflicting historical entry already exists in {history_key}[{entry_key}]')
    hist[entry_key] = deepcopy(active)
    return entry_key


def _sync_routine_tax_link(container: dict, routine_key: str, history_key: str,
                           new_tax_policy_id: str, new_routine_policy_id: str | None) -> str | None:
    routine = container.get(routine_key)
    if not isinstance(routine, dict) or routine.get('enabled') is False:
        return None
    if not new_routine_policy_id:
        raise ValueError('--new-routine-policy-id is required when an active routine order policy is present')
    if new_routine_policy_id == new_tax_policy_id:
        raise ValueError('--new-routine-policy-id and --new-tax-policy-id must be distinct')
    archived = _archive_section(container, routine_key, history_key, key_mode='policy_id')
    routine['policy_id'] = new_routine_policy_id
    routine['tax_policy_id'] = new_tax_policy_id
    return archived


def build_dynamic_section(
    registry: dict,
    *,
    review_reference: str,
    as_of: str,
    verified_accounts: set[str],
    state_administered_account: str,
    state_administered_grocery_account: str | None = None,
    state_remittance_channel: str = 'colorado_revenue_online',
    enable_home_rule_suts: bool = False,
    home_rule_suts_account: str | None = None,
    home_rule_suts_grocery_account: str | None = None,
    enable_state_administered_freight: bool = False,
    freight_review_reference: str | None = None,
    excluded_freight_jurisdictions: list[str] | None = None,
    by_jurisdiction: dict | None = None,
) -> dict:
    """Assemble a validated co_gis.dynamic_jurisdictions block from reviewed inputs."""
    sa_sales = _require_verified_account(state_administered_account, 'state_administered Sales account', verified_accounts)
    sa_grocery = (
        _require_verified_account(state_administered_grocery_account, 'state_administered Grocery account', verified_accounts)
        if state_administered_grocery_account else sa_sales
    )
    by_route = {
        'state_administered': {
            'enabled': True,
            'Sales': sa_sales,
            'Grocery': sa_grocery,
            'remittance_channel': state_remittance_channel.strip(),
        },
    }
    if enable_home_rule_suts:
        if not home_rule_suts_account:
            raise ValueError('--home-rule-suts-account is required when --enable-home-rule-suts is set')
        hr_sales = _require_verified_account(home_rule_suts_account, 'home_rule_suts Sales account', verified_accounts)
        hr_grocery = (
            _require_verified_account(home_rule_suts_grocery_account, 'home_rule_suts Grocery account', verified_accounts)
            if home_rule_suts_grocery_account else hr_sales
        )
        by_route['home_rule_suts'] = {
            'enabled': True,
            'Sales': hr_sales,
            'Grocery': hr_grocery,
            'remittance_channel': 'colorado_suts_home_rule',
        }
    else:
        by_route['home_rule_suts'] = {
            'enabled': False,
            'remittance_channel': 'colorado_suts_home_rule',
            'activation_prerequisite': (
                'Confirm SUTS enrollment, home-rule remittance workflow and ERPNext liability account; '
                'historical cash farmers market organizer payments do not satisfy online retail remittance readiness.'
            ),
        }

    parsed_by_juris = {}
    for jkey, entry in (by_jurisdiction or {}).items():
        if not isinstance(entry, dict):
            raise ValueError(f'by_jurisdiction[{jkey!r}] must be a mapping')
        for field in ('account_head', 'Sales', 'Grocery'):
            if entry.get(field) is not None:
                _require_verified_account(entry[field], f'by_jurisdiction.{jkey}.{field}', verified_accounts)
        parsed_by_juris[jkey] = deepcopy(entry)

    section = {
        'enabled': True,
        'version': 1,
        'review_reference': review_reference.strip(),
        'require_authoritative_registry': True,
        'collection_scope': {
            'state': 'CO',
            'allowed_levels': ['state', 'county', 'municipal', 'special_district'],
            'allowed_tax_types': ['Sales', 'Grocery'],
            'require_state_row': True,
        },
        'administration_registry': deepcopy(registry),
        'liability_routing': {
            'by_route': by_route,
            'by_level': {},
            'by_jurisdiction': parsed_by_juris,
        },
    }
    if enable_state_administered_freight:
        if not freight_review_reference or not freight_review_reference.strip():
            raise ValueError('--freight-review-reference is required with --enable-state-administered-freight')
        section['optional_freight'] = {
            'allowed_routes': ['state_administered'],
            'review_reference': freight_review_reference.strip(),
            'excluded_jurisdictions': sorted(set(excluded_freight_jurisdictions or [])),
            'authority_references': {},
        }
    validate_dynamic_config(section, as_of)
    return section


def prepare_coordinated_policy(
    *,
    worker_config: dict,
    registry: dict,
    new_tax_policy_id: str,
    new_routine_policy_id: str | None,
    as_of: str,
    checkout_config: dict | None = None,
    erp_site_config: dict | None = None,
    dynamic_section: dict | None = None,
    refresh_only: bool = False,
) -> dict:
    """Stage coordinated worker/checkout/ERP/WP policy candidates with prior-digest retention and audit."""
    ref_day = date.fromisoformat(as_of)
    worker = deepcopy(worker_config)
    checkout = deepcopy(checkout_config) if checkout_config is not None else None
    erp = deepcopy(erp_site_config) if erp_site_config is not None else None

    active_tax = worker.get('channel_tax_policy')
    if not isinstance(active_tax, dict) or not isinstance(active_tax.get('co_gis'), dict):
        raise ValueError('Worker configuration must contain an active channel_tax_policy with co_gis')
    old_tax_sha = canonical_sha256(active_tax)

    if checkout is not None:
        if canonical_sha256(checkout.get('channel_tax_policy') or {}) != old_tax_sha:
            raise ValueError('Checkout channel_tax_policy differs from worker before staging')
    if erp is not None:
        if canonical_sha256(erp.get('commerce_channel_tax_policy') or {}) != old_tax_sha:
            raise ValueError('ERP commerce_channel_tax_policy differs from worker before staging')

    # Ensure new policy IDs do not collide with any active or archived ID.
    existing_ids = renewal._collect_all_policy_ids(worker)
    if erp is not None:
        existing_ids |= renewal._collect_all_policy_ids(erp)
    if new_tax_policy_id in existing_ids:
        raise ValueError(f'--new-tax-policy-id {new_tax_policy_id!r} was already used')
    if new_routine_policy_id and new_routine_policy_id in existing_ids:
        raise ValueError(f'--new-routine-policy-id {new_routine_policy_id!r} was already used')

    _archive_section(worker, 'channel_tax_policy', 'channel_tax_policy_history', key_mode='sha256')
    archived_routine = _sync_routine_tax_link(
        worker, 'routine_order_policy', 'routine_order_policy_history',
        new_tax_policy_id, new_routine_policy_id,
    )

    new_tax = worker['channel_tax_policy']
    new_tax['policy_id'] = new_tax_policy_id
    if refresh_only:
        existing_dyn = new_tax['co_gis'].get('dynamic_jurisdictions')
        if not isinstance(existing_dyn, dict) or existing_dyn.get('enabled') is not True:
            raise ValueError('refresh-registry requires an existing enabled dynamic_jurisdictions section')
        updated_dyn = deepcopy(existing_dyn)
        updated_dyn['require_authoritative_registry'] = True
        updated_dyn['administration_registry'] = deepcopy(registry)
        validate_dynamic_config(updated_dyn, as_of)
        new_tax['co_gis']['dynamic_jurisdictions'] = updated_dyn
    else:
        if dynamic_section is None:
            raise ValueError('dynamic_section is required for initial preparation')
        validate_dynamic_config(dynamic_section, as_of)
        new_tax['co_gis']['dynamic_jurisdictions'] = deepcopy(dynamic_section)

    new_tax_sha = canonical_sha256(new_tax)

    if checkout is not None:
        checkout['channel_tax_policy'] = deepcopy(new_tax)

    erp_patch = None
    if erp is not None:
        _archive_section(erp, 'commerce_channel_tax_policy', 'commerce_channel_tax_policy_history', key_mode='sha256')
        erp['commerce_channel_tax_policy'] = deepcopy(new_tax)
        _sync_routine_tax_link(
            erp, 'commerce_routine_order', 'commerce_routine_order_history',
            new_tax_policy_id, new_routine_policy_id,
        )
        erp_patch = {
            'commerce_channel_tax_policy': erp['commerce_channel_tax_policy'],
            'commerce_channel_tax_policy_history': erp['commerce_channel_tax_policy_history'],
        }
        if 'commerce_routine_order' in erp:
            erp_patch['commerce_routine_order'] = erp['commerce_routine_order']
        if 'commerce_routine_order_history' in erp:
            erp_patch['commerce_routine_order_history'] = erp['commerce_routine_order_history']

    audit = renewal.audit_configs(
        worker,
        checkout_config=checkout,
        erp_site_config=erp,
        wp_policy_digest=new_tax_sha,
        as_of=ref_day,
    )
    if audit['status'] == 'failed':
        raise ValueError(f"Staged policy failed audit: {audit['failures']}")

    return {
        'worker_config': worker,
        'checkout_config': checkout,
        'erp_site_config': erp,
        'erp_site_config_patch': erp_patch,
        'wp_policy_sha256': new_tax_sha,
        'previous_policy_sha256': old_tax_sha,
        'archived_routine_policy_id': archived_routine,
        'registry_sha256': new_tax['co_gis']['dynamic_jurisdictions']['administration_registry']['registry_sha256'],
        'enabled_routes': sorted(
            r for r, cfg in new_tax['co_gis']['dynamic_jurisdictions']['liability_routing']['by_route'].items()
            if cfg.get('enabled', True) is True
        ),
        'disabled_routes': sorted(
            r for r, cfg in new_tax['co_gis']['dynamic_jurisdictions']['liability_routing']['by_route'].items()
            if cfg.get('enabled', True) is False
        ),
        'audit': audit,
    }


def enable_remittance_route(
    *,
    worker_config: dict,
    route: str,
    account: str,
    remittance_channel: str,
    verified_accounts: set[str],
    review_reference: str,
    new_tax_policy_id: str,
    new_routine_policy_id: str | None,
    as_of: str,
    grocery_account: str | None = None,
    checkout_config: dict | None = None,
    erp_site_config: dict | None = None,
) -> dict:
    """Independently activate a standing remittance route (e.g. home_rule_suts after SUTS enrollment)."""
    existing_dyn = deepcopy((worker_config.get('channel_tax_policy') or {}).get('co_gis', {}).get('dynamic_jurisdictions'))
    if not isinstance(existing_dyn, dict) or existing_dyn.get('enabled') is not True:
        raise ValueError('enable-route requires an existing enabled dynamic_jurisdictions policy')
    sales_acct = _require_verified_account(account, f'{route} Sales account', verified_accounts)
    groc_acct = (
        _require_verified_account(grocery_account, f'{route} Grocery account', verified_accounts)
        if grocery_account else sales_acct
    )
    existing_dyn['liability_routing']['by_route'][route] = {
        'enabled': True,
        'Sales': sales_acct,
        'Grocery': groc_acct,
        'remittance_channel': remittance_channel.strip(),
        'activation_review_reference': review_reference.strip(),
    }
    return prepare_coordinated_policy(
        worker_config=worker_config,
        checkout_config=checkout_config,
        erp_site_config=erp_site_config,
        registry=existing_dyn['administration_registry'],
        new_tax_policy_id=new_tax_policy_id,
        new_routine_policy_id=new_routine_policy_id,
        as_of=as_of,
        dynamic_section=existing_dyn,
        refresh_only=False,
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    for name, help_text in (
        ('prepare', 'Prepare initial coordinated standing-policy candidate with dynamic Colorado jurisdictions'),
        ('refresh-registry', 'Refresh administration_registry across coordinated policies without changing business routing'),
        ('enable-route', 'Independently activate a remittance route (e.g. home_rule_suts) after enrollment readiness'),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument('--worker-config', type=Path, required=True)
        p.add_argument('--checkout-config', type=Path)
        p.add_argument('--erp-site-config', type=Path)
        if name in ('prepare', 'refresh-registry'):
            p.add_argument('--registry', type=Path, required=True)
        p.add_argument('--new-tax-policy-id', required=True)
        p.add_argument('--new-routine-policy-id')
        p.add_argument('--as-of', default=date.today().isoformat())
        p.add_argument('--output-dir', type=Path, required=True)
        if name == 'prepare':
            p.add_argument('--verified-erp-accounts', type=Path, required=True,
                           help='JSON list of verified enabled ERPNext Liability account names')
            p.add_argument('--review-reference', required=True)
            p.add_argument('--state-administered-account', default='Colorado State Sales Tax Payable - DML')
            p.add_argument('--state-administered-grocery-account')
            p.add_argument('--state-remittance-channel', default='colorado_revenue_online')
            p.add_argument('--enable-home-rule-suts', action='store_true',
                           help='Explicitly activate home_rule_suts after SUTS enrollment is confirmed (off by default)')
            p.add_argument('--home-rule-suts-account',
                           help='Verified ERPNext Liability account for home_rule_suts (required with --enable-home-rule-suts)')
            p.add_argument('--home-rule-suts-grocery-account')
            p.add_argument('--enable-state-administered-freight', action='store_true')
            p.add_argument('--freight-review-reference')
            p.add_argument('--exclude-freight-jurisdiction', action='append', default=[])
        elif name == 'enable-route':
            p.add_argument('--route', required=True, choices=('home_rule_suts', 'home_rule_direct', 'state_administered'))
            p.add_argument('--account', required=True)
            p.add_argument('--grocery-account')
            p.add_argument('--remittance-channel', default='colorado_suts_home_rule')
            p.add_argument('--verified-erp-accounts', type=Path, required=True)
            p.add_argument('--review-reference', required=True)

    args = parser.parse_args(argv)
    if args.output_dir.exists() and any(args.output_dir.iterdir()):
        parser.error('--output-dir must be a new or empty private directory')

    worker_cfg = json.loads(args.worker_config.read_text(encoding='utf-8'))
    checkout_cfg = json.loads(args.checkout_config.read_text(encoding='utf-8')) if args.checkout_config else None
    erp_cfg = json.loads(args.erp_site_config.read_text(encoding='utf-8')) if args.erp_site_config else None

    if args.command == 'enable-route':
        verified = set(json.loads(args.verified_erp_accounts.read_text(encoding='utf-8')))
        staged = enable_remittance_route(
            worker_config=worker_cfg,
            checkout_config=checkout_cfg,
            erp_site_config=erp_cfg,
            route=args.route,
            account=args.account,
            grocery_account=args.grocery_account,
            remittance_channel=args.remittance_channel,
            verified_accounts=verified,
            review_reference=args.review_reference,
            new_tax_policy_id=args.new_tax_policy_id,
            new_routine_policy_id=args.new_routine_policy_id,
            as_of=args.as_of,
        )
    else:
        registry = json.loads(args.registry.read_text(encoding='utf-8'))
        dynamic_section = None
        if args.command == 'prepare':
            verified = set(json.loads(args.verified_erp_accounts.read_text(encoding='utf-8')))
            dynamic_section = build_dynamic_section(
                registry,
                review_reference=args.review_reference,
                as_of=args.as_of,
                verified_accounts=verified,
                state_administered_account=args.state_administered_account,
                state_administered_grocery_account=args.state_administered_grocery_account,
                state_remittance_channel=args.state_remittance_channel,
                enable_home_rule_suts=args.enable_home_rule_suts,
                home_rule_suts_account=args.home_rule_suts_account,
                home_rule_suts_grocery_account=args.home_rule_suts_grocery_account,
                enable_state_administered_freight=args.enable_state_administered_freight,
                freight_review_reference=args.freight_review_reference,
                excluded_freight_jurisdictions=args.exclude_freight_jurisdiction,
            )

        staged = prepare_coordinated_policy(
            worker_config=worker_cfg,
            checkout_config=checkout_cfg,
            erp_site_config=erp_cfg,
            registry=registry,
            new_tax_policy_id=args.new_tax_policy_id,
            new_routine_policy_id=args.new_routine_policy_id,
            as_of=args.as_of,
            dynamic_section=dynamic_section,
            refresh_only=(args.command == 'refresh-registry'),
        )

    args.output_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(args.output_dir, 0o700)
    files = {}
    files['commerce-order.json'] = _atomic_write_private(args.output_dir / 'commerce-order.json', staged['worker_config'])
    if staged['checkout_config'] is not None:
        files['checkout-tax.json'] = _atomic_write_private(args.output_dir / 'checkout-tax.json', staged['checkout_config'])
    if staged['erp_site_config_patch'] is not None:
        files['erp-site-config-patch.json'] = _atomic_write_private(
            args.output_dir / 'erp-site-config-patch.json', staged['erp_site_config_patch'],
        )
    manifest = {
        'mode': args.command,
        'as_of': args.as_of,
        'policy_sha256': staged['wp_policy_sha256'],
        'previous_policy_sha256': staged['previous_policy_sha256'],
        'registry_sha256': staged['registry_sha256'],
        'enabled_routes': staged['enabled_routes'],
        'disabled_routes': staged['disabled_routes'],
        'audit_status': staged['audit']['status'],
        'audit_warnings': staged['audit']['warnings'],
        'staged_files_sha256': files,
    }
    _atomic_write_private(args.output_dir / 'preparation-manifest.json', manifest)
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
