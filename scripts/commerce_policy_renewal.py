#!/usr/bin/env python3
"""Read-only policy validity audit and safe staged renewal tooling for commerce configs.

Subcommands:
- `audit`: Recursively audits all effective-dated policy windows across worker,
  checkout, and optional ERPNext site configuration files, reporting expiration
  status, days remaining, and year-boundary reassessment warnings (including
  Colorado Retail Delivery Fee exemption close-out requirements).
- `stage-renewal`: Writes a separate `0600` reviewed renewal candidate with
  updated validity dates, new `policy_id` (and synced `tax_policy_id`), and
  recorded `review_reference`, refusing in-place overwrites, missing review
  references, or silent cross-year carryover of `retail_delivery_fee.disposition
  == 'not_due'` without an explicit `--rdf-review-reference`. Never activates
  or enables disabled writers.
"""
import argparse
from copy import deepcopy
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
WRITER_FLAGS = (
    'automation_enabled',
    'automatic_capture',
    'publication_enabled',
    'operator_admission_enabled',
    'commerce_order_integration_enabled',
    'enabled',
)
PRIMARY_POLICY_KEYS = frozenset({
    'channel_tax_policy',
    'commerce_channel_tax_policy',
    'routine_order_policy',
    'commerce_routine_order',
})
GUIDED_PARENT_KEYS = frozenset({'guided_decisions'})


def _parse_iso_date(value: str, label: str) -> date:
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value.strip()):
        raise ValueError(f'{label} must be an ISO YYYY-MM-DD date')
    return date.fromisoformat(value.strip())


