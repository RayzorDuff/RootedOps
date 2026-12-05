#!/usr/bin/env python3
"""Native synthetic hosted-provider acceptance. No live inference without --live."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from mac_ai.safety import qualify_sandbox


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider', choices=('opencode-hosted-free', 'openrouter-free', 'groq-free', 'runcrate-free'), required=True)
    parser.add_argument('--model', required=True, help='exact model selected from doctor catalog')
    parser.add_argument('--live', action='store_true', help='authorize three bounded synthetic free-inference tasks')
    args = parser.parse_args()
    if sys.platform != 'darwin':
        parser.error('This acceptance requires native macOS')
    binary = shutil.which('mac-ai-handoff')
    if not binary:
        parser.error('Install mac-ai-handoff first')
    with tempfile.TemporaryDirectory(prefix='mac-ai-acceptance-') as temp:
        root = Path(temp).resolve()
        (root / 'workspace').mkdir()
        (root / 'state').mkdir()
        for write in (False, True):
            print(json.dumps({'write': write, 'native_security_checks': qualify_sandbox(root, root / 'workspace', write=write)}))
        if not args.live:
            print('Native security probes passed. No inference dispatched; use --live for synthetic provider acceptance.')
            return 0
        repo = root / 'synthetic'
        repo.mkdir()
        env = {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
        def git(*argv):
            subprocess.run(['git', '-C', str(repo), *argv], env=env, check=True, capture_output=True)
        git('init', '-q')
        (repo / 'fixture.py').write_text('def add(a, b):\n    return a - b\n')
        (repo / 'test_fixture.py').write_text('import unittest\nfrom fixture import add\nclass TestAdd(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n')
        git('add', '.')
        git('-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid', 'commit', '-qm', 'Synthetic fixture')
        tasks = [
            (['--prompt', 'Respond exactly MAC_AI_TEXT_OK'], 'MAC_AI_TEXT_OK'),
            (['--allow-tools', '--prompt', 'Use the shell tool to run pwd, then report MAC_AI_SHELL_OK.'], 'MAC_AI_SHELL_OK'),
            (['--allow-tools', '--authorization-mode', 'workspace-write', '--scope', 'fixture.py', '--scope', 'test_fixture.py',
              '--validate', 'python3 -m unittest test_fixture.py',
              '--prompt', 'Fix add() in fixture.py to pass test_fixture.py. Run the test, then report MAC_AI_EDIT_OK.'], 'MAC_AI_EDIT_OK'),
        ]
        for extra, expected in tasks:
            result = subprocess.run([binary, 'run', 'synthetic', '--workspace', str(root),
                        '--provider', args.provider, '--model', args.model, '--approve-disclosure',
                        '--allow-unknown-allowance', '--beneficiary', 'rootedops-shared-rooted-psyche',
                        '--max-requests', '6', '--max-tokens', '200000', '--timeout', '180', '--json', *extra],
                        text=True, capture_output=True)
            # Print metadata/report paths only; provider text remains private.
            sys.stderr.write(result.stderr)
            if result.returncode:
                print('Synthetic provider acceptance failed; return the generated Markdown report.')
                return result.returncode
            data = json.loads(result.stdout)
            if not any(expected in message for message in data.get('messages', [])):
                print('Expected synthetic result was not returned')
                return 1
            receipt = data['receipt']
            if '--allow-tools' in extra and not (receipt.get('tool_status') or {}).get('succeeded'):
                print('No observed successful tool event; acceptance failed')
                return 1
            if '--validate' in extra and not receipt['workspace_evidence'].get('changed_files'):
                print('No observed edit; acceptance failed')
                return 1
            print(json.dumps({'stage': expected, 'exit_code': 0, 'report': data['report_path']}))
    print('Synthetic text, shell and scoped edit acceptance passed. No production integration was exercised.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
