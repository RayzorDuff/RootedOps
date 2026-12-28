#!/usr/bin/env python3
"""Report Colorado classification and Woo/ERP mapping coverage from private reviewed exports."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from checkout_co_gis import classification
from private_config import read_private_json


def private_json(path):
    return read_private_json(path, expected_credential_names={'catalog.json', 'participant.json'})


def report(config, woo_classes, liabilities):
    policy = config['channel_tax_policy']
    gis = policy['co_gis']
    items = []
    for woo_id, mapping in sorted(config['mappings'].items()):
        item = mapping['erp_item_code']
        erp_class = policy['item_classes'].get(item)
        code = gis['item_classifications'].get(item)
        proposed = code or {'grocery_food': 623, 'cultivation_supply': 1}.get(erp_class)
        findings = []
        try:
            classification(policy, item)
        except (KeyError, ValueError):
            findings.append('classification_review' if code is not None else
                            'classification_approval_required' if proposed else 'ambiguous_classification')
        native = woo_classes.get(woo_id)
        if native is None:
            findings.append('woo_export_missing')
        elif native['tax_status'] != 'taxable' or native['tax_class'] == 'rootedops-co-evidence':
            findings.append('woo_tax_configuration_conflict')
        items.append(dict(erp_item=item, woo_id=woo_id, erp_class=erp_class, candidate=proposed, findings=findings))
    issues, seen = [], set()
    for jurisdiction, authority in sorted((gis.get('authorities') or {}).items()):
        for tax_type, row in authority['tax_types'].items():
            account = row.get('account_head')
            if not account or account not in liabilities:
                issues.append(dict(jurisdiction=jurisdiction, tax_type=tax_type, issue='unverified_erp_liability'))
            for rate, native_id in row.get('rate_ids', {}).items():
                if not isinstance(native_id, str) or not re.fullmatch(r'[1-9][0-9]{0,9}', native_id) or native_id in seen:
                    issues.append(dict(jurisdiction=jurisdiction, tax_type=tax_type, issue='invalid_native_id'))
                seen.add(native_id)
    dyn = gis.get('dynamic_jurisdictions')
    if isinstance(dyn, dict) and dyn.get('enabled') is True:
        routing = dyn.get('liability_routing') or {}
        for section in ('by_route', 'by_level', 'by_jurisdiction'):
            for scope_key, entry in sorted((routing.get(section) or {}).items()):
                if not isinstance(entry, dict):
                    issues.append(dict(jurisdiction=f'{section}:{scope_key}', tax_type='all', issue='invalid_liability_routing'))
                    continue
                if section == 'by_route' and entry.get('enabled', True) is False:
                    continue
                for field in ('account_head', 'Sales', 'Grocery'):
                    account = entry.get(field)
                    if account is not None and (not isinstance(account, str) or account not in liabilities):
                        issues.append(dict(jurisdiction=f'{section}:{scope_key}', tax_type=field, issue='unverified_erp_liability'))
    unmapped = sorted(set(woo_classes) - set(config['mappings']))
    ready = bool(items) and not any(row['findings'] for row in items) and not issues and not unmapped
    return dict(items=items, unmapped_woo_ids=unmapped, liability_issues=issues, ready=ready)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('policy', type=Path)
    parser.add_argument('woo_tax_export', type=Path, help='Map Woo ID to tax_status and tax_class')
    parser.add_argument('verified_erp_accounts', type=Path, help='List of existing reviewed liability names')
    args = parser.parse_args()
    try:
        result = report(private_json(args.policy), private_json(args.woo_tax_export),
                        set(private_json(args.verified_erp_accounts)))
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        parser.exit(2, 'Invalid private Colorado readiness inputs\n')
    print(json.dumps(result, indent=2))
    return 0 if result['ready'] else 1


if __name__ == '__main__':
    sys.exit(main())
