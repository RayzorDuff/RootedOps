#!/usr/bin/env python3
"""Scoped private evidence bridge. Never starts services or contacts providers.

Native runners are independently reviewed, hash-pinned local scripts. Existing
MailFlow and WordPress probes can be consumed directly with --bridge. Other
applications supply fresh, context-bound JSON through the producer contract.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from recovery_orchestrator import Blocked, digest, private_dir, read, write

# These are minimum assertions, not interchangeable application health labels.
CONTRACTS = {
    'authentik': ('read-only', ('database_identity', 'recovered_models', 'signing_material_matches')),
    'mailflow': ('read-only', ('encrypted_credentials_decrypted', 'tamper_rejected', 'transaction_read_only')),
    'erpnext': ('synthetic-mutation', ('authenticated_login', 'desk_access', 'sales_order_metadata', 'logout_revoked')),
    'wordpress-runtime': ('read-only', ('runtime_identity', 'plugins_match', 'cron_disabled')),
    'wordpress-commerce': ('synthetic-mutation', ('rate_order', 'authorization_and_replay', 'rollback_verified')),
    'signaturegate': ('synthetic-mutation', ('synthetic_database_identity', 'authorized_journey', 'reviewer_denied')),
    'mushroomprocess': ('synthetic-mutation', ('synthetic_database_identity', 'application_journey', 'inventory_invariants')),
    'nocodb': ('read-only', ('authenticated_access', 'representative_table_read')),
    'n8n': ('synthetic-mutation', ('synthetic_workflow_identity', 'local_execution', 'external_nodes_disabled')),
}


def validate_result(app, value, context):
    mode, assertions = CONTRACTS[app]
    if (not isinstance(value, dict) or value.get('context') != context
            or value.get('status') != 'passed' or value.get('category') != mode
            or value.get('external_operations') is not False
            or not isinstance(value.get('assertions'), dict)
            or any(value.get('assertions', {}).get(name) is not True for name in assertions)):
        raise Blocked('application_evidence_incomplete_or_wrong_identity')
    return len(assertions)


def bridge_result(app, output, context):
    if app == 'mailflow':
        lines = [x[len('TEST3_MAILFLOW_RECOVERY '):] for x in output.splitlines()
                 if x.startswith('TEST3_MAILFLOW_RECOVERY ')]
        if len(lines) != 1:
            raise Blocked('mailflow_probe_receipt_missing')
        v = json.loads(lines[0])
        if (v.get('status') != 'passed' or type(v.get('encrypted_values_verified')) is not int
                or v['encrypted_values_verified'] < 1 or v.get('decryption_failures') != 0
                or v.get('legacy_plaintext_values') != 0 or v.get('tamper_rejected') is not True
                or v.get('transaction_read_only') is not True
                or v.get('mailbox_provider_contacted') is not False or v.get('mailbox_content_read') is not False):
            raise Blocked('mailflow_credential_recovery_failed')
        assertions = dict.fromkeys(CONTRACTS[app][1], True)
    elif app == 'wordpress-commerce':
        required = ('PASS: native Woo delivery/shipping/pickup filter and tax-inclusive ordering',
                    'PASS: native synthetic order completion, REST authorization, partial/final dispatch, replay and stock guards',
                    'PASS: synthetic database writes rolled back; no real order, stock or provider operated')
        if any(output.splitlines().count(line) != 1 for line in required):
            raise Blocked('wordpress_probe_incomplete')
        assertions = dict.fromkeys(CONTRACTS[app][1], True)
    else:
        raise Blocked('no_existing_output_bridge_for_application')
    return {'status': 'passed', 'context': context, 'category': CONTRACTS[app][0],
            'assertions': assertions, 'external_operations': False}


def execute(app, spec, context, directory):
    # Fixture validation has a deliberately non-passing orchestration status.
    if spec.get('execution') == 'contract-only':
        checks = validate_result(app, spec['fixture'], context)
        return {'status': 'contract_passed', 'checks': checks, 'evidence_kind': 'synthetic-contract',
                'scope': app + ': contract validation only; native prerequisite outstanding'}
    if spec.get('execution') != 'native' or spec.get('external_operations') is not False:
        raise Blocked('native_runner_review_required')
    runner = Path(spec['runner'])
    if not runner.is_absolute() or runner.suffix not in ('.py', '.sh') or digest(runner) != spec['runner_sha256']:
        raise Blocked('reviewed_runner_changed')
    args = spec.get('args', [])
    if not isinstance(args, list) or any(not isinstance(a, str) or '\0' in a for a in args):
        raise Blocked('invalid_runner_arguments')
    interpreter = '/usr/bin/python3' if runner.suffix == '.py' else '/bin/bash'
    output = directory / 'producer-output.log'
    result = directory / 'producer-result.json'
    with output.open('xb') as log:
        os.chmod(output, 0o600)
        proc = subprocess.run([interpreter, str(runner), *args, '--context', json.dumps(context),
                               '--receipt', str(result)], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    if proc.returncode:
        raise Blocked('application_runner_failed_preserve_private_diagnostics')
    if spec.get('bridge'):
        value = bridge_result(app, output.read_text(), context)
    else:
        value = read(result)
    checks = validate_result(app, value, context)
    return {'status': 'passed', 'checks': checks, 'evidence_kind': 'native-scoped-probe',
            'category': CONTRACTS[app][0], 'context': context,
            'scope': app + ': ' + ', '.join(CONTRACTS[app][1]) + '; no external-provider acceptance'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', choices=CONTRACTS, required=True)
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--spec-sha256', required=True)
    parser.add_argument('--context', required=True)
    parser.add_argument('--receipt', type=Path, required=True)
    a = parser.parse_args()
    os.umask(0o077)
    directory = private_dir(a.receipt.parent)
    context = json.loads(a.context)
    try:
        if digest(a.spec) != a.spec_sha256:
            raise Blocked('adapter_spec_changed')
        # A new nonce is passed to the producer each invocation. Old native
        # receipts cannot satisfy this challenge even on the same target/run.
        spec = read(a.spec)
        if spec.get('execution') == 'native':
            context['challenge'] = secrets.token_hex(24)
        if Path('/etc/machine-id').read_text().strip() != context['machine_id']:
            raise Blocked('wrong_adapter_target')
        result = execute(a.app, spec, context, directory)
        result.update(adapter=a.app, external_operations=False, native_acceptance_claim=False)
        write(a.receipt, result, exclusive=True)
        return 0
    except (Blocked, OSError, ValueError, KeyError, TypeError):
        write(a.receipt, {'status': 'blocked', 'checks': 0, 'adapter': a.app,
                         'scope': 'Missing or failed native prerequisite; preserve private diagnostics',
                         'native_acceptance_claim': False}, exclusive=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