def _canonical_sha256(obj) -> str:
    encoded = json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def _atomic_write_private(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.policy-renewal-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _is_history_key(key: str) -> bool:
    return isinstance(key, str) and key.endswith('_history')


def _evaluate_window(valid_from_raw, valid_through_raw, as_of: date, warn_days: int):
    try:
        start = _parse_iso_date(valid_from_raw, 'valid_from')
        stop = _parse_iso_date(valid_through_raw, 'valid_through')
    except ValueError:
        return None, None, None, 'expired', False, True
    if start > stop:
        return start, stop, (stop - as_of).days, 'expired', False, True
    days_remaining = (stop - as_of).days
    effective_on_as_of = start <= as_of <= stop
    if days_remaining < 0:
        status = 'expired'
    elif days_remaining <= warn_days:
        status = 'expiring_soon'
    else:
        status = 'ok'
    return start, stop, days_remaining, status, effective_on_as_of, False


def _audit_tree(
    node,
    *,
    path_prefix: str,
    as_of: date,
    warn_days: int,
    parent_active: bool,
    enclosing_window,
    policies: list,
    rdf_entries: list,
    warnings: list,
    is_root: bool = False,
) -> None:
    if not isinstance(node, dict):
        return

    # Top-level config `enabled` controls overall worker mode; evaluate per-section
    # `enabled` inside policy subtrees rather than hiding active sub-policies.
    if is_root:
        active = True
    else:
        node_enabled = node.get('enabled')
        active = parent_active and (node_enabled is not False)

    current_window = enclosing_window
    has_dates = 'valid_from' in node or 'valid_through' in node
    if has_dates:
        start, stop, days_remaining, status, effective_on_as_of, invalid = _evaluate_window(
            node.get('valid_from'), node.get('valid_through'), as_of, warn_days
        )
        entry = {
            'path': path_prefix or '<root>',
            'policy_id': node.get('policy_id'),
            'tax_policy_id': node.get('tax_policy_id'),
            'active': active,
            'valid_from': node.get('valid_from'),
            'valid_through': node.get('valid_through'),
            'days_remaining': days_remaining,
            'status': status,
            'effective_on_as_of': effective_on_as_of,
            'review_reference': node.get('review_reference'),
        }
        if isinstance(node.get('retail_delivery_fee'), dict):
            rdf = node['retail_delivery_fee']
            entry['retail_delivery_fee'] = {
                'disposition': rdf.get('disposition'),
                'review_reference': rdf.get('review_reference'),
            }
        policies.append(entry)
        current_window = (start, stop, days_remaining, status)

        if invalid:
            warnings.append({
                'code': 'invalid_validity_window',
                'path': entry['path'],
                'message': f"Policy window at {entry['path']} has missing or invalid valid_from/valid_through dates.",
            })
        elif active and stop is not None:
            if stop.month == 12 and stop.day == 31 and status in ('expiring_soon', 'expired'):
                next_year = stop.year + 1
                warnings.append({
                    'code': 'year_boundary_policy_renewal',
                    'path': entry['path'],
                    'message': (
                        f"Active policy window at {entry['path']} expires on {stop.isoformat()} "
                        f"({days_remaining} days remaining as of {as_of.isoformat()}); "
                        f"renew and align worker and ERP policies before {next_year}-01-01."
                    ),
                })

    if isinstance(node.get('retail_delivery_fee'), dict):
        rdf = node['retail_delivery_fee']
        rdf_path = f'{path_prefix}.retail_delivery_fee' if path_prefix else 'retail_delivery_fee'
        disposition = rdf.get('disposition')
        review_ref = rdf.get('review_reference')
        win_start, win_stop, win_days, win_status = current_window or (None, None, None, None)
        reassessment_required = False
        if disposition == 'not_due':
            if win_stop is not None and (
                (win_stop.month == 12 and win_stop.day == 31 and win_status in ('expiring_soon', 'expired'))
                or (win_start is not None and win_start.year != win_stop.year)
            ):
                reassessment_required = True
                if active:
                    if win_start is not None and win_start.year != win_stop.year:
                        warnings.append({
                            'code': 'year_boundary_rdf_reassessment',
                            'path': rdf_path,
                            'message': (
                                f"Colorado Retail Delivery Fee (RDF) 'not_due' exemption at {rdf_path} "
                                f"spans calendar years ({win_start.isoformat()} to {win_stop.isoformat()}); "
                                f"{win_start.year} calendar-year close reconciliation is required before approving {win_stop.year}."
                            ),
                        })
                    else:
                        next_year = win_stop.year + 1
                        warnings.append({
                            'code': 'year_boundary_rdf_reassessment',
                            'path': rdf_path,
                            'message': (
                                f"{win_stop.year} Colorado Retail Delivery Fee (RDF) 'not_due' exemption at {rdf_path} "
                                f"expires on {win_stop.isoformat()} and requires {win_stop.year} close reconciliation "
                                f"before approving {next_year}."
                            ),
                        })
        else:
            if active:
                warnings.append({
                    'code': 'rdf_review_required',
                    'path': rdf_path,
                    'message': (
                        f"Retail Delivery Fee at {rdf_path} has disposition={disposition!r}; "
                        f"explicit fee handling review is required."
                    ),
                })
        if active and not (isinstance(review_ref, str) and review_ref.strip()):
            warnings.append({
                'code': 'rdf_missing_review_reference',
                'path': rdf_path,
                'message': f"Retail Delivery Fee at {rdf_path} is missing a review_reference.",
            })
        rdf_entries.append({
            'path': rdf_path,
            'active': active,
            'disposition': disposition,
            'review_reference': review_ref,
            'valid_from': win_start.isoformat() if win_start else None,
            'valid_through': win_stop.isoformat() if win_stop else None,
            'year_boundary_reassessment_required': reassessment_required,
        })

    for key in sorted(node):
        if key == 'retail_delivery_fee' or _is_history_key(key):
            continue
        value = node[key]
        if isinstance(value, dict):
            child_path = f'{path_prefix}.{key}' if path_prefix else key
            _audit_tree(
                value,
                path_prefix=child_path,
                as_of=as_of,
                warn_days=warn_days,
                parent_active=active,
                enclosing_window=current_window,
                policies=policies,
                rdf_entries=rdf_entries,
                warnings=warnings,
                is_root=False,
            )


def audit_configs(
    config: dict,
    *,
    erp_site_config: dict = None,
    as_of: date = None,
    warn_days: int = 30,
) -> dict:
    """Recursively audit all effective-dated policy windows without mutating files."""
    if not isinstance(config, dict):
        raise ValueError('Configuration JSON must be an object')
    if erp_site_config is not None and not isinstance(erp_site_config, dict):
        raise ValueError('ERP site configuration JSON must be an object')
    if type(warn_days) is not int or warn_days < 0:
        raise ValueError('warn_days must be a non-negative integer')

    ref_date = as_of or datetime.now(timezone.utc).date()
    policies = []
    rdf_entries = []
    warnings = []

    _audit_tree(
        config,
        path_prefix='',
        as_of=ref_date,
        warn_days=warn_days,
        parent_active=True,
        enclosing_window=None,
        policies=policies,
        rdf_entries=rdf_entries,
        warnings=warnings,
        is_root=True,
    )

    if erp_site_config is not None:
        _audit_tree(
            erp_site_config,
            path_prefix='erp_site_config',
            as_of=ref_date,
            warn_days=warn_days,
            parent_active=True,
            enclosing_window=None,
            policies=policies,
            rdf_entries=rdf_entries,
            warnings=warnings,
            is_root=True,
        )
        worker_tax_id = (config.get('channel_tax_policy') or {}).get('policy_id')
        erp_tax_id = (erp_site_config.get('commerce_channel_tax_policy') or {}).get('policy_id')
        erp_routine_tax_id = (erp_site_config.get('commerce_routine_order') or {}).get('tax_policy_id')
        if worker_tax_id and erp_tax_id and worker_tax_id != erp_tax_id:
            warnings.append({
                'code': 'policy_id_drift',
                'path': 'erp_site_config.commerce_channel_tax_policy',
                'message': (
                    f"Worker channel_tax_policy.policy_id ({worker_tax_id!r}) differs from "
                    f"ERP commerce_channel_tax_policy.policy_id ({erp_tax_id!r})."
                ),
            })
        if erp_tax_id and erp_routine_tax_id and erp_tax_id != erp_routine_tax_id:
            warnings.append({
                'code': 'tax_policy_id_drift',
                'path': 'erp_site_config.commerce_routine_order',
                'message': (
                    f"ERP commerce_routine_order.tax_policy_id ({erp_routine_tax_id!r}) differs from "
                    f"ERP commerce_channel_tax_policy.policy_id ({erp_tax_id!r})."
                ),
            })

    active_policies = [p for p in policies if p['active']]
    expired_count = sum(1 for p in active_policies if p['status'] == 'expired')
    expiring_soon_count = sum(1 for p in active_policies if p['status'] == 'expiring_soon')
    ok_count = sum(1 for p in active_policies if p['status'] == 'ok')

    numeric_days = [p['days_remaining'] for p in active_policies if p['days_remaining'] is not None]
    min_days = min(numeric_days) if numeric_days else None

    if expired_count > 0:
        overall_status = 'expired'
    elif expiring_soon_count > 0:
        overall_status = 'expiring_soon'
    else:
        overall_status = 'ok'

    if not policies:
        warnings.append({
            'code': 'no_effective_dated_policies_found',
            'path': '<root>',
            'message': 'No effective-dated policy windows (valid_from/valid_through) were found.',
        })

    return {
        'as_of': ref_date.isoformat(),
        'warn_days': warn_days,
        'status': overall_status,
        'days_remaining': min_days,
        'min_days_remaining': min_days,
        'active_policy_count': len(active_policies),
        'expired_count': expired_count,
        'expiring_soon_count': expiring_soon_count,
        'ok_count': ok_count,
        'policies': policies,
        'retail_delivery_fees': rdf_entries,
        'warnings': warnings,
    }


def _collect_existing_policy_ids(node, *, is_root: bool = False, found: set = None) -> set:
    if found is None:
        found = set()
    if not isinstance(node, dict):
        return found
    if not is_root and isinstance(node.get('policy_id'), str) and node['policy_id'].strip():
        found.add(node['policy_id'].strip())
    for key, value in node.items():
        if _is_history_key(key) or not isinstance(value, dict):
            continue
        if is_root and key in PRIMARY_POLICY_KEYS:
            if isinstance(value.get('policy_id'), str) and value['policy_id'].strip():
                found.add(value['policy_id'].strip())
    if is_root and isinstance(node.get('policy_id'), str) and node['policy_id'].strip():
        found.add(node['policy_id'].strip())
    return found


def _collect_rdf_not_due(
    node,
    *,
    path_prefix: str,
    parent_active: bool,
    enclosing_years: set,
    out: list,
    is_root: bool = False,
) -> None:
    if not isinstance(node, dict):
        return
    active = True if is_root else (parent_active and node.get('enabled') is not False)
    years = set(enclosing_years)
    for field in ('valid_from', 'valid_through'):
        raw = node.get(field)
        if isinstance(raw, str) and ISO_DATE_RE.fullmatch(raw.strip()):
            try:
                years.add(date.fromisoformat(raw.strip()).year)
            except ValueError:
                pass
    rdf = node.get('retail_delivery_fee')
    if isinstance(rdf, dict) and rdf.get('disposition') == 'not_due':
        rdf_path = f'{path_prefix}.retail_delivery_fee' if path_prefix else 'retail_delivery_fee'
        out.append({
            'path': rdf_path,
            'enclosing_years': years,
            'existing_review_reference': rdf.get('review_reference'),
        })
    for key in sorted(node):
        if key == 'retail_delivery_fee' or _is_history_key(key):
            continue
        value = node[key]
        if isinstance(value, dict):
            child_path = f'{path_prefix}.{key}' if path_prefix else key
            _collect_rdf_not_due(
                value,
                path_prefix=child_path,
                parent_active=active,
                enclosing_years=years,
                out=out,
                is_root=False,
            )


def _apply_renewal(
    node,
    *,
    path_prefix: str,
    parent_key: str,
    valid_from: str,
    valid_through: str,
    new_policy_id: str,
    review_reference: str,
    rdf_review_reference: str,
    updated_paths: list,
    is_root: bool = False,
) -> None:
    if not isinstance(node, dict):
        return

    node_updated = False
    if 'valid_from' in node or 'valid_through' in node:
        node['valid_from'] = valid_from
        node['valid_through'] = valid_through
        node_updated = True

    if parent_key in PRIMARY_POLICY_KEYS or (is_root and ('valid_from' in node or 'valid_through' in node or 'policy_id' in node)):
        if 'policy_id' in node or parent_key in PRIMARY_POLICY_KEYS:
            node['policy_id'] = new_policy_id
            node_updated = True
        if 'tax_policy_id' in node:
            node['tax_policy_id'] = new_policy_id
            node_updated = True
        node['review_reference'] = review_reference
        node_updated = True
    elif parent_key and path_prefix.endswith(f'guided_decisions.{parent_key}'):
        if 'policy_id' in node:
            node['policy_id'] = f'{new_policy_id}-{parent_key}'
            node_updated = True
        if 'review_reference' in node or 'valid_from' in node or 'valid_through' in node:
            node['review_reference'] = review_reference
            node_updated = True

    if isinstance(node.get('retail_delivery_fee'), dict) and rdf_review_reference:
        node['retail_delivery_fee']['review_reference'] = rdf_review_reference
        updated_paths.append(f'{path_prefix}.retail_delivery_fee' if path_prefix else 'retail_delivery_fee')

    if node_updated:
        updated_paths.append(path_prefix or '<root>')

    for key in sorted(node):
        if key == 'retail_delivery_fee' or _is_history_key(key):
            continue
        value = node[key]
        if isinstance(value, dict):
            child_path = f'{path_prefix}.{key}' if path_prefix else key
            _apply_renewal(
                value,
                path_prefix=child_path,
                parent_key=key,
                valid_from=valid_from,
                valid_through=valid_through,
                new_policy_id=new_policy_id,
                review_reference=review_reference,
                rdf_review_reference=rdf_review_reference,
                updated_paths=updated_paths,
                is_root=False,
            )


def build_staged_renewal(
    source_data: dict,
    *,
    valid_from: str,
    valid_through: str,
    new_policy_id: str,
    review_reference: str,
    rdf_review_reference: str = None,
) -> tuple:
    """Validate and construct a renewed policy candidate without activating writers."""
    if not isinstance(source_data, dict):
        raise ValueError('Source configuration JSON must be an object')
    start = _parse_iso_date(valid_from, 'valid_from')
    stop = _parse_iso_date(valid_through, 'valid_through')
    if start > stop:
        raise ValueError('valid_from must be on or before valid_through')

    policy_id_clean = new_policy_id.strip() if isinstance(new_policy_id, str) else ''
    if not policy_id_clean:
        raise ValueError('A non-empty --new-policy-id is required')

    review_ref_clean = review_reference.strip() if isinstance(review_reference, str) else ''
    if not review_ref_clean:
        raise ValueError('A non-empty --review-reference is required; refusing silent policy extension')

    rdf_ref_clean = None
    if rdf_review_reference is not None:
        rdf_ref_clean = rdf_review_reference.strip() if isinstance(rdf_review_reference, str) else ''
        if not rdf_ref_clean:
            raise ValueError('--rdf-review-reference must be non-empty when supplied')

    existing_ids = _collect_existing_policy_ids(source_data, is_root=True)
    if policy_id_clean in existing_ids:
        raise ValueError(
            f"Refusing to reuse existing policy_id {policy_id_clean!r}; supply a new versioned --new-policy-id"
        )

    target_years = {start.year, stop.year}
    rdf_not_due = []
    _collect_rdf_not_due(
        source_data,
        path_prefix='',
        parent_active=True,
        enclosing_years=set(),
        out=rdf_not_due,
        is_root=True,
    )
    for item in rdf_not_due:
        enclosing = item['enclosing_years']
        crosses_year = (start.year != stop.year) or (bool(enclosing) and target_years != enclosing)
        if crosses_year:
            if not rdf_ref_clean:
                raise ValueError(
                    f"Refusing silent cross-year carryover of retail_delivery_fee.disposition='not_due' "
                    f"at {item['path']} into {sorted(target_years)} without explicit --rdf-review-reference"
                )
            existing_ref = (item.get('existing_review_reference') or '').strip()
            if existing_ref and rdf_ref_clean == existing_ref:
                raise ValueError(
                    f"Refusing to reuse prior retail_delivery_fee review_reference {existing_ref!r} "
                    f"at {item['path']} across calendar years; supply a new --rdf-review-reference"
                )

    candidate = deepcopy(source_data)
    updated_paths = []
    _apply_renewal(
        candidate,
        path_prefix='',
        parent_key='',
        valid_from=start.isoformat(),
        valid_through=stop.isoformat(),
        new_policy_id=policy_id_clean,
        review_reference=review_ref_clean,
        rdf_review_reference=rdf_ref_clean,
        updated_paths=updated_paths,
        is_root=True,
    )

    if not updated_paths:
        raise ValueError('No effective-dated policy windows found to renew in source configuration')

    # Guardrail: verify no disabled top-level writer flag was enabled.
    writers_state = {}
    for flag in WRITER_FLAGS:
        if flag in source_data:
            if source_data[flag] is False:
                candidate[flag] = False
            writers_state[flag] = bool(candidate.get(flag))

    return candidate, {
        'valid_from': start.isoformat(),
        'valid_through': stop.isoformat(),
        'new_policy_id': policy_id_clean,
        'review_reference': review_ref_clean,
        'rdf_review_reference': rdf_ref_clean,
        'updated_paths': sorted(set(updated_paths)),
        'writers_enabled': writers_state,
    }


def stage_renewal_file(
    source: Path,
    output: Path,
    *,
    valid_from: str,
    valid_through: str,
    new_policy_id: str,
    review_reference: str,
    rdf_review_reference: str = None,
) -> dict:
    """Write a 0600 staged renewal candidate to a separate path without touching source."""
    if not source.is_file():
        raise FileNotFoundError(f'Source configuration not found: {source}')
    if source.resolve() == output.resolve():
        raise ValueError('Refusing to overwrite source configuration in-place; supply a separate --output path')
    if output.exists() and os.path.samefile(source, output):
        raise ValueError('Refusing to overwrite source configuration in-place; supply a separate --output path')

    source_data = json.loads(source.read_text(encoding='utf-8'))
    candidate, meta = build_staged_renewal(
        source_data,
        valid_from=valid_from,
        valid_through=valid_through,
        new_policy_id=new_policy_id,
        review_reference=review_reference,
        rdf_review_reference=rdf_review_reference,
    )
    rendered = json.dumps(candidate, indent=2, sort_keys=True) + '\n'
    _atomic_write_private(output, rendered, mode=0o600)

    digests = {}
    for key in ('channel_tax_policy', 'commerce_channel_tax_policy', 'routine_order_policy', 'commerce_routine_order'):
        if isinstance(candidate.get(key), dict):
            digests[f'{key}_sha256'] = _canonical_sha256(candidate[key])

    return {
        'staged': True,
        'output': str(output),
        'mode': '0600',
        'output_sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
        'policy_digests': digests,
        **meta,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    p_audit = sub.add_parser('audit', help='Read-only audit of effective-dated policy windows')
    p_audit.add_argument('--config', type=Path, required=True, help='Path to worker/checkout JSON config')
    p_audit.add_argument('--erp-site-config', type=Path, default=None, help='Optional ERPNext site_config.json')
    p_audit.add_argument('--as-of', default=None, help='Audit date YYYY-MM-DD (default: UTC today)')
    p_audit.add_argument('--warn-days', type=int, default=30, help='Days-remaining warning threshold (default: 30)')
    p_audit.add_argument('--fail-on-warn', action='store_true', help='Exit non-zero if any active policy is expiring soon')

    p_stage = sub.add_parser('stage-renewal', help='Stage a 0600 reviewed policy renewal candidate')
    p_stage.add_argument('--source', type=Path, required=True, help='Source configuration JSON path')
    p_stage.add_argument('--output', type=Path, required=True, help='Separate staged output JSON path (0600)')
    p_stage.add_argument('--valid-from', required=True, help='New effective start date YYYY-MM-DD')
    p_stage.add_argument('--valid-through', required=True, help='New effective end date YYYY-MM-DD')
    p_stage.add_argument('--new-policy-id', required=True, help='New versioned policy_id')
    p_stage.add_argument('--review-reference', required=True, help='Recorded operator/accounting review reference')
    p_stage.add_argument(
        '--rdf-review-reference',
        default=None,
        help='Explicit Retail Delivery Fee reassessment review reference (required when extending not_due across calendar years)',
    )

    args = parser.parse_args(argv)
    try:
        if args.command == 'audit':
            as_of = _parse_iso_date(args.as_of, '--as-of') if args.as_of else None
            cfg = json.loads(args.config.read_text(encoding='utf-8'))
            erp_cfg = json.loads(args.erp_site_config.read_text(encoding='utf-8')) if args.erp_site_config else None
            report = audit_configs(cfg, erp_site_config=erp_cfg, as_of=as_of, warn_days=args.warn_days)
            print(json.dumps(report, indent=2, sort_keys=True))
            if report['status'] == 'expired':
                return 2
            if args.fail_on_warn and report['status'] == 'expiring_soon':
                return 1
            return 0

        if args.command == 'stage-renewal':
            summary = stage_renewal_file(
                args.source,
                args.output,
                valid_from=args.valid_from,
                valid_through=args.valid_through,
                new_policy_id=args.new_policy_id,
                review_reference=args.review_reference,
                rdf_review_reference=args.rdf_review_reference,
            )
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({'error': str(exc)}), file=sys.stderr)
        return 1
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
