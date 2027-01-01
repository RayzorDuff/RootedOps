#!/usr/bin/env python3
"""Check, stage, preview, adopt, promote or roll back one approved BookWorks original-HTML publication.

The release is validated here. bookworks_original_html.php then does all WordPress work in one locked process.
No mode publishes, unpublishes, renames or recreates an existing page.
"""
import argparse
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bookworks_release as releases  # noqa: E402
from bookworks_release import ReleaseError, matches, require  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'scripts/bookworks_original_html.php'
PLUGIN = ROOT / 'wordpress/plugins/bookworks-original-html/bookworks-original-html.php'
MODES = ('check', 'stage', 'preview', 'adopt', 'promote', 'rollback')


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    parser.add_argument('--mode', choices=MODES, default='check')
    releases.add_selection(parser)
    parser.add_argument('--key', help='rollback without a release: PUBLICATION:PROFILE, with --slug')
    parser.add_argument('--slug')
    parser.add_argument('--page-id', type=int, help='refuse unless this is the page; required by adopt')
    parser.add_argument('--live-sha', help='adopt: checksum of the HTML now being served, as check prints it')
    parser.add_argument('--to-sha', help='rollback: checksum of an earlier version, as check prints it')
    parser.add_argument('--update-plugin', action='store_true',
                        help='stage or preview: replace an installed renderer that differs from this checkout')
    parser.add_argument('--offline', action='store_true', help='check: validate the release without contacting WordPress')
    parser.add_argument('--operator', default=os.environ.get('SUDO_USER') or getpass.getuser(), help='recorded in the page history')
    # Passed by the deploy.sh inside a release (BOOKWORKS_DEPLOY_COMMAND).
    parser.add_argument('--style', default='original-html', help=argparse.SUPPRESS)
    parser.add_argument('--script', default='', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    require(args.style == 'original-html' and not args.script, 'This program deploys only the original-html style')
    require(matches(r'[A-Za-z0-9._@-]{1,64}', args.operator), 'Invalid --operator')
    require((args.mode == 'rollback') == bool(args.to_sha), 'Use --to-sha with rollback, and only there')
    require((args.mode == 'adopt') == bool(args.live_sha), 'Use --live-sha with adopt, and only there')
    require(args.mode != 'adopt' or args.page_id, 'adopt needs --page-id')
    require(not args.update_plugin or args.mode in ('stage', 'preview'), '--update-plugin belongs to stage or preview')
    require(not args.offline or args.mode == 'check', '--offline belongs to check')
    for value in (args.to_sha, args.live_sha):
        require(value is None or matches(releases.SHA256, value), 'Use a full SHA-256 checksum')
    if args.key or args.slug:
        require(args.mode == 'rollback' and args.key and args.slug and not (args.release or args.publication),
                'Use --key and --slug together, only for rollback, instead of a release')
        require(matches(f'{releases.NAME}:{releases.NAME}', args.key) and matches(releases.NAME, args.slug), 'Invalid --key or --slug')
    return args


def run(argv=None):
    args = parse(argv)
    html = b''
    if args.key:
        identity = {'key': args.key, 'slug': args.slug}
    else:
        identity, html = releases.validate_original_html(releases.selected(args))
        print(f"Approved release: {identity['key']} {identity['source_commit']} -> /{identity['slug']}/ sha256={identity['sha256']}")
        if identity['relative_references']:
            print('WARNING: only the HTML file is served; these relative files will be missing: '
                  + ', '.join(identity['relative_references'][:10]), file=sys.stderr)
    if args.offline:
        print('The release is valid. WordPress was not contacted.')
        return 0
    request = {**{k: identity.get(k) for k in ('key', 'slug', 'source_commit', 'sha256', 'approval_sha256', 'title')},
               'mode': args.mode, 'page_id': args.page_id, 'live_sha': args.live_sha, 'to_sha': args.to_sha,
               'update_plugin': args.update_plugin, 'operator': args.operator, 'plugin': PLUGIN.read_text()}
    container = os.environ.get('BOOKWORKS_WORDPRESS_CONTAINER', 'docker-rootedpsyche-wordpress-1')
    # The helper travels as an argument and the HTML on stdin, so nothing is left in the container.
    helper = HELPER.read_text().removeprefix('<?php')
    command = ['sudo', 'docker', 'exec', '-i', container, 'php', '-r', helper, '--', json.dumps(request)]
    return subprocess.run(command, input=html if args.mode in ('stage', 'preview', 'promote') else b'').returncode


if __name__ == '__main__':
    try:
        sys.exit(run())
    except ReleaseError as error:
        sys.exit(f'Refused: {error}')
