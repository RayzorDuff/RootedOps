#!/usr/bin/env python3
"""Validate matched MailFlow image configuration and record recoverable identities.

No services are started. Docker access uses the caller's normal CLI credentials;
registry availability is separately checked with an empty Docker config.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
from recovery_bundle import private_json, registry_json, registry_matches

SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}')
COMPONENTS = ('backend', 'frontend')


def validate_pair(backend, frontend, *, immutable=False):
    if bool(backend) != bool(frontend):
        raise ValueError('Set both MAILFLOW_BACKEND_IMAGE and MAILFLOW_FRONTEND_IMAGE, or neither')
    if immutable and backend and not all(DIGEST.fullmatch(ref) for ref in (backend, frontend)):
        raise ValueError('Custom release images require immutable registry digest references')
    if backend and backend == frontend:
        raise ValueError('Backend and frontend must have distinct image references')


def validate_config(config, source_sha=None):
    services = config['services']
    refs = [services['mailflow-' + component]['image'] for component in COMPONENTS]
    official = [bool(re.fullmatch('ghcr.io/maathimself/mailflow-' + component + r':[A-Za-z0-9_.-]+', ref))
                for component, ref in zip(COMPONENTS, refs)]
    if all(official):
        if refs[0].rsplit(':', 1)[1] != refs[1].rsplit(':', 1)[1]:
            raise ValueError('Official MailFlow image versions differ')
        return dict(zip(COMPONENTS, refs))
    if any(official):
        raise ValueError('Mixed official and custom MailFlow images are not a release pair')
    validate_pair(*refs, immutable=True)
    if not source_sha or not SHA.fullmatch(source_sha):
        raise ValueError('Custom images require the accepted full source revision')
    return dict(zip(COMPONENTS, refs))


def image_record(component, reference, image, source_sha):
    labels = image.get('Config', {}).get('Labels') or {}
    if labels.get('org.opencontainers.image.revision') != source_sha:
        raise ValueError(component + ' image source label differs from accepted revision')
    if reference not in image.get('RepoDigests', []):
        raise ValueError(component + ' image lacks the selected repository digest')
    if image.get('Os') != 'linux' or not re.fullmatch(r'sha256:[0-9a-f]{64}', image.get('Id', '')):
        raise ValueError('Invalid Linux image identity')
    bases = {'node': labels.get('org.rootedops.image.node-base', '')}
    if component == 'frontend':
        bases['runtime'] = labels.get('org.rootedops.image.frontend-base', '')
    if not all(DIGEST.fullmatch(ref) for ref in bases.values()):
        raise ValueError(component + ' image requires immutable base image labels')
    return {'reference': reference, 'image_id': image['Id'], 'base_images': bases,
            'platform': '/'.join(image[k] for k in ('Os', 'Architecture', 'Variant') if image.get(k)),
            'source_revision': source_sha}


def validate_records(records):
    backend, frontend = records['backend'], records['frontend']
    if backend['platform'] != frontend['platform']:
        raise ValueError('MailFlow component image platforms differ')
    if backend['base_images']['node'] != frontend['base_images']['node']:
        raise ValueError('MailFlow component Node base images differ')


def checked(command):
    try:
        return subprocess.check_output(command, text=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        raise RuntimeError('MailFlow release command failed; no configuration printed') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', required=True, type=Path)
    parser.add_argument('--compose-file', type=Path, default=Path(__file__).resolve().parents[1] / 'docker/docker-compose.yml')
    parser.add_argument('--source-sha')
    parser.add_argument('--output', type=Path, help='New private release receipt; required for custom image verification')
    args = parser.parse_args()
    # Compose, rather than a second dotenv parser, resolves actual precedence.
    config = json.loads(checked(['docker', 'compose', '--env-file', str(args.env_file), '-f', str(args.compose_file), '--profile', 'mail', 'config', '--format', 'json']))
    references = validate_config(config, args.source_sha)
    if not args.source_sha:
        print('Matched official MailFlow image configuration validated; no services started.')
        return
    if not args.output or args.output.exists():
        raise ValueError('Select a new release receipt path with --output')
    records = {}
    with tempfile.TemporaryDirectory(prefix='mailflow-registry-') as anonymous:
        for component, reference in references.items():
            checked(['docker', 'pull', reference])
            inspected = json.loads(checked(['docker', 'image', 'inspect', reference]))
            if len(inspected) != 1:
                raise ValueError('Expected exactly one image')
            records[component] = image_record(component, reference, inspected[0], args.source_sha)
            # A successful authenticated pull does not prove a clean recovery
            # operator can retrieve it. Use the same anonymous registry verifier.
            if not registry_matches(reference, inspected[0], lambda ref: registry_json(['docker'], anonymous, ref)):
                raise ValueError('Anonymous recovery image identity does not match')
    validate_records(records)
    receipt = {'format_version': 1, 'source_revision': args.source_sha, 'images': records,
               'anonymous_registry_verified': True, 'services_started': False}
    args.output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if args.output.exists():
        raise ValueError('Refusing to replace existing release receipt')
    private_json(args.output, receipt)
    print('Matched immutable images verified and receipt recorded; no services started.')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, RuntimeError, OSError) as error:
        raise SystemExit(str(error)) from None
