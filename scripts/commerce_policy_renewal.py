#!/usr/bin/env python3
"""Read-only policy validity audit and safe staged renewal tooling for commerce configs.

Subcommands:
- `audit`: Audits active effective-dated policy windows across admission/worker,
  checkout verification, and ERPNext site configuration files, verifies
  cross-participant alignment (policy IDs, windows, canonical SHA-256 digests,
  routine `tax_policy_id`, and optional WordPress checkout policy digest), and
  checks optional ERP item geographic/tax review expiries. Fails closed (exit 2,
  status="failed") on expired policies, future-effective-only policies
  (`not_yet_effective`), missing expected sections, cross-participant drift,
  WordPress digest mismatch, or expired ERP item reviews. Never leaks ERP
  secrets from `site_config.json`.
- `stage-renewal`: Writes a separate `0600` reviewed renewal candidate with
  explicit distinct policy identities (`--new-tax-policy-id`,
  `--new-routine-policy-id`, optional `--new-guided-policy-id`), automatic
  active-to-history retention with digest provenance, and explicit per-scope
  review authorization (no indiscriminate recursive validity rewriting). Never
  overwrites source files in-place, never reuses any active or historical
  policy ID, never auto-extends `retail_delivery_fee` or `no_collection` or
  unreviewed nested determinations, and never enables disabled writers.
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
SHA256_HEX_RE = re.compile(r'^[a-f0-9]{64}$')
WRITER_FLAGS = (
    'automation_enabled',
    'automatic_capture',
    'publication_enabled',
    'shipment_delivery_enabled',
    'operator_admission_enabled',
    'commerce_order_integration_enabled',
    'enabled',
)
TAX_POLICY_KEYS = ('channel_tax_policy', 'commerce_channel_tax_policy')
ROUTINE_POLICY_KEYS = ('routine_order_policy', 'commerce_routine_order')
HISTORY_MAP = {
    'channel_tax_policy': 'channel_tax_policy_history',
    'commerce_channel_tax_policy': 'commerce_channel_tax_policy_history',
    'routine_order_policy': 'routine_order_policy_history',
    'commerce_routine_order': 'commerce_routine_order_history',
}


def _parse_iso_date(value: str, label: str) -> date:
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value.strip()):
        raise ValueError(f'{label} must be an ISO YYYY-MM-DD date')
    return date.fromisoformat(value.strip())


def _try_parse_iso_date(value):
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value.strip()):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _clean_optional_text(value, label: str):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label} must be a non-empty string when supplied')
    return value.strip()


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
        os.link(tmp, path)  # Atomic create-only publication, including against symlinks.
    finally:
        Path(tmp).unlink(missing_ok=True)


def _is_history_key(key: str) -> bool:
    return isinstance(key, str) and key.endswith('_history')


def _evaluate_window(valid_from_raw, valid_through_raw, as_of: date, warn_days: int):
    if valid_through_raw is None:  # Standing: in force until revoked or superseded.
        start = _try_parse_iso_date(valid_from_raw)
        if start is None:
            return None, None, None, 'invalid', False, True
        if start > as_of:
            return start, None, None, 'not_yet_effective', False, False
        return start, None, None, 'ok', True, False
    try:
        start = _parse_iso_date(valid_from_raw, 'valid_from')
        stop = _parse_iso_date(valid_through_raw, 'valid_through')
    except ValueError:
        return None, None, None, 'invalid', False, True
    if start > stop:
        return start, stop, (stop - as_of).days, 'invalid', False, True
    days_remaining = (stop - as_of).days
    if stop < as_of:
        return start, stop, days_remaining, 'expired', False, False
    if start > as_of:
        return start, stop, days_remaining, 'not_yet_effective', False, False
    if days_remaining <= warn_days:
        return start, stop, days_remaining, 'expiring_soon', True, False
    return start, stop, days_remaining, 'ok', True, False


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
    failures: list,
    warnings: list,
) -> None:
    if not isinstance(node, dict):
        return

    node_enabled = node.get('enabled')
    active = parent_active and (node_enabled is not False)

    current_window = enclosing_window
    if active and node.get('review_due') is not None:
        due = _try_parse_iso_date(node['review_due'])
        if due is None or (due - as_of).days <= warn_days:
            warnings.append({
                'code': 'review_due', 'path': path_prefix,
                'message': f"Administrative review at {path_prefix} is due {node['review_due']}. Checkout is not affected.",
            })
    if active and isinstance(node.get('rates'), dict) and node['rates']:
        percents = sorted({str(r.get('rate_percent')) for r in node['rates'].values() if isinstance(r, dict)})
        warnings.append({
            'code': 'static_rate_review', 'path': path_prefix,
            'message': (f"{path_prefix} charges fixed rates ({', '.join(percents)} percent) that do not follow "
                        f"Colorado GIS. Compare them with the current published rates."),
        })
    has_dates = 'valid_from' in node or 'valid_through' in node
    if has_dates:
        start, stop, days_remaining, status, effective_on_as_of, invalid = _evaluate_window(
            node.get('valid_from'), node.get('valid_through'), as_of, warn_days
        )
        entry = {
            'path': path_prefix,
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
                'valid_through': rdf.get('valid_through'),
            }
        policies.append(entry)
        current_window = (start, stop, days_remaining, status)

        if active:
            if invalid:
                failures.append({
                    'code': 'invalid_validity_window',
                    'path': entry['path'],
                    'message': (
                        f"Active policy window at {entry['path']} has missing or invalid "
                        f"valid_from/valid_through dates."
                    ),
                })
            elif status == 'expired':
                failures.append({
                    'code': 'policy_expired',
                    'path': entry['path'],
                    'message': (
                        f"Active policy window at {entry['path']} expired on {stop.isoformat()} "
                        f"({days_remaining} days as of {as_of.isoformat()})."
                    ),
                })
            elif status == 'not_yet_effective':
                failures.append({
                    'code': 'policy_not_yet_effective',
                    'path': entry['path'],
                    'message': (
                        f"Active policy window at {entry['path']} is future-effective only "
                        f"(valid_from={start.isoformat()} > as_of={as_of.isoformat()})."
                    ),
                })

            if not invalid and stop is not None:
                if stop.month == 12 and stop.day == 31 and status in ('expiring_soon', 'expired'):
                    next_year = stop.year + 1
                    warnings.append({
                        'code': 'year_boundary_policy_renewal',
                        'path': entry['path'],
                        'message': (
                            f"Active policy window at {entry['path']} expires on {stop.isoformat()} "
                            f"({days_remaining} days remaining as of {as_of.isoformat()}); "
                            f"renew and align worker, checkout, ERP, and WordPress policies before {next_year}-01-01."
                        ),
                    })

    if isinstance(node.get('retail_delivery_fee'), dict):
        rdf = node['retail_delivery_fee']
        rdf_path = f'{path_prefix}.retail_delivery_fee'
        disposition = rdf.get('disposition')
        review_ref = rdf.get('review_reference')
        win_start, win_stop, win_days, win_status = current_window or (None, None, None, None)

        rdf_status = win_status or 'unknown'
        rdf_stop = win_stop
        rdf_days = win_days
        if 'valid_through' in rdf and rdf['valid_through'] is not None:
            parsed_rdf_stop = _try_parse_iso_date(rdf['valid_through'])
            if parsed_rdf_stop is None:
                rdf_status = 'invalid'
                rdf_stop = None
                rdf_days = None
                if active:
                    failures.append({
                        'code': 'invalid_rdf_validity_window',
                        'path': rdf_path,
                        'message': f"Retail Delivery Fee at {rdf_path} has an invalid valid_through date.",
                    })
            else:
                rdf_stop = parsed_rdf_stop
                rdf_days = (rdf_stop - as_of).days
                if win_start is not None and win_start > rdf_stop:
                    rdf_status = 'invalid'
                    if active:
                        failures.append({
                            'code': 'invalid_rdf_validity_window',
                            'path': rdf_path,
                            'message': (
                                f"Retail Delivery Fee at {rdf_path} valid_through ({rdf_stop.isoformat()}) "
                                f"precedes valid_from ({win_start.isoformat()})."
                            ),
                        })
                elif rdf_stop < as_of:
                    rdf_status = 'expired'
                    if active:
                        failures.append({
                            'code': 'rdf_expired',
                            'path': rdf_path,
                            'message': (
                                f"Retail Delivery Fee determination at {rdf_path} expired on {rdf_stop.isoformat()}."
                            ),
                        })
                elif win_start is not None and win_start > as_of:
                    rdf_status = 'not_yet_effective'
                elif rdf_days <= warn_days:
                    rdf_status = 'expiring_soon'
                else:
                    rdf_status = 'ok'

        reassessment_required = False
        sales_year = rdf.get('prior_year_sales_year')
        if active and disposition == 'not_due' and win_stop is None and (
                type(sales_year) is not int or sales_year < as_of.year - 1):
            reassessment_required = True
            warnings.append({
                'code': 'rdf_prior_year_confirmation_due', 'path': rdf_path,
                'message': (f"Confirm that {as_of.year - 1} Colorado retail sales were $500,000 or less, or revoke the "
                            f"Retail Delivery Fee exemption at {rdf_path}."),
            })
        if disposition == 'not_due':
            if rdf_stop is not None and (
                (rdf_stop.month == 12 and rdf_stop.day == 31 and rdf_status in ('expiring_soon', 'expired'))
                or (win_start is not None and win_start.year != rdf_stop.year)
            ):
                reassessment_required = True
                if active:
                    if win_start is not None and win_start.year != rdf_stop.year:
                        warnings.append({
                            'code': 'year_boundary_rdf_reassessment',
                            'path': rdf_path,
                            'message': (
                                f"Colorado Retail Delivery Fee (RDF) 'not_due' exemption at {rdf_path} "
                                f"spans calendar years ({win_start.isoformat()} to {rdf_stop.isoformat()}); "
                                f"{win_start.year} calendar-year close reconciliation is required before approving {rdf_stop.year}."
                            ),
                        })
                    else:
                        next_year = rdf_stop.year + 1
                        warnings.append({
                            'code': 'year_boundary_rdf_reassessment',
                            'path': rdf_path,
                            'message': (
                                f"{rdf_stop.year} Colorado Retail Delivery Fee (RDF) 'not_due' exemption at {rdf_path} "
                                f"expires on {rdf_stop.isoformat()} and requires {rdf_stop.year} close reconciliation "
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
            'valid_through': rdf_stop.isoformat() if rdf_stop else None,
            'days_remaining': rdf_days,
            'status': rdf_status,
            'year_boundary_reassessment_required': reassessment_required,
        })

    for key in sorted(node):
        if key == 'retail_delivery_fee' or _is_history_key(key):
            continue
        value = node[key]
        if isinstance(value, dict):
            _audit_tree(
                value,
                path_prefix=f'{path_prefix}.{key}',
                as_of=as_of,
                warn_days=warn_days,
                parent_active=active,
                enclosing_window=current_window,
                policies=policies,
                rdf_entries=rdf_entries,
                failures=failures,
                warnings=warnings,
            )


def _audit_item_reviews(item_reviews, *, as_of: date, warn_days: int, failures: list, warnings: list) -> list:
    if item_reviews is None:
        return []
    if isinstance(item_reviews, dict):
        if isinstance(item_reviews.get('reviews'), list):
            rows = item_reviews['reviews']
        elif isinstance(item_reviews.get('items'), list):
            rows = item_reviews['items']
        else:
            raise ValueError('ERP item reviews JSON must be a list or an object containing a reviews/items list')
    elif isinstance(item_reviews, list):
        rows = item_reviews
    else:
        raise ValueError('ERP item reviews JSON must be a list of item review entries')

    audited = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f'ERP item review entry at index {idx} must be an object')
        item_name = str(row.get('item') or row.get('item_code') or f'item[{idx}]')
        review_type = str(row.get('review_type') or row.get('type') or 'item_review')
        active = row.get('active', row.get('enabled', True)) is not False
        raw_status = row.get('status')
        raw_from = row.get('effective_from') if 'effective_from' in row else row.get('valid_from')
        raw_expires = (
            row.get('review_expires')
            if 'review_expires' in row
            else row.get('valid_through')
            if 'valid_through' in row
            else row.get('expires_on')
        )
        ref = row.get('review_reference') if 'review_reference' in row else row.get('reference')
        path = f'erp_item_reviews.{item_name}.{review_type}'

        start = None
        stop = None
        days_remaining = None
        status = 'ok'

        if raw_from is not None:
            start = _try_parse_iso_date(raw_from)
            if start is None:
                status = 'invalid'
                if active:
                    failures.append({
                        'code': 'erp_item_review_invalid',
                        'path': path,
                        'message': f"ERP item review for {item_name} ({review_type}) has invalid effective_from date.",
                    })

        if raw_expires is not None:
            stop = _try_parse_iso_date(raw_expires)
            if stop is None:
                status = 'invalid'
                if active:
                    failures.append({
                        'code': 'erp_item_review_invalid',
                        'path': path,
                        'message': f"ERP item review for {item_name} ({review_type}) has invalid review expiry date.",
                    })

        if status != 'invalid':
            if start is not None and stop is not None and start > stop:
                status = 'invalid'
                if active:
                    failures.append({
                        'code': 'erp_item_review_invalid',
                        'path': path,
                        'message': (
                            f"ERP item review for {item_name} ({review_type}) effective_from "
                            f"({start.isoformat()}) exceeds review expiry ({stop.isoformat()})."
                        ),
                    })
            elif raw_status in ('review_expired', 'expired'):
                status = 'expired'
                if stop is not None:
                    days_remaining = (stop - as_of).days
                if active:
                    failures.append({
                        'code': 'erp_item_review_expired',
                        'path': path,
                        'message': f"ERP item review for {item_name} ({review_type}) is marked {raw_status!r}.",
                    })
            elif raw_status == 'review_required':
                status = 'review_required'
                if active:
                    failures.append({
                        'code': 'erp_item_review_required',
                        'path': path,
                        'message': f"ERP item review for {item_name} ({review_type}) is missing/review_required.",
                    })
            elif stop is not None and stop < as_of:
                days_remaining = (stop - as_of).days
                status = 'expired'
                if active:
                    failures.append({
                        'code': 'erp_item_review_expired',
                        'path': path,
                        'message': (
                            f"ERP item review for {item_name} ({review_type}) expired on {stop.isoformat()} "
                            f"({days_remaining} days as of {as_of.isoformat()})."
                        ),
                    })
            elif start is not None and start > as_of:
                if stop is not None:
                    days_remaining = (stop - as_of).days
                status = 'not_yet_effective'
                if active:
                    failures.append({
                        'code': 'erp_item_review_not_yet_effective',
                        'path': path,
                        'message': (
                            f"ERP item review for {item_name} ({review_type}) is not yet effective "
                            f"(effective_from={start.isoformat()} > as_of={as_of.isoformat()})."
                        ),
                    })
            elif stop is not None:
                days_remaining = (stop - as_of).days
                if days_remaining <= warn_days:
                    status = 'expiring_soon'
                    if active:
                        warnings.append({
                            'code': 'erp_item_review_expiring_soon',
                            'path': path,
                            'message': (
                                f"ERP item review for {item_name} ({review_type}) expires on {stop.isoformat()} "
                                f"({days_remaining} days remaining as of {as_of.isoformat()})."
                            ),
                        })
                else:
                    status = 'ok'

        audited.append({
            'item': item_name,
            'review_type': review_type,
            'path': path,
            'active': active,
            'effective_from': raw_from,
            'review_expires': raw_expires,
            'days_remaining': days_remaining,
            'status': status,
            'review_reference': ref,
        })
    return audited


def audit_configs(
    config: dict,
    *,
    checkout_config: dict = None,
    erp_site_config: dict = None,
    wp_policy_digest: str = None,
    erp_item_reviews=None,
    as_of: date = None,
    warn_days: int = 30,
    expected_rates=(),
) -> dict:
    """Read-only strict audit across worker, checkout, ERP, WP digest, and ERP item reviews."""
    if not isinstance(config, dict):
        raise ValueError('Configuration JSON must be an object')
    if checkout_config is not None and not isinstance(checkout_config, dict):
        raise ValueError('Checkout configuration JSON must be an object')
    if erp_site_config is not None and not isinstance(erp_site_config, dict):
        raise ValueError('ERP site configuration JSON must be an object')
    if type(warn_days) is not int or warn_days < 0:
        raise ValueError('warn_days must be a non-negative integer')

    ref_date = as_of or datetime.now(timezone.utc).date()
    policies = []
    rdf_entries = []
    failures = []
    warnings = []
    digests = {}

    # 1. Worker / admission config expected sections (only inspect policy subtrees, never secrets).
    worker_tax = config.get('channel_tax_policy')
    worker_routine = config.get('routine_order_policy')
    if not isinstance(worker_tax, dict):
        failures.append({
            'code': 'missing_policy_section',
            'path': 'channel_tax_policy',
            'message': 'Worker configuration is missing required channel_tax_policy section.',
        })
    else:
        digests['worker_channel_tax_policy_sha256'] = _canonical_sha256(worker_tax)
        _audit_tree(
            worker_tax,
            path_prefix='channel_tax_policy',
            as_of=ref_date,
            warn_days=warn_days,
            parent_active=True,
            enclosing_window=None,
            policies=policies,
            rdf_entries=rdf_entries,
            failures=failures,
            warnings=warnings,
        )

    if not isinstance(worker_routine, dict):
        failures.append({
            'code': 'missing_policy_section',
            'path': 'routine_order_policy',
            'message': 'Worker configuration is missing required routine_order_policy section.',
        })
    else:
        _audit_tree(
            worker_routine,
            path_prefix='routine_order_policy',
            as_of=ref_date,
            warn_days=warn_days,
            parent_active=True,
            enclosing_window=None,
            policies=policies,
            rdf_entries=rdf_entries,
            failures=failures,
            warnings=warnings,
        )

    if isinstance(config.get('guided_decisions'), dict):
        _audit_tree(
            config['guided_decisions'],
            path_prefix='guided_decisions',
            as_of=ref_date,
            warn_days=warn_days,
            parent_active=True,
            enclosing_window=None,
            policies=policies,
            rdf_entries=rdf_entries,
            failures=failures,
            warnings=warnings,
        )

    # Internal worker policy consistency checks.
    if isinstance(worker_tax, dict) and isinstance(worker_routine, dict):
        wt_id = worker_tax.get('policy_id')
        wr_id = worker_routine.get('policy_id')
        wr_tax_id = worker_routine.get('tax_policy_id')
        wr_active = worker_routine.get('enabled') is not False
        if wt_id and wr_id and wt_id == wr_id:
            failures.append({
                'code': 'shared_policy_identity',
                'path': 'routine_order_policy',
                'message': (
                    f"Worker channel_tax_policy and routine_order_policy share the same policy_id ({wt_id!r}); "
                    f"channel tax and routine financial policies must use distinct identities."
                ),
            })
        if (wr_active and (wt_id != wr_tax_id or not wr_tax_id)) or (wr_tax_id and wt_id and wt_id != wr_tax_id):
            failures.append({
                'code': 'tax_policy_id_drift',
                'path': 'routine_order_policy',
                'message': (
                    f"Worker routine_order_policy.tax_policy_id ({wr_tax_id!r}) does not match "
                    f"channel_tax_policy.policy_id ({wt_id!r})."
                ),
            })

    # 2. Optional checkout verifier config.
    checkout_tax = None
    if checkout_config is not None:
        checkout_tax = checkout_config.get('channel_tax_policy')
        if not isinstance(checkout_tax, dict):
            failures.append({
                'code': 'missing_policy_section',
                'path': 'checkout_config.channel_tax_policy',
                'message': 'Checkout verifier configuration is missing required channel_tax_policy section.',
            })
        else:
            digests['checkout_channel_tax_policy_sha256'] = _canonical_sha256(checkout_tax)
            _audit_tree(
                checkout_tax,
                path_prefix='checkout_config.channel_tax_policy',
                as_of=ref_date,
                warn_days=warn_days,
                parent_active=True,
                enclosing_window=None,
                policies=policies,
                rdf_entries=rdf_entries,
                failures=failures,
                warnings=warnings,
            )
            if isinstance(worker_tax, dict):
                if worker_tax.get('policy_id') != checkout_tax.get('policy_id'):
                    failures.append({
                        'code': 'checkout_policy_id_drift',
                        'path': 'checkout_config.channel_tax_policy',
                        'message': (
                            f"Worker channel_tax_policy.policy_id ({worker_tax.get('policy_id')!r}) differs from "
                            f"checkout channel_tax_policy.policy_id ({checkout_tax.get('policy_id')!r})."
                        ),
                    })
                if (
                    worker_tax.get('valid_from') != checkout_tax.get('valid_from')
                    or worker_tax.get('valid_through') != checkout_tax.get('valid_through')
                ):
                    failures.append({
                        'code': 'checkout_policy_window_drift',
                        'path': 'checkout_config.channel_tax_policy',
                        'message': (
                            f"Worker channel_tax_policy window ({worker_tax.get('valid_from')}..{worker_tax.get('valid_through')}) "
                            f"differs from checkout channel_tax_policy window "
                            f"({checkout_tax.get('valid_from')}..{checkout_tax.get('valid_through')})."
                        ),
                    })
                if digests['worker_channel_tax_policy_sha256'] != digests['checkout_channel_tax_policy_sha256']:
                    failures.append({
                        'code': 'checkout_policy_digest_drift',
                        'path': 'checkout_config.channel_tax_policy',
                        'message': (
                            f"Worker channel_tax_policy SHA-256 ({digests['worker_channel_tax_policy_sha256']}) differs from "
                            f"checkout channel_tax_policy SHA-256 ({digests['checkout_channel_tax_policy_sha256']})."
                        ),
                    })

    # 3. Optional ERPNext site_config.json (strictly inspect only commerce policy sections, never secrets).
    erp_tax = None
    erp_routine = None
    if erp_site_config is not None:
        erp_tax = erp_site_config.get('commerce_channel_tax_policy')
        erp_routine = erp_site_config.get('commerce_routine_order')
        if not isinstance(erp_tax, dict):
            failures.append({
                'code': 'missing_policy_section',
                'path': 'erp_site_config.commerce_channel_tax_policy',
                'message': 'ERP site configuration is missing required commerce_channel_tax_policy section.',
            })
        else:
            digests['erp_channel_tax_policy_sha256'] = _canonical_sha256(erp_tax)
            _audit_tree(
                erp_tax,
                path_prefix='erp_site_config.commerce_channel_tax_policy',
                as_of=ref_date,
                warn_days=warn_days,
                parent_active=True,
                enclosing_window=None,
                policies=policies,
                rdf_entries=rdf_entries,
                failures=failures,
                warnings=warnings,
            )

        if not isinstance(erp_routine, dict):
            failures.append({
                'code': 'missing_policy_section',
                'path': 'erp_site_config.commerce_routine_order',
                'message': 'ERP site configuration is missing required commerce_routine_order section.',
            })
        else:
            _audit_tree(
                erp_routine,
                path_prefix='erp_site_config.commerce_routine_order',
                as_of=ref_date,
                warn_days=warn_days,
                parent_active=True,
                enclosing_window=None,
                policies=policies,
                rdf_entries=rdf_entries,
                failures=failures,
                warnings=warnings,
            )

        if isinstance(erp_tax, dict) and isinstance(erp_routine, dict):
            et_id = erp_tax.get('policy_id')
            er_id = erp_routine.get('policy_id')
            er_tax_id = erp_routine.get('tax_policy_id')
            er_active = erp_routine.get('enabled') is not False
            if et_id and er_id and et_id == er_id:
                failures.append({
                    'code': 'shared_policy_identity',
                    'path': 'erp_site_config.commerce_routine_order',
                    'message': (
                        f"ERP commerce_channel_tax_policy and commerce_routine_order share the same policy_id ({et_id!r})."
                    ),
                })
            if (er_active and (et_id != er_tax_id or not er_tax_id)) or (er_tax_id and et_id and et_id != er_tax_id):
                failures.append({
                    'code': 'erp_tax_policy_id_drift',
                    'path': 'erp_site_config.commerce_routine_order',
                    'message': (
                        f"ERP commerce_routine_order.tax_policy_id ({er_tax_id!r}) differs from "
                        f"ERP commerce_channel_tax_policy.policy_id ({et_id!r})."
                    ),
                })

        if isinstance(worker_tax, dict) and isinstance(erp_tax, dict):
            if worker_tax.get('policy_id') != erp_tax.get('policy_id'):
                failures.append({
                    'code': 'erp_tax_policy_id_drift',
                    'path': 'erp_site_config.commerce_channel_tax_policy',
                    'message': (
                        f"Worker channel_tax_policy.policy_id ({worker_tax.get('policy_id')!r}) differs from "
                        f"ERP commerce_channel_tax_policy.policy_id ({erp_tax.get('policy_id')!r})."
                    ),
                })
            if (
                worker_tax.get('valid_from') != erp_tax.get('valid_from')
                or worker_tax.get('valid_through') != erp_tax.get('valid_through')
            ):
                failures.append({
                    'code': 'erp_tax_policy_window_drift',
                    'path': 'erp_site_config.commerce_channel_tax_policy',
                    'message': (
                        f"Worker channel_tax_policy window ({worker_tax.get('valid_from')}..{worker_tax.get('valid_through')}) "
                        f"differs from ERP commerce_channel_tax_policy window "
                        f"({erp_tax.get('valid_from')}..{erp_tax.get('valid_through')})."
                    ),
                })
            if digests['worker_channel_tax_policy_sha256'] != digests['erp_channel_tax_policy_sha256']:
                failures.append({
                    'code': 'erp_tax_policy_digest_drift',
                    'path': 'erp_site_config.commerce_channel_tax_policy',
                    'message': (
                        f"Worker channel_tax_policy SHA-256 ({digests['worker_channel_tax_policy_sha256']}) differs from "
                        f"ERP commerce_channel_tax_policy SHA-256 ({digests['erp_channel_tax_policy_sha256']})."
                    ),
                })

        if isinstance(worker_routine, dict) and isinstance(erp_routine, dict):
            if worker_routine.get('policy_id') != erp_routine.get('policy_id'):
                failures.append({
                    'code': 'erp_routine_policy_id_drift',
                    'path': 'erp_site_config.commerce_routine_order',
                    'message': (
                        f"Worker routine_order_policy.policy_id ({worker_routine.get('policy_id')!r}) differs from "
                        f"ERP commerce_routine_order.policy_id ({erp_routine.get('policy_id')!r})."
                    ),
                })
            if (
                worker_routine.get('valid_from') != erp_routine.get('valid_from')
                or worker_routine.get('valid_through') != erp_routine.get('valid_through')
            ):
                failures.append({
                    'code': 'erp_routine_policy_window_drift',
                    'path': 'erp_site_config.commerce_routine_order',
                    'message': (
                        f"Worker routine_order_policy window ({worker_routine.get('valid_from')}..{worker_routine.get('valid_through')}) "
                        f"differs from ERP commerce_routine_order window "
                        f"({erp_routine.get('valid_from')}..{erp_routine.get('valid_through')})."
                    ),
                })
            if worker_routine.get('tax_policy_id') != erp_routine.get('tax_policy_id'):
                failures.append({
                    'code': 'erp_routine_tax_policy_id_drift',
                    'path': 'erp_site_config.commerce_routine_order',
                    'message': (
                        f"Worker routine_order_policy.tax_policy_id ({worker_routine.get('tax_policy_id')!r}) differs from "
                        f"ERP commerce_routine_order.tax_policy_id ({erp_routine.get('tax_policy_id')!r})."
                    ),
                })

    # 4. Optional WordPress checkout policy SHA-256 digest verification.
    if wp_policy_digest is not None:
        wp_clean = wp_policy_digest.strip().lower() if isinstance(wp_policy_digest, str) else ''
        digests['wp_policy_digest'] = wp_clean
        if not SHA256_HEX_RE.fullmatch(wp_clean):
            failures.append({
                'code': 'invalid_wp_policy_digest',
                'path': 'wordpress.policy_sha256',
                'message': 'WordPress --wp-policy-digest must be a 64-character lowercase hexadecimal SHA-256 digest.',
            })
        else:
            if 'worker_channel_tax_policy_sha256' in digests and wp_clean != digests['worker_channel_tax_policy_sha256']:
                failures.append({
                    'code': 'wp_policy_digest_drift',
                    'path': 'wordpress.policy_sha256',
                    'message': (
                        f"WordPress checkout policy digest ({wp_clean}) differs from worker "
                        f"channel_tax_policy SHA-256 ({digests['worker_channel_tax_policy_sha256']})."
                    ),
                })
            if 'checkout_channel_tax_policy_sha256' in digests and wp_clean != digests['checkout_channel_tax_policy_sha256']:
                failures.append({
                    'code': 'wp_checkout_policy_digest_drift',
                    'path': 'wordpress.policy_sha256',
                    'message': (
                        f"WordPress checkout policy digest ({wp_clean}) differs from checkout verifier "
                        f"channel_tax_policy SHA-256 ({digests['checkout_channel_tax_policy_sha256']})."
                    ),
                })
            if 'erp_channel_tax_policy_sha256' in digests and wp_clean != digests['erp_channel_tax_policy_sha256']:
                failures.append({
                    'code': 'wp_erp_policy_digest_drift',
                    'path': 'wordpress.policy_sha256',
                    'message': (
                        f"WordPress checkout policy digest ({wp_clean}) differs from ERP "
                        f"commerce_channel_tax_policy SHA-256 ({digests['erp_channel_tax_policy_sha256']})."
                    ),
                })

    # 5. Optional ERP item geographic & tax review expiries.
    audited_item_reviews = _audit_item_reviews(
        erp_item_reviews, as_of=ref_date, warn_days=warn_days, failures=failures, warnings=warnings
    )

    # 6. Validate dynamic Colorado jurisdiction policy (if enabled) or static upcoming rate registration.
    co_gis_cfg = ((config.get('channel_tax_policy') or {}).get('co_gis') or {})
    dyn_cfg = co_gis_cfg.get('dynamic_jurisdictions') if isinstance(co_gis_cfg, dict) else None
    dyn_active = isinstance(dyn_cfg, dict) and dyn_cfg.get('enabled') is True
    if dyn_active:
        if co_gis_cfg.get('approved_jurisdiction_sets') is not None:
            failures.append({
                'code': 'dynamic_co_legacy_cohort_conflict',
                'path': 'channel_tax_policy.co_gis.approved_jurisdiction_sets',
                'message': 'Active dynamic Colorado policy retains the legacy exact jurisdiction cohort; migrate the policy before activation.',
            })
        erp_app_root = str(Path(__file__).resolve().parents[1] / 'erpnext' / 'apps' / 'rootedops_commerce')
        if erp_app_root not in sys.path:
            sys.path.insert(0, erp_app_root)
        from rootedops_commerce.co_gis_policy import ColoradoGISPolicyError, validate_dynamic_config
        try:
            validate_dynamic_config(dyn_cfg, ref_date.isoformat())
        except ColoradoGISPolicyError as err:
            failures.append({
                'code': err.reason,
                'path': 'channel_tax_policy.co_gis.dynamic_jurisdictions',
                'message': str(err),
            })
        reg = dyn_cfg.get('administration_registry')
        if isinstance(reg, dict):
            if (not dyn_cfg.get('require_authoritative_registry')
                    and (reg.get('default_by_level') or {}).get('municipal') == 'state_administered'):
                warnings.append({
                    'code': 'co_gis_registry_unsealed_warning',
                    'path': 'channel_tax_policy.co_gis.dynamic_jurisdictions',
                    'message': (
                        'dynamic_jurisdictions sets default_by_level.municipal=state_administered without '
                        'require_authoritative_registry=true; prefer decoupled administration_metadata '
                        '(upstream_or_cache) so unrecognized municipalities fail closed.'
                    ),
                })
            reg_stop = _try_parse_iso_date(reg.get('valid_through'))
            if reg_stop is not None and 0 <= (reg_stop - ref_date).days <= warn_days:
                warnings.append({
                    'code': 'co_gis_registry_expiring_soon',
                    'path': 'channel_tax_policy.co_gis.dynamic_jurisdictions.administration_registry',
                    'message': (
                        f"Colorado administration metadata expires on {reg_stop.isoformat()} "
                        f"({(reg_stop - ref_date).days} days remaining as of {ref_date.isoformat()})."
                    ),
                })
    else:
        for expected in expected_rates:
            name, _, rate = expected.partition('=')
            authorities = (co_gis_cfg.get('authorities') or {}) if isinstance(co_gis_cfg, dict) else {}
            matched = {key: row for key, row in authorities.items() if name.lower() in str(row.get('name', '')).lower()}
            missing = [key for key, row in matched.items()
                       if rate not in ((row.get('tax_types') or {}).get('Sales') or {}).get('rate_ids', {})]
            if not name or not rate or not matched or missing:
                failures.append({
                    'code': 'upcoming_rate_unregistered', 'path': 'channel_tax_policy.co_gis.authorities',
                    'message': (f"No reviewed Woo rate ID for {name!r} at {rate}: "
                                f"{', '.join(missing) or 'no matching authority'}."),
                })

    active_policies = [p for p in policies if p['active']]
    active_rdfs = [r for r in rdf_entries if r['active']]
    active_items = [r for r in audited_item_reviews if r['active']]

    expired_count = (
        sum(1 for p in active_policies if p['status'] == 'expired')
        + sum(1 for r in active_items if r['status'] == 'expired')
        + sum(
            1 for r in active_rdfs
            if r['status'] == 'expired' and r['valid_through'] is not None
            and any(p['path'] == r['path'].rsplit('.retail_delivery_fee', 1)[0] and p['valid_through'] != r['valid_through'] for p in active_policies)
        )
    )
    not_yet_effective_count = (
        sum(1 for p in active_policies if p['status'] == 'not_yet_effective')
        + sum(1 for r in active_items if r['status'] == 'not_yet_effective')
    )
    expiring_soon_count = (
        sum(1 for p in active_policies if p['status'] == 'expiring_soon')
        + sum(1 for r in active_items if r['status'] == 'expiring_soon')
        + sum(
            1 for r in active_rdfs
            if r['status'] == 'expiring_soon' and r['valid_through'] is not None
            and any(p['path'] == r['path'].rsplit('.retail_delivery_fee', 1)[0] and p['valid_through'] != r['valid_through'] for p in active_policies)
        )
    )
    ok_count = sum(1 for p in active_policies if p['status'] == 'ok')

    numeric_days = [p['days_remaining'] for p in active_policies if p['days_remaining'] is not None]
    numeric_days.extend(r['days_remaining'] for r in active_items if r['days_remaining'] is not None)
    numeric_days.extend(r['days_remaining'] for r in active_rdfs if r['days_remaining'] is not None)
    min_days = min(numeric_days) if numeric_days else None

    if failures:
        overall_status = 'failed'
    elif expiring_soon_count > 0:
        overall_status = 'expiring_soon'
    else:
        overall_status = 'ok'

    return {
        'as_of': ref_date.isoformat(),
        'warn_days': warn_days,
        'status': overall_status,
        'days_remaining': min_days,
        'min_days_remaining': min_days,
        'active_policy_count': len(active_policies),
        'expired_count': expired_count,
        'not_yet_effective_count': not_yet_effective_count,
        'expiring_soon_count': expiring_soon_count,
        'ok_count': ok_count,
        'failure_count': len(failures),
        'policy_digests': digests,
        'policies': policies,
        'retail_delivery_fees': rdf_entries,
        'erp_item_reviews': audited_item_reviews,
        'failures': failures,
        'warnings': warnings,
    }


def _collect_all_policy_ids(node, found: set = None) -> set:
    """Collect ALL policy IDs across active sections AND every *_history dictionary."""
    if found is None:
        found = set()
    if isinstance(node, dict):
        for field in ('policy_id', 'tax_policy_id'):
            val = node.get(field)
            if isinstance(val, str) and val.strip():
                found.add(val.strip())
        for key, value in node.items():
            if _is_history_key(key) and isinstance(value, dict):
                for hist_key, hist_val in value.items():
                    if isinstance(hist_key, str) and hist_key.strip():
                        found.add(hist_key.strip())
                    _collect_all_policy_ids(hist_val, found)
            elif isinstance(value, (dict, list)):
                _collect_all_policy_ids(value, found)
    elif isinstance(node, list):
        for item in node:
            _collect_all_policy_ids(item, found)
    return found


def _archive_active_policy(candidate: dict, section_key: str) -> dict:
    """Archive a deep copy of the prior active policy into its *_history dict without overwriting."""
    prior = candidate[section_key]
    history_key = HISTORY_MAP[section_key]
    prior_digest = _canonical_sha256(prior)

    history = candidate.get(history_key)
    if history is None:
        history = {}
        candidate[history_key] = history
    elif not isinstance(history, dict):
        raise ValueError(f'Existing {history_key} must be a JSON object')

    if section_key in TAX_POLICY_KEYS:
        # Runtime verifiers (checkout_tax.policy_for_paid_order and tax_contract.channel_policy_for_quote)
        # look up retained channel tax policies by canonical SHA-256 digest and verify policy_digest(entry) == key.
        entry_key = prior_digest
        archived_entry = deepcopy(prior)
    else:
        # ERP routine_order.policy_for looks up commerce_routine_order_history by policy_id.
        raw_id = prior.get('policy_id')
        entry_key = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else prior_digest
        archived_entry = deepcopy(prior)
        archived_entry['policy_sha256'] = prior_digest

    if entry_key in history:
        if history[entry_key] != archived_entry:
            raise ValueError(
                f"Refusing to overwrite pre-existing history entry {history_key}[{entry_key!r}]"
            )
    else:
        history[entry_key] = archived_entry

    return {
        'section': section_key,
        'history_section': history_key,
        'history_entry_key': entry_key,
        'policy_id': prior.get('policy_id'),
        'valid_from': prior.get('valid_from'),
        'valid_through': prior.get('valid_through'),
        'review_reference': prior.get('review_reference'),
        'policy_sha256': prior_digest,
    }


def _collect_remaining_unreviewed(
    node, *, path_prefix: str, target_start: date, target_stop: date, updated_paths_set: set, out: list
) -> None:
    """Detect any remaining unreviewed active effective-dated node outside the new window."""
    if not isinstance(node, dict):
        return
    if node.get('enabled') is False:
        return
    if ('valid_from' in node or 'valid_through' in node) and path_prefix not in updated_paths_set:
        start = _try_parse_iso_date(node.get('valid_from'))
        stop = _try_parse_iso_date(node.get('valid_through'))
        if start is None or stop is None or start > stop or start > target_start or stop < target_stop:
            out.append(f'{path_prefix} (unreviewed active effective-dated scope)')
    for key in sorted(node):
        if _is_history_key(key) or key == 'retail_delivery_fee':
            continue
        val = node[key]
        if isinstance(val, dict):
            _collect_remaining_unreviewed(
                val,
                path_prefix=f'{path_prefix}.{key}',
                target_start=target_start,
                target_stop=target_stop,
                updated_paths_set=updated_paths_set,
                out=out,
            )


def build_staged_renewal(
    source_data: dict,
    *,
    new_tax_policy_id: str = None,
    tax_valid_from: str = None,
    tax_valid_through: str = None,
    tax_review_reference: str = None,
    new_routine_policy_id: str = None,
    routine_valid_from: str = None,
    routine_valid_through: str = None,
    routine_review_reference: str = None,
    new_guided_policy_id: str = None,
    guided_valid_from: str = None,
    guided_valid_through: str = None,
    guided_review_reference: str = None,
    rdf_review_reference: str = None,
    rdf_valid_through: str = None,
    no_collection_review_reference: str = None,
    no_collection_valid_through: str = None,
    destination_review_reference: str = None,
    destination_valid_through: str = None,
    pickup_review_reference: str = None,
    pickup_valid_through: str = None,
    co_gis_review_reference: str = None,
    co_gis_valid_through: str = None,
    zero_consideration_review_reference: str = None,
    zero_consideration_valid_through: str = None,
) -> tuple:
    """Validate and construct a renewed policy candidate with explicit per-scope authority."""
    if not isinstance(source_data, dict):
        raise ValueError('Source configuration JSON must be an object')

    tax_id_clean = _clean_optional_text(new_tax_policy_id, '--new-tax-policy-id')
    routine_id_clean = _clean_optional_text(new_routine_policy_id, '--new-routine-policy-id')
    guided_id_clean = _clean_optional_text(new_guided_policy_id, '--new-guided-policy-id')

    tax_ref_clean = _clean_optional_text(tax_review_reference, '--tax-review-reference')
    routine_ref_clean = _clean_optional_text(routine_review_reference, '--routine-review-reference')
    guided_ref_clean = _clean_optional_text(guided_review_reference, '--guided-review-reference')
    rdf_ref_clean = _clean_optional_text(rdf_review_reference, '--rdf-review-reference')
    no_coll_ref_clean = _clean_optional_text(no_collection_review_reference, '--no-collection-review-reference')
    dest_ref_clean = _clean_optional_text(destination_review_reference, '--destination-review-reference')
    pickup_ref_clean = _clean_optional_text(pickup_review_reference, '--pickup-review-reference')
    co_gis_ref_clean = _clean_optional_text(co_gis_review_reference, '--co-gis-review-reference')
    zero_ref_clean = _clean_optional_text(zero_consideration_review_reference, '--zero-consideration-review-reference')

    tax_start = _parse_iso_date(tax_valid_from, '--tax-valid-from') if tax_valid_from is not None else None
    tax_stop = _parse_iso_date(tax_valid_through, '--tax-valid-through') if tax_valid_through is not None else None
    routine_start = _parse_iso_date(routine_valid_from, '--routine-valid-from') if routine_valid_from is not None else None
    routine_stop = _parse_iso_date(routine_valid_through, '--routine-valid-through') if routine_valid_through is not None else None
    guided_start = _parse_iso_date(guided_valid_from, '--guided-valid-from') if guided_valid_from is not None else None
    guided_stop = _parse_iso_date(guided_valid_through, '--guided-valid-through') if guided_valid_through is not None else None

    rdf_stop = _parse_iso_date(rdf_valid_through, '--rdf-valid-through') if rdf_valid_through is not None else None
    no_coll_stop = _parse_iso_date(no_collection_valid_through, '--no-collection-valid-through') if no_collection_valid_through is not None else None
    dest_stop = _parse_iso_date(destination_valid_through, '--destination-valid-through') if destination_valid_through is not None else None
    pickup_stop = _parse_iso_date(pickup_valid_through, '--pickup-valid-through') if pickup_valid_through is not None else None
    co_gis_stop = _parse_iso_date(co_gis_valid_through, '--co-gis-valid-through') if co_gis_valid_through is not None else None
    zero_stop = _parse_iso_date(zero_consideration_valid_through, '--zero-consideration-valid-through') if zero_consideration_valid_through is not None else None

    # 1. Distinct policy identities check (never share one ID across channel tax and routine financial policies).
    if tax_id_clean and routine_id_clean and tax_id_clean == routine_id_clean:
        raise ValueError(
            'Refusing identical --new-tax-policy-id and --new-routine-policy-id; '
            'channel tax and routine financial policies must use distinct policy IDs'
        )
    if guided_id_clean and guided_id_clean in {tax_id_clean, routine_id_clean}:
        raise ValueError(
            'Refusing --new-guided-policy-id identical to --new-tax-policy-id or --new-routine-policy-id'
        )

    # 2. Collect ALL existing active AND historical policy IDs and reject any reuse.
    existing_ids = _collect_all_policy_ids(source_data)
    for flag_name, proposed_id in (
        ('--new-tax-policy-id', tax_id_clean),
        ('--new-routine-policy-id', routine_id_clean),
        ('--new-guided-policy-id', guided_id_clean),
    ):
        if proposed_id and proposed_id in existing_ids:
            raise ValueError(
                f"Refusing to reuse existing active or historical policy_id {proposed_id!r} for {flag_name}"
            )

    active_tax_keys = [
        k for k in TAX_POLICY_KEYS
        if isinstance(source_data.get(k), dict) and source_data[k].get('enabled') is not False
    ]
    active_routine_keys = [
        k for k in ROUTINE_POLICY_KEYS
        if isinstance(source_data.get(k), dict) and source_data[k].get('enabled') is not False
    ]
    if not active_tax_keys and not active_routine_keys:
        raise ValueError('No active channel tax or routine financial policy sections found to renew')

    if active_tax_keys:
        if not tax_id_clean:
            raise ValueError('--new-tax-policy-id is required when renewing channel tax policy')
        if tax_start is None or tax_stop is None:
            raise ValueError('--tax-valid-from and --tax-valid-through are required when renewing channel tax policy')
        if tax_start > tax_stop:
            raise ValueError('--tax-valid-from must be on or before --tax-valid-through')
        if not tax_ref_clean:
            raise ValueError('--tax-review-reference is required when renewing channel tax policy')

    if active_routine_keys:
        if not routine_id_clean:
            raise ValueError('--new-routine-policy-id is required when renewing routine financial policy')
        if routine_start is None or routine_stop is None:
            raise ValueError('--routine-valid-from and --routine-valid-through are required when renewing routine financial policy')
        if routine_start > routine_stop:
            raise ValueError('--routine-valid-from must be on or before --routine-valid-through')
        if not routine_ref_clean:
            raise ValueError('--routine-review-reference is required when renewing routine financial policy')

    candidate = deepcopy(source_data)
    archived_policies = []
    updated_paths = []
    unreviewed_scopes = []

    # 3. Archive prior active policies into *_history BEFORE mutating active sections.
    for key in active_tax_keys + active_routine_keys:
        archived_policies.append(_archive_active_policy(candidate, key))

    def _handle_rdf(rdf_node: dict, rdf_path: str, existing_rule_stop, target_rule_start: date, target_rule_stop: date) -> None:
        if not isinstance(rdf_node, dict):
            return
        existing_rdf_stop = _try_parse_iso_date(rdf_node.get('valid_through')) or existing_rule_stop
        needs_extension = (
            existing_rdf_stop is None
            or target_rule_stop > existing_rdf_stop
            or rdf_stop is not None
        )
        if not needs_extension:
            return
        if not rdf_ref_clean:
            unreviewed_scopes.append(f'{rdf_path} (requires --rdf-review-reference)')
            return
        effective_rdf_stop = rdf_stop if rdf_stop is not None else target_rule_stop
        if effective_rdf_stop < target_rule_start or effective_rdf_stop > target_rule_stop:
            raise ValueError(
                f'--rdf-valid-through ({effective_rdf_stop.isoformat()}) at {rdf_path} must lie within '
                f'{target_rule_start.isoformat()}..{target_rule_stop.isoformat()}'
            )
        existing_rdf_ref = (rdf_node.get('review_reference') or '').strip()
        if existing_rdf_ref and rdf_ref_clean == existing_rdf_ref and (
            existing_rdf_stop is None or effective_rdf_stop > existing_rdf_stop
        ):
            raise ValueError(
                f"Refusing to reuse prior retail_delivery_fee review_reference {existing_rdf_ref!r} "
                f"at {rdf_path}; supply a new --rdf-review-reference"
            )
        rdf_node['review_reference'] = rdf_ref_clean
        if rdf_stop is not None or 'valid_through' in rdf_node:
            rdf_node['valid_through'] = effective_rdf_stop.isoformat()
        updated_paths.append(rdf_path)

    def _renew_tax_subrule(
        rule_node: dict,
        rule_path: str,
        *,
        scope_kind: str,
        review_ref,
        stop_override,
        flag_name: str,
        parent_start: date,
        parent_stop: date,
    ) -> None:
        if not isinstance(rule_node, dict) or rule_node.get('enabled') is False:
            return
        existing_start = _try_parse_iso_date(rule_node.get('valid_from'))
        existing_stop = _try_parse_iso_date(rule_node.get('valid_through'))
        has_window = 'valid_from' in rule_node or 'valid_through' in rule_node

        if review_ref is not None:
            target_stop = stop_override if stop_override is not None else parent_stop
            if target_stop < parent_start or target_stop > parent_stop:
                raise ValueError(
                    f"Scoped valid_through ({target_stop.isoformat()}) for {rule_path} must lie within "
                    f"parent channel tax window {parent_start.isoformat()}..{parent_stop.isoformat()}"
                )
            if scope_kind == 'no_collection' and existing_stop is not None and target_stop > existing_stop:
                existing_ref = (rule_node.get('review_reference') or '').strip()
                if existing_ref and review_ref == existing_ref:
                    raise ValueError(
                        f"Refusing to reuse prior no_collection review_reference {existing_ref!r} "
                        f"at {rule_path}; supply a new --no-collection-review-reference"
                    )
            if isinstance(rule_node.get('retail_delivery_fee'), dict):
                _handle_rdf(
                    rule_node['retail_delivery_fee'],
                    f'{rule_path}.retail_delivery_fee',
                    existing_stop,
                    parent_start,
                    target_stop,
                )
            rule_node['valid_from'] = parent_start.isoformat()
            rule_node['valid_through'] = target_stop.isoformat()
            rule_node['review_reference'] = review_ref
            updated_paths.append(rule_path)
            return

        # No scope-specific review reference was provided.
        # Fail closed if this active effective-dated scope would remain expired/uncovered under the new window.
        if has_window:
            if (
                existing_start is None
                or existing_stop is None
                or existing_start > existing_stop
                or existing_stop < parent_stop
                or existing_start > parent_start
            ):
                unreviewed_scopes.append(f'{rule_path} (requires {flag_name})')
        if isinstance(rule_node.get('retail_delivery_fee'), dict):
            rdf = rule_node['retail_delivery_fee']
            existing_rdf_stop = _try_parse_iso_date(rdf.get('valid_through')) or existing_stop
            if existing_rdf_stop is None or existing_rdf_stop < parent_stop:
                if not rdf_ref_clean:
                    unreviewed_scopes.append(f'{rule_path}.retail_delivery_fee (requires --rdf-review-reference)')

    # 4. Renew active channel tax policy section(s) ONLY for explicitly authorized scopes.
    for tax_key in active_tax_keys:
        tax = candidate[tax_key]
        existing_tax_stop = _try_parse_iso_date(tax.get('valid_through'))
        if isinstance(tax.get('retail_delivery_fee'), dict):
            _handle_rdf(tax['retail_delivery_fee'], f'{tax_key}.retail_delivery_fee', existing_tax_stop, tax_start, tax_stop)

        tax['policy_id'] = tax_id_clean
        tax['valid_from'] = tax_start.isoformat()
        tax['valid_through'] = tax_stop.isoformat()
        tax['review_reference'] = tax_ref_clean
        updated_paths.append(tax_key)

        co_gis = tax.get('co_gis')
        if isinstance(co_gis, dict) and isinstance(co_gis.get('rule'), dict):
            _renew_tax_subrule(
                co_gis['rule'],
                f'{tax_key}.co_gis.rule',
                scope_kind='co_gis',
                review_ref=co_gis_ref_clean,
                stop_override=co_gis_stop,
                flag_name='--co-gis-review-reference',
                parent_start=tax_start,
                parent_stop=tax_stop,
            )

        destinations = tax.get('destinations')
        if isinstance(destinations, dict):
            for dest_key in sorted(destinations):
                _renew_tax_subrule(
                    destinations[dest_key],
                    f'{tax_key}.destinations.{dest_key}',
                    scope_kind='destination',
                    review_ref=dest_ref_clean,
                    stop_override=dest_stop,
                    flag_name='--destination-review-reference',
                    parent_start=tax_start,
                    parent_stop=tax_stop,
                )

        addr_res = tax.get('address_resolution')
        if isinstance(addr_res, dict) and addr_res.get('enabled') is not False and isinstance(addr_res.get('profiles'), dict):
            for profile_key in sorted(addr_res['profiles']):
                _renew_tax_subrule(
                    addr_res['profiles'][profile_key],
                    f'{tax_key}.address_resolution.profiles.{profile_key}',
                    scope_kind='destination',
                    review_ref=dest_ref_clean,
                    stop_override=dest_stop,
                    flag_name='--destination-review-reference',
                    parent_start=tax_start,
                    parent_stop=tax_stop,
                )

        pickup = tax.get('pickup')
        if isinstance(pickup, dict):
            for pickup_key in sorted(pickup):
                _renew_tax_subrule(
                    pickup[pickup_key],
                    f'{tax_key}.pickup.{pickup_key}',
                    scope_kind='pickup',
                    review_ref=pickup_ref_clean,
                    stop_override=pickup_stop,
                    flag_name='--pickup-review-reference',
                    parent_start=tax_start,
                    parent_stop=tax_stop,
                )

        no_collection = tax.get('no_collection')
        if isinstance(no_collection, dict):
            for state_key in sorted(no_collection):
                _renew_tax_subrule(
                    no_collection[state_key],
                    f'{tax_key}.no_collection.{state_key}',
                    scope_kind='no_collection',
                    review_ref=no_coll_ref_clean,
                    stop_override=no_coll_stop,
                    flag_name='--no-collection-review-reference',
                    parent_start=tax_start,
                    parent_stop=tax_stop,
                )

        zero_consideration = tax.get('zero_consideration')
        if isinstance(zero_consideration, dict):
            for state_key in sorted(zero_consideration):
                _renew_tax_subrule(
                    zero_consideration[state_key],
                    f'{tax_key}.zero_consideration.{state_key}',
                    scope_kind='zero_consideration',
                    review_ref=zero_ref_clean,
                    stop_override=zero_stop,
                    flag_name='--zero-consideration-review-reference',
                    parent_start=tax_start,
                    parent_stop=tax_stop,
                )

        _collect_remaining_unreviewed(
            tax,
            path_prefix=tax_key,
            target_start=tax_start,
            target_stop=tax_stop,
            updated_paths_set=set(updated_paths),
            out=unreviewed_scopes,
        )

    # 5. Renew active routine financial policy section(s) ONLY at top level, syncing tax_policy_id.
    guided_containers = []
    for routine_key in active_routine_keys:
        routine = candidate[routine_key]
        if not active_tax_keys and routine.get('tax_policy_id') == routine_id_clean:
            raise ValueError(
                f"Refusing --new-routine-policy-id ({routine_id_clean!r}) identical to routine tax_policy_id"
            )
        routine['policy_id'] = routine_id_clean
        routine['valid_from'] = routine_start.isoformat()
        routine['valid_through'] = routine_stop.isoformat()
        routine['review_reference'] = routine_ref_clean
        if 'tax_policy_id' in routine and tax_id_clean:
            routine['tax_policy_id'] = tax_id_clean
        updated_paths.append(routine_key)
        if isinstance(routine.get('guided_decisions'), dict):
            guided_containers.append((f'{routine_key}.guided_decisions', routine['guided_decisions'], routine_start, routine_stop))

    if isinstance(candidate.get('guided_decisions'), dict):
        parent_s = routine_start if routine_start is not None else tax_start
        parent_e = routine_stop if routine_stop is not None else tax_stop
        guided_containers.append(('guided_decisions', candidate['guided_decisions'], parent_s, parent_e))

    # 6. Renew active guided_decisions entries ONLY when explicitly authorized.
    for container_path, container, parent_s, parent_e in guided_containers:
        for treatment in sorted(container):
            entry = container[treatment]
            if not isinstance(entry, dict) or entry.get('enabled') is False:
                continue
            entry_path = f'{container_path}.{treatment}'
            existing_start = _try_parse_iso_date(entry.get('valid_from'))
            existing_stop = _try_parse_iso_date(entry.get('valid_through'))
            has_window = 'valid_from' in entry or 'valid_through' in entry
            if guided_ref_clean is not None:
                g_start = guided_start if guided_start is not None else parent_s
                g_stop = guided_stop if guided_stop is not None else parent_e
                if g_start > g_stop or g_start < parent_s or g_stop > parent_e:
                    raise ValueError(
                        f"Guided decision window ({g_start.isoformat()}..{g_stop.isoformat()}) at {entry_path} "
                        f"must lie within {parent_s.isoformat()}..{parent_e.isoformat()}"
                    )
                if 'policy_id' in entry:
                    if not guided_id_clean:
                        raise ValueError(
                            f'--new-guided-policy-id is required when renewing guided decision policy at {entry_path}'
                        )
                    derived_id = f'{guided_id_clean}-{treatment}'
                    if derived_id in existing_ids or derived_id in {tax_id_clean, routine_id_clean}:
                        raise ValueError(
                            f"Refusing to reuse existing or conflicting guided policy_id {derived_id!r} at {entry_path}"
                        )
                    entry['policy_id'] = derived_id
                entry['valid_from'] = g_start.isoformat()
                entry['valid_through'] = g_stop.isoformat()
                entry['review_reference'] = guided_ref_clean
                updated_paths.append(entry_path)
            elif has_window:
                if (
                    existing_start is None
                    or existing_stop is None
                    or existing_start > existing_stop
                    or existing_stop < parent_e
                    or existing_start > parent_s
                ):
                    unreviewed_scopes.append(f'{entry_path} (requires --guided-review-reference)')

    if unreviewed_scopes:
        unique_unreviewed = sorted(set(unreviewed_scopes))
        raise ValueError(
            'Refusing renewal with unreviewed active policy scope(s): ' + '; '.join(unique_unreviewed)
        )

    # 7. Guardrail: verify no disabled top-level writer flag was enabled.
    writers_state = {}
    for flag in WRITER_FLAGS:
        if flag in source_data:
            if source_data[flag] is False:
                candidate[flag] = False
            writers_state[flag] = bool(candidate.get(flag))

    return candidate, {
        'new_tax_policy_id': tax_id_clean,
        'tax_valid_from': tax_start.isoformat() if tax_start else None,
        'tax_valid_through': tax_stop.isoformat() if tax_stop else None,
        'tax_review_reference': tax_ref_clean,
        'new_routine_policy_id': routine_id_clean,
        'routine_valid_from': routine_start.isoformat() if routine_start else None,
        'routine_valid_through': routine_stop.isoformat() if routine_stop else None,
        'routine_review_reference': routine_ref_clean,
        'new_guided_policy_id': guided_id_clean,
        'guided_review_reference': guided_ref_clean,
        'rdf_review_reference': rdf_ref_clean,
        'rdf_valid_through': rdf_stop.isoformat() if rdf_stop else None,
        'no_collection_review_reference': no_coll_ref_clean,
        'no_collection_valid_through': no_coll_stop.isoformat() if no_coll_stop else None,
        'destination_review_reference': dest_ref_clean,
        'destination_valid_through': dest_stop.isoformat() if dest_stop else None,
        'pickup_review_reference': pickup_ref_clean,
        'pickup_valid_through': pickup_stop.isoformat() if pickup_stop else None,
        'co_gis_review_reference': co_gis_ref_clean,
        'co_gis_valid_through': co_gis_stop.isoformat() if co_gis_stop else None,
        'zero_consideration_review_reference': zero_ref_clean,
        'zero_consideration_valid_through': zero_stop.isoformat() if zero_stop else None,
        'archived_policies': archived_policies,
        'updated_paths': sorted(set(updated_paths)),
        'writers_enabled': writers_state,
    }


def build_standing(source_data: dict, *, authorization_reference: str, new_tax_policy_id: str,
                   new_routine_policy_id: str, new_guided_policy_id: str = None, review_due: str = None,
                   keep_expiry: tuple = (), add_rates: tuple = (), rdf_sales_year: int = None, rdf_review_reference: str = None) -> tuple:
    """Remove the shared review sunset from reviewed determinations. Nothing else changes.

    Only an end date equal to the channel tax policy's own end date is the routine sunset. A different end
    date is treated as deliberate (statutory or otherwise) and kept, as is every path named in keep_expiry.
    """
    reference = _clean_optional_text(authorization_reference, '--authorization-reference')
    ids = {name: _clean_optional_text(value, name) for name, value in (
        ('tax', new_tax_policy_id), ('routine', new_routine_policy_id), ('guided', new_guided_policy_id))}
    if not reference or not ids['tax']:
        raise ValueError('--authorization-reference and --new-tax-policy-id are required')
    if review_due is not None:
        _parse_iso_date(review_due, '--review-due')
    if (rdf_sales_year is None) != (rdf_review_reference is None):
        raise ValueError('--rdf-prior-year and --rdf-review-reference are given together')
    present = [value for value in ids.values() if value]
    if len(set(present)) != len(present) or set(present) & _collect_all_policy_ids(source_data):
        raise ValueError('Every new policy_id must be distinct and never used before')
    tax_keys = [k for k in TAX_POLICY_KEYS if isinstance(source_data.get(k), dict) and source_data[k].get('enabled') is not False]
    routine_keys = [k for k in ROUTINE_POLICY_KEYS
                    if isinstance(source_data.get(k), dict) and source_data[k].get('enabled') is not False]
    if not tax_keys:
        raise ValueError('No active channel tax policy section found')
    if routine_keys and not ids['routine']:
        raise ValueError('--new-routine-policy-id is required')
    sunset = source_data[tax_keys[0]].get('valid_through')
    if not _try_parse_iso_date(sunset):
        raise ValueError('The channel tax policy has no dated sunset to remove')

    candidate = deepcopy(source_data)
    archived = [_archive_active_policy(candidate, key) for key in tax_keys + routine_keys]
    opened, kept = [], []

    def walk(node, path):
        if not isinstance(node, dict) or node.get('enabled') is False:
            return
        rdf = node.get('retail_delivery_fee')
        if isinstance(rdf, dict) and rdf_sales_year is not None and rdf.get('disposition') == 'not_due':
            rdf.update(prior_year_sales_year=rdf_sales_year, review_reference=rdf_review_reference)
        if 'valid_through' in node:
            if node['valid_through'] == sunset and path not in keep_expiry:
                node['valid_through'] = None
                node['standing_authorization_reference'] = reference
                if review_due:
                    node['review_due'] = review_due
                opened.append(path)
            elif node['valid_through'] is not None:
                kept.append(f"{path} (ends {node['valid_through']})")
        if isinstance(rdf, dict) and rdf.get('valid_through') is not None:
            rdf_path = f'{path}.retail_delivery_fee'
            # A fee determination inherits the parent's window when no explicit end is set.
            # Never remove an explicitly protected or independently dated fee expiry.
            if (path in opened and rdf.get('valid_through') == sunset
                    and rdf_path not in keep_expiry):
                rdf.pop('valid_through')
                opened.append(rdf_path)
            else:
                kept.append(f"{rdf_path} (ends {rdf['valid_through']})")
        for key, value in node.items():
            if key != 'retail_delivery_fee' and not _is_history_key(key):
                walk(value, f'{path}.{key}')

    for entry in add_rates:  # Register an announced rate identically for every participant.
        try:
            authority, tax_type, fraction, row_id = entry.split(',')
        except ValueError:
            raise ValueError('--add-rate is LEVEL:ID,TAX_TYPE,FRACTION,WOO_ROW_ID') from None
        if not re.fullmatch(r'0\.[0-9]{1,6}', fraction) or not re.fullmatch(r'[1-9][0-9]{0,9}', row_id):
            raise ValueError('--add-rate needs a canonical fraction and a numeric Woo row ID')
        for key in tax_keys:
            row = ((candidate[key].get('co_gis') or {}).get('authorities') or {}).get(authority)
            if not row or tax_type not in row.get('tax_types', {}):
                raise ValueError(f'No reviewed authority and tax type for --add-rate {authority},{tax_type}')
            rate_ids = row['tax_types'][tax_type].setdefault('rate_ids', {})
            if rate_ids.get(fraction, row_id) != row_id:
                raise ValueError(f'A different Woo row is already registered for {authority} at {fraction}')
            rate_ids[fraction] = row_id

    for key in tax_keys:
        walk(candidate[key], key)
        candidate[key]['policy_id'] = ids['tax']
    for key in routine_keys:
        walk(candidate[key], key)
        candidate[key]['policy_id'] = ids['routine']
        if 'tax_policy_id' in candidate[key]:
            candidate[key]['tax_policy_id'] = ids['tax']
    if isinstance(candidate.get('guided_decisions'), dict):
        walk(candidate['guided_decisions'], 'guided_decisions')
    containers = [candidate.get('guided_decisions')] + [candidate[k].get('guided_decisions') for k in routine_keys]
    for container in containers:
        for treatment, entry in sorted((container or {}).items()):
            if isinstance(entry, dict) and entry.get('enabled') is not False and 'policy_id' in entry \
                    and entry.get('valid_through') is None:
                if not ids['guided']:
                    raise ValueError('--new-guided-policy-id is required for the active guided decisions')
                entry['policy_id'] = f"{ids['guided']}-{treatment}"
    return candidate, dict(archived_policies=archived, standing_paths=sorted(opened), kept_expiry=sorted(kept),
                           authorization_reference=reference)


def stage_renewal_file(
    source: Path,
    output: Path,
    builder=None,
    **kwargs,
) -> dict:
    """Write a 0600 staged renewal candidate to a separate path without touching source."""
    if not source.is_file():
        raise FileNotFoundError(f'Source configuration not found: {source}')
    if source.resolve() == output.resolve():
        raise ValueError('Refusing to overwrite source configuration in-place; supply a separate --output path')
    if output.exists() and os.path.samefile(source, output):
        raise ValueError('Refusing to overwrite source configuration in-place; supply a separate --output path')

    source_data = json.loads(source.read_text(encoding='utf-8'))
    candidate, meta = (builder or build_staged_renewal)(source_data, **kwargs)
    rendered = json.dumps(candidate, indent=2, sort_keys=True) + '\n'
    _atomic_write_private(output, rendered, mode=0o600)

    digests = {}
    for key in (*TAX_POLICY_KEYS, *ROUTINE_POLICY_KEYS):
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

    p_audit = sub.add_parser('audit', help='Read-only strict audit of effective-dated policy windows and participant parity')
    p_audit.add_argument('--config', type=Path, required=True, help='Path to admission/worker JSON config')
    p_audit.add_argument('--checkout-config', type=Path, default=None, help='Optional checkout verifier JSON config')
    p_audit.add_argument('--erp-site-config', type=Path, default=None, help='Optional ERPNext site_config.json')
    p_audit.add_argument('--wp-policy-digest', default=None, help='Optional expected WordPress checkout policy SHA-256 digest')
    p_audit.add_argument('--erp-item-reviews', type=Path, default=None, help='Optional JSON list of ERP item geographic & tax review expiries')
    p_audit.add_argument('--as-of', default=None, help='Audit date YYYY-MM-DD (default: UTC today)')
    p_audit.add_argument('--warn-days', type=int, default=30, help='Days-remaining warning threshold (default: 30)')
    p_audit.add_argument('--fail-on-warn', action='store_true', help='Exit 1 if any active policy or review is expiring soon')

    p_stage = sub.add_parser('stage-renewal', help='Stage a 0600 reviewed policy renewal candidate with explicit per-scope authority')
    p_stage.add_argument('--source', type=Path, required=True, help='Source configuration JSON path')
    p_stage.add_argument('--output', type=Path, required=True, help='Separate staged output JSON path (0600)')

    # Channel tax policy flags
    p_stage.add_argument('--new-tax-policy-id', default=None, help='Distinct new policy_id for channel_tax_policy / commerce_channel_tax_policy')
    p_stage.add_argument('--tax-valid-from', default=None, help='Channel tax effective start date YYYY-MM-DD')
    p_stage.add_argument('--tax-valid-through', default=None, help='Channel tax effective end date YYYY-MM-DD')
    p_stage.add_argument('--tax-review-reference', default=None, help='Recorded review reference for channel tax policy')

    # Routine financial policy flags
    p_stage.add_argument('--new-routine-policy-id', default=None, help='Distinct new policy_id for routine_order_policy / commerce_routine_order')
    p_stage.add_argument('--routine-valid-from', default=None, help='Routine financial policy effective start date YYYY-MM-DD')
    p_stage.add_argument('--routine-valid-through', default=None, help='Routine financial policy effective end date YYYY-MM-DD')
    p_stage.add_argument('--routine-review-reference', default=None, help='Recorded review reference for routine financial policy')

    # Optional guided decision policy flags
    p_stage.add_argument('--new-guided-policy-id', default=None, help='Distinct new base policy_id for active guided_decisions entries')
    p_stage.add_argument('--guided-valid-from', default=None, help='Optional guided decision start date YYYY-MM-DD')
    p_stage.add_argument('--guided-valid-through', default=None, help='Optional guided decision end date YYYY-MM-DD')
    p_stage.add_argument('--guided-review-reference', default=None, help='Explicit review reference for active guided_decisions entries')

    # Explicit scope-specific review flags
    p_stage.add_argument('--rdf-review-reference', default=None, help='Explicit review reference for retail_delivery_fee determinations')
    p_stage.add_argument('--rdf-valid-through', default=None, help='Optional retail_delivery_fee end date YYYY-MM-DD')
    p_stage.add_argument('--no-collection-review-reference', default=None, help='Explicit review reference for interstate no_collection determinations')
    p_stage.add_argument('--no-collection-valid-through', default=None, help='Optional no_collection end date YYYY-MM-DD')
    p_stage.add_argument('--destination-review-reference', default=None, help='Explicit review reference for destinations.* / address_resolution.profiles.*')
    p_stage.add_argument('--destination-valid-through', default=None, help='Optional destinations.* end date YYYY-MM-DD')
    p_stage.add_argument('--pickup-review-reference', default=None, help='Explicit review reference for pickup.* determinations')
    p_stage.add_argument('--pickup-valid-through', default=None, help='Optional pickup.* end date YYYY-MM-DD')
    p_stage.add_argument('--co-gis-review-reference', default=None, help='Explicit review reference for co_gis.rule determinations')
    p_stage.add_argument('--co-gis-valid-through', default=None, help='Optional co_gis.rule end date YYYY-MM-DD')
    p_stage.add_argument('--zero-consideration-review-reference', default=None, help='Explicit review reference for zero_consideration.* determinations')
    p_stage.add_argument('--zero-consideration-valid-through', default=None, help='Optional zero_consideration.* end date YYYY-MM-DD')

    p_standing = sub.add_parser('stage-standing',
                                help='Stage a 0600 candidate without the shared end date, in force until revoked')
    p_standing.add_argument('--source', type=Path, required=True)
    p_standing.add_argument('--output', type=Path, required=True)
    p_standing.add_argument('--authorization-reference', required=True, help='Recorded owner authorization')
    p_standing.add_argument('--new-tax-policy-id', required=True)
    p_standing.add_argument('--new-routine-policy-id')
    p_standing.add_argument('--new-guided-policy-id')
    p_standing.add_argument('--review-due', help='Administrative reminder date; never blocks checkout')
    p_standing.add_argument('--keep-expiry', action='append', default=[], metavar='PATH')
    p_standing.add_argument('--add-rate', action='append', default=[], metavar='LEVEL:ID,TYPE,FRACTION,ROW',
                            help='Register an announced Colorado rate with its existing Woo tax row')
    p_standing.add_argument('--rdf-prior-year', type=int, help='Year whose Colorado retail sales were confirmed')
    p_standing.add_argument('--rdf-review-reference')

    p_audit.add_argument('--expect-rate', action='append', default=[], metavar='AUTHORITY=RATE',
                         help='Fail unless every reviewed Colorado authority of this name has a Woo rate ID for the rate')

    args = parser.parse_args(argv)
    try:
        if args.command == 'audit':
            as_of = _parse_iso_date(args.as_of, '--as-of') if args.as_of else None
            cfg = json.loads(args.config.read_text(encoding='utf-8'))
            checkout_cfg = (
                json.loads(args.checkout_config.read_text(encoding='utf-8'))
                if args.checkout_config
                else None
            )
            erp_cfg = (
                json.loads(args.erp_site_config.read_text(encoding='utf-8'))
                if args.erp_site_config
                else None
            )
            item_reviews = (
                json.loads(args.erp_item_reviews.read_text(encoding='utf-8'))
                if args.erp_item_reviews
                else None
            )
            report = audit_configs(
                cfg,
                checkout_config=checkout_cfg,
                erp_site_config=erp_cfg,
                wp_policy_digest=args.wp_policy_digest,
                erp_item_reviews=item_reviews,
                as_of=as_of,
                warn_days=args.warn_days,
                expected_rates=args.expect_rate,
            )
            print(json.dumps(report, indent=2, sort_keys=True))
            if report['status'] == 'failed':
                return 2
            if args.fail_on_warn and report['status'] == 'expiring_soon':
                return 1
            return 0

        if args.command == 'stage-standing':
            print(json.dumps(stage_renewal_file(
                args.source, args.output, builder=build_standing,
                authorization_reference=args.authorization_reference, new_tax_policy_id=args.new_tax_policy_id,
                new_routine_policy_id=args.new_routine_policy_id, new_guided_policy_id=args.new_guided_policy_id,
                review_due=args.review_due, keep_expiry=tuple(args.keep_expiry), add_rates=tuple(args.add_rate),
                rdf_sales_year=args.rdf_prior_year, rdf_review_reference=args.rdf_review_reference,
            ), indent=2, sort_keys=True))
            return 0

        if args.command == 'stage-renewal':
            summary = stage_renewal_file(
                args.source,
                args.output,
                new_tax_policy_id=args.new_tax_policy_id,
                tax_valid_from=args.tax_valid_from,
                tax_valid_through=args.tax_valid_through,
                tax_review_reference=args.tax_review_reference,
                new_routine_policy_id=args.new_routine_policy_id,
                routine_valid_from=args.routine_valid_from,
                routine_valid_through=args.routine_valid_through,
                routine_review_reference=args.routine_review_reference,
                new_guided_policy_id=args.new_guided_policy_id,
                guided_valid_from=args.guided_valid_from,
                guided_valid_through=args.guided_valid_through,
                guided_review_reference=args.guided_review_reference,
                rdf_review_reference=args.rdf_review_reference,
                rdf_valid_through=args.rdf_valid_through,
                no_collection_review_reference=args.no_collection_review_reference,
                no_collection_valid_through=args.no_collection_valid_through,
                destination_review_reference=args.destination_review_reference,
                destination_valid_through=args.destination_valid_through,
                pickup_review_reference=args.pickup_review_reference,
                pickup_valid_through=args.pickup_valid_through,
                co_gis_review_reference=args.co_gis_review_reference,
                co_gis_valid_through=args.co_gis_valid_through,
                zero_consideration_review_reference=args.zero_consideration_review_reference,
                zero_consideration_valid_through=args.zero_consideration_valid_through,
            )
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({'error': str(exc)}), file=sys.stderr)
        return 1
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
