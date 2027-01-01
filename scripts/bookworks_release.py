#!/usr/bin/env python3
"""Locate and validate one approved, immutable BookWorks release. Reads only; never contacts WordPress."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
STYLES = {'original-html': 'wordpress-original-html', 'wordpress-native': 'wordpress'}
NAME = r'[a-z0-9][a-z0-9-]{0,180}'
SHA256 = r'[0-9a-f]{64}'
COMMIT = r'[0-9a-f]{40}'


class ReleaseError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def artifact_root(explicit=None, env_file=ROOT / '.env'):
    """--artifact-root, then BOOKWORKS_ARTIFACT_ROOT, then the same name in the private .env."""
    value = explicit or os.environ.get('BOOKWORKS_ARTIFACT_ROOT')
    if not value and env_file.is_file():
        found = re.findall(r'(?m)^(?:export[ \t]+)?BOOKWORKS_ARTIFACT_ROOT=(.*)$', env_file.read_text())
        value = found[-1].strip().strip('"\'') if found else None
    require(value, 'Set BOOKWORKS_ARTIFACT_ROOT (environment or .env) or pass --artifact-root')
    root = Path(value)
    require(root.is_absolute() and root.is_dir(), f'Artifact root is not an available directory: {root}')
    return root.resolve()


def resolve(root, publication, profile, revision=None, style='original-html'):
    """The release directory of one publication profile; a revision is needed when there are several."""
    require(matches(NAME, publication) and matches(NAME, profile), 'Give a valid --publication and --profile')
    parent = root / publication / STYLES[style] / profile
    require(parent.is_dir(), f'No {style} releases for {publication}:{profile}')
    if revision:
        require(matches(COMMIT, revision), 'Invalid revision: use the full 40-character commit')
        release = parent / revision
        require(release.is_dir(), f'No release of {publication}:{profile} at {revision}')
    else:
        found = sorted(p for p in parent.iterdir() if p.is_dir() and not p.name.startswith('.'))
        require(len(found) == 1, f'{len(found)} releases exist for {publication}:{profile}; choose one with --revision')
        release = found[0]
    release = release.resolve()
    require(release.is_relative_to(root), 'The release is outside the artifact root')
    return release


def read_json(path):
    require(path.is_file() and not path.is_symlink(), f'Missing release file: {path.name}')
    data = path.read_bytes()
    try:
        value = json.loads(data)
    except ValueError:
        raise ReleaseError(f'Invalid JSON: {path.name}') from None
    require(isinstance(value, dict), f'Invalid JSON: {path.name}')
    return value, digest(data)


def validate_media(release, receipt, key):
    """Every packaged asset must be the one that was approved."""
    if 'media_manifest_sha256' not in receipt:
        return 0
    manifest, manifest_sha = read_json(release / 'media' / 'manifest.json')
    require(manifest_sha == receipt['media_manifest_sha256'], 'Media manifest checksum mismatch')
    require(manifest.get('publication_key') == key, 'Media manifest belongs to another publication')
    assets = manifest.get('assets')
    require(isinstance(assets, list), 'Invalid media manifest')
    for asset in assets:
        name = asset.get('filename') if isinstance(asset, dict) else None
        require(matches(r'[A-Za-z0-9][A-Za-z0-9._-]{0,160}', name), 'Unsafe media filename')
        path = release / 'media' / 'assets' / name
        require(path.is_file() and not path.is_symlink(), f'Missing approved media: {name}')
        require(digest(path.read_bytes()) == asset.get('sha256'), f'Media checksum mismatch: {name}')
    return len(assets)


def validate_original_html(release):
    """Return (identity, html bytes). The bytes are the ones hashed, so a later file change cannot be deployed."""
    release = Path(release).resolve()
    receipt, receipt_sha = read_json(release / 'approval.json')
    payload, payload_sha = read_json(release / 'wordpress.json')
    approval, approval_sha = read_json(release / 'original-html-approval.json')
    require(receipt.get('schema_version') == 1 and receipt.get('approval') == 'approved-for-wordpress-draft',
            'The release is not approved')
    require(receipt.get('payload_sha256') == payload_sha, 'Payload checksum mismatch')
    require(matches(NAME, payload.get('publication_id')) and matches(NAME, payload.get('profile')), 'Invalid publication identity')
    key = payload['publication_id'] + ':' + payload['profile']
    slug, commit = payload.get('slug'), payload.get('source_commit')
    require(matches(NAME, slug), 'Invalid slug')
    require(matches(COMMIT, commit), 'Invalid source commit')
    require(receipt.get('publication_key') == key, 'The approval receipt names another publication')
    require(receipt.get('source_commit') == commit, 'The approval receipt names another source commit')
    require(receipt.get('wordpress_slug', slug) == slug, 'The approval receipt names another slug')
    if matches(COMMIT, release.name):
        require(release.name == commit, 'The release directory name differs from its source commit')
    assets = validate_media(release, receipt, key)

    require(approval.get('schema_version') == 1
            and approval.get('approval') == 'approved-original-html-for-wordpress-draft', 'The original HTML is not approved')
    require(approval.get('approval_receipt_sha256', receipt_sha) == receipt_sha, 'The approval receipt changed after HTML approval')
    require(approval.get('publication_key') == key and approval.get('source_commit') == commit,
            'The original HTML approval has other provenance')
    directory = release / 'original-html'
    files = sorted(directory.glob('*.html')) if directory.is_dir() and not directory.is_symlink() else []
    require(len(files) == 1 and files[0].is_file() and not files[0].is_symlink(), 'Expected exactly one packaged HTML file')
    require(approval.get('original_html_filename') == files[0].name, 'The original HTML filename differs from its approval')
    html = files[0].read_bytes()
    html_sha = digest(html)
    require(html and approval.get('original_html_sha256') == html_sha, 'The original HTML differs from its approval')

    title = payload.get('title')
    return {'key': key, 'slug': slug, 'source_commit': commit, 'sha256': html_sha, 'approval_sha256': approval_sha,
            'title': title if isinstance(title, str) and title.strip() else slug.replace('-', ' ').title(),
            'media_assets': assets, 'relative_references': relative_references(html)}, html


def relative_references(html):
    """Only the HTML file is served, so a relative image or stylesheet would be missing from the page."""
    found = re.findall(rb'''<(?:img|script|source|video|audio|iframe|link)\b[^>]*?\s(?:src|href)=["']([^"']+)''', html, re.I)
    return sorted({item.decode('utf-8', 'replace') for item in found
                   if not re.match(rb'(?:[a-z][a-z0-9+.-]*:|//|/|#)', item, re.I)})


def add_selection(parser):
    parser.add_argument('--release', type=Path, help='release directory; or select one from the artifact root:')
    parser.add_argument('--artifact-root')
    parser.add_argument('--publication')
    parser.add_argument('--profile')
    parser.add_argument('--revision', help='full BookWorks source commit')


def selected(args, style='original-html'):
    if args.release:
        require(not (args.publication or args.profile or args.revision or args.artifact_root),
                'Use --release or the artifact root selection, not both')
        require(args.release.is_dir(), f'Release directory missing: {args.release}')
        return args.release.resolve()
    return resolve(artifact_root(args.artifact_root), args.publication, args.profile, args.revision, style)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Print the directory of one release')
    add_selection(parser)
    parser.add_argument('--style', choices=sorted(STYLES), default='original-html')
    args = parser.parse_args(argv)
    print(selected(args, args.style))


if __name__ == '__main__':
    try:
        main()
    except ReleaseError as error:
        sys.exit(f'Refused: {error}')
