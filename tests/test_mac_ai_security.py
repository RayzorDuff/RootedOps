"""Adversarial contracts and real native sandbox probes; no live inference."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import http.client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from mac_ai import hosted, safety, antigravity
from mac_ai.cli import main
from mac_ai.codex import NativeCodexAdapter
from mac_ai.providers import builtin_capabilities, ExecutionOutcome
from mac_ai.schema import (TaskSpec, ModelSpec, OperationalAuthorization, ContractError,
                           ExecutionReceipt, AuthProfile, AllowanceState, utc_now_iso)
from mac_ai.eligibility import evaluate_eligibility
from mac_ai.reports import write_execution_report
import install_mac_ai_handoff as installer

MODEL = 'synthetic/coder:free'
ENTRY = {'id': MODEL, 'pricing': {'prompt': '0', 'completion': '0'},
         'context_length': 32768, 'supported_parameters': ['tools']}


class ModelAndGatewayTests(unittest.TestCase):
    def gateway(self, **kw):
        return hosted.BudgetGateway('openrouter-free', MODEL, max_requests=kw.get('requests', 2),
                max_tokens=kw.get('tokens', 20000), deadline=hosted.time.monotonic()+30, key='SYNTHETIC_KEY')

    def test_exact_price_and_capability_validation(self):
        self.assertTrue(hosted.qualify_model('openrouter-free', ENTRY)['tools'])
        for item in ({**ENTRY, 'id': 'vendor/paid'}, {**ENTRY, 'pricing': {}},
                     {**ENTRY, 'pricing': {'prompt': '0', 'completion': '0', 'request': '.01'}},
                     {**ENTRY, 'pricing': {'prompt': False, 'completion': '0'}},
                     {**ENTRY, 'id': 'vendor/latest:free'},
                     {**ENTRY, 'pricing': {'prompt': 'NaN', 'completion': '0'}}):
            self.assertIsNone(hosted.qualify_model('openrouter-free', item), item)
        opencode = {'id': 'synthetic-free', 'type': 'chat', 'limit': {'context': 32768},
                    'cost': {'text': {'input': {'price': 0}, 'output': {'price': 0}}},
                    'capabilities': {'tools': {'supported': True}}}
        self.assertTrue(hosted.qualify_model('opencode-hosted-free', opencode)['zero_price'])
        opencode['cost']['multipliers'] = {'peak': 2}
        self.assertIsNone(hosted.qualify_model('opencode-hosted-free', opencode))

    def test_gateway_rejects_paths_models_credentials_and_over_budget(self):
        gateway = self.gateway(requests=1)
        headers = {'Authorization': 'Bearer ' + gateway.bearer}
        for path, body, hdr in [('/v1/responses', {'model': MODEL}, headers),
                ('/v1/chat/completions', {'model': 'paid/model'}, headers),
                ('/v1/chat/completions', {'model': MODEL}, {}),
                ('/v1/chat/completions', {'model': MODEL, 'models': ['paid']}, headers)]:
            with self.assertRaises(ContractError):
                gateway.dispatch(path, body, hdr)
        with patch.object(hosted, 'request_json', return_value={'model': MODEL}) as upstream:
            gateway.dispatch('/v1/chat/completions', {'model': MODEL, 'messages': []}, headers)
            kwargs = upstream.call_args.kwargs
            self.assertFalse(kwargs['body']['provider']['allow_fallbacks'])
            self.assertEqual(kwargs['body']['provider']['max_price'], {'prompt': 0, 'completion': 0})
            self.assertFalse(kwargs['body']['stream'])
            with self.assertRaises(ContractError):
                gateway.dispatch('/v1/chat/completions', {'model': MODEL}, headers)
        self.assertEqual(gateway.requests, 1)

    def test_real_loopback_http_and_concurrent_reservations(self):
        gateway = self.gateway(requests=2)
        with patch.object(hosted, 'request_json', return_value={'model': MODEL}), gateway.serve() as port:
            def call():
                c = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                c.request('POST', '/v1/chat/completions', json.dumps({'model': MODEL}),
                          {'Authorization': 'Bearer ' + gateway.bearer, 'Content-Type': 'application/json'})
                response = c.getresponse()
                result = response.status
                response.read()
                c.close()
                return result
            with ThreadPoolExecutor(max_workers=4) as pool:
                statuses = list(pool.map(lambda _: call(), range(4)))
        self.assertEqual(sorted(statuses), [200, 200, 403, 403])
        self.assertEqual(gateway.requests, 2)

    def test_v2_profile_isolated_and_exact(self):
        identity, config = hosted.opencode_config('openrouter-free', MODEL, 1234, 'ephemeral', 16384, True, False)
        self.assertNotIn('provider', config)
        self.assertEqual(config['small_model'], f'{identity}/{MODEL}')
        self.assertEqual(list(config['providers'][identity]['models']), [MODEL])
        self.assertEqual(config['policies'][0], {'action': 'provider.use', 'resource': '*', 'effect': 'deny'})
        self.assertNotIn({'action': 'edit', 'resource': '*', 'effect': 'allow'}, config['permissions'])

    def test_doctor_separates_direct_text_from_tool_runtime_prerequisites(self):
        from mac_ai.hosted import HostedOpenCodeAdapter
        from mac_ai.providers import DoctorRequest, builtin_capabilities
        cap = next(item for item in builtin_capabilities() if item.provider_id == 'openrouter-free')
        adapter = HostedOpenCodeAdapter(cap)
        with (patch.object(hosted, 'discover', return_value=[{'name': MODEL, 'tools': False, 'context': 32768}]),
              patch.object(hosted.shutil, 'which', return_value=None),
              patch.object(hosted.os, 'access', return_value=False),
              patch.dict(os.environ, {'MAC_AI_OPENROUTER_KEY': 'synthetic'}, clear=True)):
            text = adapter.doctor(DoctorRequest('openrouter-free', model=MODEL, execution_mode='text-only'))
            tools = adapter.doctor(DoctorRequest('openrouter-free', model=MODEL, execution_mode='tools'))
        self.assertTrue(text.healthy)
        self.assertEqual(text.status, 'text-only-ready')
        self.assertFalse(tools.healthy)
        self.assertEqual(tools.status, 'unhealthy')


class GroqProviderTests(unittest.TestCase):
    def test_explicit_registry_and_attestation(self):
        from mac_ai.adapters import build_default_registry
        adapter = build_default_registry().get('groq-free')
        self.assertIsInstance(adapter, hosted.HostedOpenCodeAdapter)
        with patch.dict(os.environ, {'MAC_AI_GROQ_KEY': 'synthetic'}, clear=True), patch.object(hosted, 'request_json') as req:
            with self.assertRaises(ContractError):
                hosted.discover('groq-free')
            req.assert_not_called()
        with patch.dict(os.environ, {'MAC_AI_GROQ_FREE_TIER': 'confirmed'}, clear=True), patch.object(hosted, 'request_json') as req:
            with self.assertRaises(ContractError):
                hosted.discover('groq-free')
            req.assert_not_called()

    def test_authenticated_catalog_is_not_billing_verification(self):
        entry = {'id': hosted.GROQ_MODEL, 'active': True, 'context_window': 131072}
        with patch.dict(os.environ, {'MAC_AI_GROQ_KEY': 'synthetic', 'MAC_AI_GROQ_FREE_TIER': 'confirmed'}, clear=True):
            with patch.object(hosted, 'request_json', return_value={'data': [entry, {**entry, 'id': 'other'}, {**entry, 'active': False}]}) as req:
                models = hosted.discover('groq-free')
                req.assert_called_once_with('api.groq.com', '/openai/v1/models', headers={'Authorization': 'Bearer synthetic'})
        self.assertEqual(len(models), 1)
        self.assertIsNone(models[0]['zero_price'])
        self.assertTrue(models[0]['free_tier_attestation_required'])

    def test_groq_gateway_exact_endpoint_and_stop_on_429(self):
        model = hosted.GROQ_MODEL
        gateway = hosted.BudgetGateway('groq-free', model, max_requests=4,
            max_tokens=20000, deadline=hosted.time.monotonic()+30, key='synthetic')
        headers = {'Authorization': 'Bearer ' + gateway.bearer}
        body = {'model': model, 'messages': [], 'tools': [{'type': 'function', 'function': {'name': 'test'}}]}
        with patch.object(hosted, 'request_json', return_value={'model': model}) as req:
            gateway.dispatch('/v1/chat/completions', body, headers)
            self.assertEqual(req.call_args.args, ('api.groq.com', '/openai/v1/chat/completions'))
            self.assertEqual(req.call_args.kwargs['headers'], {'Authorization': 'Bearer synthetic'})
            self.assertEqual(req.call_args.kwargs['body']['max_completion_tokens'], 1024)
            self.assertNotIn('max_tokens', req.call_args.kwargs['body'])
            self.assertFalse(req.call_args.kwargs['body']['stream'])
        with patch.object(hosted, 'request_json', side_effect=ContractError('Provider HTTP 429')) as req:
            for _ in range(2):
                with self.assertRaisesRegex(ContractError, '429'):
                    gateway.dispatch('/v1/chat/completions', body, headers)
            self.assertEqual(req.call_count, 1)
        with self.assertRaises(ContractError):
            hosted.BudgetGateway('groq-free', 'unapproved', max_requests=1,
                max_tokens=10000, deadline=hosted.time.monotonic()+30, key='synthetic')

    def test_groq_disallows_remote_tools(self):
        gateway = hosted.BudgetGateway('groq-free', hosted.GROQ_MODEL, max_requests=1,
            max_tokens=20000, deadline=hosted.time.monotonic()+30, key='synthetic')
        with patch.object(hosted, 'request_json') as req:
            with self.assertRaises(ContractError):
                gateway.dispatch('/v1/chat/completions', {'model': hosted.GROQ_MODEL,
                    'tools': [{'type': 'browser_search'}]}, {'Authorization': 'Bearer ' + gateway.bearer})
            req.assert_not_called()


class RuncrateProviderTests(unittest.TestCase):
    def test_registry_and_attestation(self):
        from mac_ai.adapters import build_default_registry
        self.assertIsInstance(build_default_registry().get('runcrate-free'), hosted.HostedOpenCodeAdapter)
        for env in ({'MAC_AI_RUNCRATE_KEY': 'synthetic'},
                    {'MAC_AI_RUNCRATE_FREE_TIER': 'confirmed'}):
            with patch.dict(os.environ, env, clear=True), patch.object(hosted, 'request_json') as req:
                with self.assertRaises(ContractError):
                    hosted.discover('runcrate-free')
                req.assert_not_called()

    def test_exact_free_catalog(self):
        entry = {'id': hosted.RUNCRATE_MODEL, 'free_tier': True}
        with patch.dict(os.environ, {'MAC_AI_RUNCRATE_KEY': 'synthetic',
                                     'MAC_AI_RUNCRATE_FREE_TIER': 'confirmed'}, clear=True):
            with patch.object(hosted, 'request_json', return_value={'data': [
                    entry, {**entry, 'free_tier': False}, {**entry, 'id': 'paid'}]}) as req:
                models = hosted.discover('runcrate-free')
                req.assert_called_once_with('api.runcrate.ai', '/v1/models')
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0]['name'], hosted.RUNCRATE_MODEL)
        self.assertEqual(models[0]['context'], 16384)
        self.assertIsNone(models[0]['zero_price'])

    def test_exact_endpoint_and_no_retry_after_overload(self):
        model = hosted.RUNCRATE_MODEL
        gateway = hosted.BudgetGateway('runcrate-free', model, max_requests=4,
            max_tokens=30000, deadline=hosted.time.monotonic()+30, key='synthetic')
        headers = {'Authorization': 'Bearer ' + gateway.bearer}
        body = {'model': model, 'messages': [], 'tools': [
            {'type': 'function', 'function': {'name': 'test'}}]}
        with patch.object(hosted, 'request_json', return_value={'model': model}) as req:
            gateway.dispatch('/v1/chat/completions', body, headers)
            self.assertEqual(req.call_args.args, ('api.runcrate.ai', '/v1/chat/completions'))
            self.assertEqual(req.call_args.kwargs['headers'], {'Authorization': 'Bearer synthetic'})
            self.assertFalse(req.call_args.kwargs['body']['stream'])
        with patch.object(hosted, 'request_json', side_effect=ContractError('Provider HTTP 529')) as req:
            for _ in range(2):
                with self.assertRaisesRegex(ContractError, '529'):
                    gateway.dispatch('/v1/chat/completions', body, headers)
            self.assertEqual(req.call_count, 1)

    def test_reject_unapproved_model_and_remote_tools(self):
        with self.assertRaises(ContractError):
            hosted.BudgetGateway('runcrate-free', 'paid', max_requests=1,
                max_tokens=10000, deadline=hosted.time.monotonic()+30, key='synthetic')
        gateway = hosted.BudgetGateway('runcrate-free', hosted.RUNCRATE_MODEL,
            max_requests=1, max_tokens=10000, deadline=hosted.time.monotonic()+30, key='synthetic')
        with patch.object(hosted, 'request_json') as req:
            with self.assertRaises(ContractError):
                gateway.dispatch('/v1/chat/completions', {'model': hosted.RUNCRATE_MODEL,
                    'tools': [{'type': 'browser_search'}]}, {'Authorization': 'Bearer ' + gateway.bearer})
            req.assert_not_called()


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = str(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        self.root = Path(self.temp)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Synthetic')
        self.git('config', 'user.email', 'synthetic@example.invalid')
        (self.repo / 'src').mkdir()
        (self.repo / 'src/file.py').write_text('committed = True\n')
        (self.repo / '.env').write_text('SYNTHETIC_SECRET=excluded')
        (self.repo / 'escape').symlink_to('/etc/passwd')
        self.git('add', '.')
        self.git('commit', '-qm', 'Synthetic fixture')
        self.work = self.root / 'work'
        self.work.mkdir(mode=0o700)
    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True)
    def test_export_uses_committed_scopes_and_no_metadata(self):
        (self.repo / 'src/file.py').write_text('uncommitted = True')
        (self.repo / 'src/untracked').write_text('not approved')
        self.assertEqual(safety.export_source(self.repo, self.work, ('src',)), 1)
        self.assertEqual((self.work / 'src/file.py').read_text(), 'committed = True\n')
        self.assertFalse((self.work / '.git').exists())
        self.assertFalse((self.work / '.env').exists())
        self.assertFalse((self.work / 'src/untracked').exists())
    def test_export_refuses_symlink_sensitive_files_and_pathspec_magic(self):
        for scope in ('escape', '.env', '../outside', ':(', '/etc', '*'):
            with self.subTest(scope=scope), self.assertRaises(ContractError):
                safety.export_source(self.repo, self.work, (scope,))
    def test_private_storage_refuses_symlink_ancestor_and_preserves_history(self):
        (self.root / 'alias').symlink_to(self.work, target_is_directory=True)
        with self.assertRaises(ContractError):
            safety.safe_directory(self.root / 'alias/reports')
        dest = self.work / 'report'
        safety.atomic_private(dest, 'original', replace=False)
        with self.assertRaises(FileExistsError):
            safety.atomic_private(dest, 'replacement', replace=False)
        self.assertEqual(dest.read_text(), 'original')
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)


class QualificationGatesTests(unittest.TestCase):
    def test_antigravity_cannot_bypass_native_identity_boundary(self):
        with self.assertRaisesRegex(ContractError, 'identity'):
            antigravity.require_qualified_identity_and_isolation()
    def test_codex_cannot_spend_subscription_allowance(self):
        cap = next(c for c in builtin_capabilities() if c.provider_id == 'openai-chatgpt')
        adapter = NativeCodexAdapter(cap)
        with patch('subprocess.run') as child, self.assertRaises(ContractError):
            adapter.execute(None, None, None)
        child.assert_not_called()
    def test_native_hosted_gate_produces_private_report_without_inference(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            repo = root / 'repo'
            (repo / '.git').mkdir(parents=True)
            with patch.dict(os.environ, {'HOME': str(Path(temp).resolve()), 'MAC_AI_REPORT_DIR': str(root / 'Reports')}), \
                 patch.object(hosted, 'discover') as discover, \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                result = main(['run', 'repo', '--workspace', temp, '--provider', 'openrouter-free',
                               '--model', MODEL, '--prompt', 'Synthetic only'])
            self.assertEqual(result, 1)
            discover.assert_not_called()
            receipts = list((root / 'Library/Logs/rootedops').glob('*.json'))
            data = json.loads(receipts[0].read_text())
            self.assertIsNotNone(data['continuation_record'])
            self.assertTrue((root / 'Reports/latest.md').exists())
    @unittest.skipUnless(sys.platform == 'darwin', 'Real macOS sandbox required')
    def test_native_negative_security_probes(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp).resolve()
            (run / 'workspace').mkdir()
            (run / 'state').mkdir()
            for write in (False, True):
                results = safety.qualify_sandbox(run, run / 'workspace', write=write)
                self.assertEqual(len(results), 5)



class NativeGatewayTests(unittest.TestCase):
    @unittest.skipUnless(
        sys.platform == "darwin",
        "Real macOS sandbox required",
    )
    def test_native_gateway_port_is_allowed_and_other_port_denied(self):
        from http.server import HTTPServer, BaseHTTPRequestHandler

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"SYNTHETIC_GATEWAY_OK")

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve()
            work = run / "workspace"
            state = run / "state"
            work.mkdir()
            state.mkdir()

            allowed = HTTPServer(("127.0.0.1", 0), Handler)
            denied = HTTPServer(("127.0.0.1", 0), Handler)

            servers = [allowed, denied]
            threads = []

            try:
                for server in servers:
                    thread = threading.Thread(
                        target=server.serve_forever,
                        daemon=True,
                    )
                    thread.start()
                    threads.append(thread)

                base = safety.sandbox_command(
                    "/usr/bin/nc",
                    run,
                    work,
                    port=allowed.server_port,
                    tools=False,
                )

                def request(port):
                    return subprocess.run(
                        [
                            *base,
                            "-G", "2",
                            "-w", "2",
                            "127.0.0.1",
                            str(port),
                        ],
                        cwd=state,
                        env={
                            "HOME": str(state),
                            "PATH": "/usr/bin:/bin",
                        },
                        input=bytes([13, 10]).join([
                            b"GET / HTTP/1.0",
                            b"Host: localhost",
                            b"",
                            b"",
                        ]),
                        capture_output=True,
                        timeout=5,
                    )

                result = request(allowed.server_port)
                self.assertEqual(
                    result.returncode, 0, result.stderr
                )
                self.assertIn(
                    b"SYNTHETIC_GATEWAY_OK", result.stdout
                )

                result = request(denied.server_port)
                self.assertNotEqual(result.returncode, 0)

            finally:
                for server in servers:
                    server.shutdown()
                    server.server_close()
                for thread in threads:
                    thread.join(timeout=3)


class InstallerIntegrityTests(unittest.TestCase):
    def test_installed_command_is_independent_and_corruption_fails_verification(self):
        with tempfile.TemporaryDirectory(prefix='mac-ai-$-quote-') as temp:
            root = Path(temp).resolve()
            command = installer.install_command(root / 'bin', ROOT, root / 'receipts')
            wrapper = command.read_text()
            self.assertNotIn(str(ROOT), wrapper)
            self.assertIn(ROOT.joinpath('scripts/mac_ai_handoff.py').name, wrapper)
            snapshot = root / 'share/rootedops-mac-ai'
            versions = [p for p in snapshot.iterdir() if p.is_dir()]
            self.assertEqual(len(versions), 1)
            target = versions[0] / 'scripts/mac_ai_handoff.py'
            target.write_text('corrupted')
            with self.assertRaises(installer.InstallerError):
                installer.verify_installation(root / 'bin', root / 'receipts')

    def test_installer_refuses_receipt_symlink_without_chmod_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            original = root / 'original'
            original.mkdir(mode=0o755)
            original.chmod(0o755)
            (root / 'alias').symlink_to(original, target_is_directory=True)
            with self.assertRaises(installer.InstallerError):
                installer.init_private_receipt_dir(root / 'alias/reports')
            self.assertEqual(stat.S_IMODE(original.stat().st_mode), 0o755)

class EndToEndContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = str(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        self.home = Path(self.temp)
        self.repo = self.home / 'repo'
        (self.repo / '.git').mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {'HOME': self.temp, 'MAC_AI_REPORT_DIR': str(self.home / 'Reports')}))
    def invoke(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(['run', 'repo', '--workspace', self.temp, '--prompt', 'Synthetic public fixture', '--json', *args])
        return code, json.loads(output.getvalue()), errors.getvalue()
    def test_report_failure_is_nonzero_and_durably_recorded(self):
        from mac_ai.reports import ReportError
        with patch('mac_ai.cli.write_execution_report', side_effect=ReportError('synthetic disk failure')):
            code, result, errors = self.invoke('--provider', 'openrouter-free', '--model', MODEL)
        self.assertEqual(code, 74)
        receipt = json.loads(Path(result['receipt_path']).read_text())
        self.assertEqual(receipt['error_code'], 'report_write_failed')
        self.assertEqual(receipt['continuation_record']['lifecycle_state'], 'failed')
        self.assertIn('Report failed', errors)
    def test_hosted_execution_with_real_schema_and_scoped_edit_evidence(self):
        # Functional protocol simulation only. The native probe test separately
        # exercises the real OS boundary; this test makes no security claim.
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q'], check=True)
        (self.repo / 'fixture.py').write_text('value = 1\n')
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=Synthetic', '-c',
                        'user.email=synthetic@example.invalid', 'commit', '-qm', 'fixture'], check=True)
        events = b'\n'.join(json.dumps(event).encode() for event in [
            {'type': 'tool_use', 'sessionID': 'synthetic', 'part': {'state': {'status': 'completed'}}},
            {'type': 'text', 'sessionID': 'synthetic', 'part': {'text': 'PRIVATE_SYNTHETIC_FINDING'}},
            {'type': 'step_finish', 'sessionID': 'synthetic', 'part': {'reason': 'stop'}},
        ])
        def execute(command, **kw):
            if '--version' in command:
                return subprocess.CompletedProcess(command, 0, b'opencode v2.4.4')
            if 'run' in command:
                (Path(kw['cwd']) / 'fixture.py').write_text('value = 2\n')
                return subprocess.CompletedProcess(command, 0, events)
            return subprocess.CompletedProcess(command, 0, b'')
        real_run = subprocess.run
        @contextlib.contextmanager
        def synthetic_server(binary, run, work, env, **kwargs):
            self.assertEqual(kwargs.get('rg_binary'), str(Path(run) / 'runtime' / 'tool-bin' / 'rg'))
            self.assertEqual(kwargs.get('rg_dependencies'), [])
            yield [binary], {**env, 'OPENCODE_PASSWORD': 'synthetic-session'}, 'http://127.0.0.1:12345', 12345
        @contextlib.contextmanager
        def synthetic_gateway(gateway):
            yield 41414
        with patch.object(hosted, 'private_server', synthetic_server), patch.object(hosted, 'discover', return_value=[{'name': MODEL, 'tools': True, 'context': 32768}]), \
             patch.object(hosted.BudgetGateway, 'serve', synthetic_gateway), \
             patch.object(hosted.shutil, 'which', return_value='/fixture/opencode'), \
             patch.object(hosted.os, 'access', return_value=True), \
             patch.object(hosted, 'qualify_sandbox', return_value=['synthetic-probe-replay']), \
             patch.object(hosted, 'qualify_ripgrep_sandbox', return_value=['ripgrep-glob-files','ripgrep-grep-nested','ripgrep-read-nested']) as qualify_rg, \
             patch.object(hosted, 'stage_ripgrep', side_effect=lambda run: {
                 'path': str(Path(run) / 'runtime' / 'tool-bin' / 'rg'), 'version': 'ripgrep 16.0.0',
                 'sha256': 'a' * 64, 'dependencies': []}) as stage_rg, \
             patch.object(hosted, 'sandbox_command', side_effect=lambda binary, *a, **kw: [binary]), \
             patch.object(hosted.subprocess, 'run', wraps=subprocess.run) as runner, \
             patch.object(hosted.ollama_handoff, 'execute', side_effect=execute), \
             patch.dict(os.environ, {'MAC_AI_OPENROUTER_KEY': 'synthetic-provider-key'}):
            def run(command, **kw):
                if command == ['/fixture/opencode', '--version']:
                    return subprocess.CompletedProcess(command, 0, b'opencode v2.4.4')
                return real_run(command, **kw)
            runner.side_effect = run
            code, result, errors = self.invoke('--provider', 'openrouter-free', '--model', MODEL,
                '--approve-disclosure', '--allow-unknown-allowance', '--allow-tools',
                '--authorization-mode', 'workspace-write', '--scope', 'fixture.py')
        self.assertEqual(code, 0, errors + json.dumps(result, sort_keys=True))
        receipt = result['receipt']
        self.assertEqual(receipt['workspace_evidence']['changed_files'], ['fixture.py'])
        self.assertEqual(receipt['workspace_evidence']['sandbox_runtime']['ripgrep_version'], 'ripgrep 16.0.0')
        stage_rg.assert_called_once()
        qualify_rg.assert_called_once()
        self.assertEqual((self.repo / 'fixture.py').read_text(), 'value = 1\n')
        self.assertEqual(receipt['allowance']['status'], 'unknown')
        self.assertNotIn('PRIVATE_SYNTHETIC_FINDING', Path(result['report_path']).read_text())
        self.assertNotIn('synthetic-provider-key', Path(result['receipt_path']).read_text())

    def test_hosted_missing_ripgrep_dependency_fails_before_gateway_or_inference(self):
        self.repo.joinpath('fixture.py').write_text('value = 1\n')
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=Synthetic', '-c',
                        'user.email=synthetic@example.invalid', 'commit', '-qm', 'fixture'], check=True)
        with patch.object(hosted, 'discover', return_value=[{'name': MODEL, 'tools': True, 'context': 32768}]), \
             patch.object(hosted.shutil, 'which', return_value='/fixture/opencode'), \
             patch.object(hosted.os, 'access', return_value=True), \
             patch.object(hosted, 'stage_ripgrep', side_effect=hosted.ContractError(
                 'Missing Mach-O dependency /opt/homebrew/opt/pcre2/lib/libpcre2-8.0.dylib')), \
             patch.object(hosted, 'BudgetGateway') as gateway, \
             patch.dict(os.environ, {'MAC_AI_OPENROUTER_KEY': 'synthetic-provider-key'}):
            code, result, _ = self.invoke('--provider', 'openrouter-free', '--model', MODEL,
                '--approve-disclosure', '--allow-unknown-allowance', '--allow-tools',
                '--authorization-mode', 'workspace-write', '--scope', 'fixture.py')
        self.assertEqual(code, 1)
        gateway.assert_not_called()
        evidence = result['receipt']['workspace_evidence']
        self.assertEqual(evidence['preflight_failure']['stage'], 'ripgrep-runtime')
        self.assertIn('libpcre2-8.0.dylib', evidence['preflight_failure']['reason'])
        self.assertEqual(evidence['inference_requests'], 0)

    def test_hosted_text_only_uses_parent_gateway_without_opencode_or_tools(self):
        from mac_ai.hosted import HostedOpenCodeAdapter
        from mac_ai.providers import builtin_capabilities
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q'], check=True)
        (self.repo / 'fixture.py').write_text('answer = 42\n')
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=Synthetic', '-c',
                        'user.email=synthetic@example.invalid', 'commit', '-qm', 'fixture'], check=True)
        captured = {}
        def request(host, path, *, body=None, headers=None, timeout=15):
            captured.update(host=host, path=path, body=body, headers=headers)
            return {'model': MODEL, 'choices': [{'message': {'role': 'assistant',
                    'content': 'PRIVATE_SYNTHETIC_ANALYSIS'}, 'finish_reason': 'stop'}]}
        cap = next(item for item in builtin_capabilities() if item.provider_id == 'openrouter-free')
        adapter = HostedOpenCodeAdapter(cap)
        with (patch.object(hosted, 'discover', return_value=[{'name': MODEL, 'tools': False, 'context': 32768}]),
              patch.object(hosted, 'request_json', side_effect=request),
              patch.object(hosted, 'private_server') as server,
              patch.object(hosted, 'stage_ripgrep') as stage_rg,
              patch.object(hosted, 'qualify_sandbox') as sandbox,
              patch.dict(os.environ, {'MAC_AI_OPENROUTER_KEY': 'synthetic-provider-key'})):
            code, result, errors = self.invoke('--provider', 'openrouter-free', '--model', MODEL,
                '--approve-disclosure', '--allow-unknown-allowance', '--scope', 'fixture.py')
        self.assertEqual(code, 0, errors + json.dumps(result, sort_keys=True))
        self.assertEqual(captured['host'], 'openrouter.ai')
        self.assertEqual(captured['path'], '/api/v1/chat/completions')
        self.assertNotIn('tools', captured['body'])
        self.assertEqual(captured['body']['messages'][0]['role'], 'user')
        self.assertIn('answer = 42', captured['body']['messages'][0]['content'])
        self.assertFalse(captured['body']['provider']['allow_fallbacks'])
        server.assert_not_called()
        stage_rg.assert_not_called()
        sandbox.assert_not_called()
        evidence = result['receipt']['workspace_evidence']
        self.assertEqual(evidence['execution_mode'], 'direct-text-only')
        self.assertEqual(evidence['changed_files'], [])
        self.assertEqual(result['messages'], ['PRIVATE_SYNTHETIC_ANALYSIS'])
        self.assertNotIn('PRIVATE_SYNTHETIC_ANALYSIS', Path(result['receipt_path']).read_text())

    def test_hosted_direct_text_classifies_upstream_failures_without_retry(self):
        gateway = hosted.BudgetGateway('openrouter-free', MODEL, max_requests=3,
            max_tokens=20000, deadline=hosted.time.monotonic()+30, key='synthetic')
        for status, category in ((413, 'upstream-context-rejection'),
                                 (401, 'upstream-authentication'),
                                 (429, 'upstream-rate-limit')):
            gateway.failure = None
            with patch.object(hosted, 'request_json', side_effect=ContractError(f'Provider HTTP {status}')) as request:
                with self.assertRaises(ContractError):
                    gateway.complete_text([{'role': 'user', 'content': 'bounded'}])
                request.assert_called_once()
                self.assertIn(str(status), gateway.failure)
                self.assertEqual(hosted.text_failure_code(gateway.failure, 'provider-inference'), category)
        self.assertEqual(hosted.text_failure_code('Request or time budget exhausted', 'provider-inference'),
                         'local-request-budget-exhausted')
        self.assertEqual(hosted.text_failure_code('Provider model identity mismatch', 'provider-inference'),
                         'model-identity-mismatch')
        self.assertEqual(hosted.text_failure_code('Provider schema error', 'provider-inference'),
                         'provider-schema-error')


if __name__ == '__main__':
    unittest.main()
