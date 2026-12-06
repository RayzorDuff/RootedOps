"""One bounded OpenCode execution engine for explicitly approved free gateways.

Only the parent owns a provider credential. A loopback gateway validates every
request; the sandboxed client and shell cannot contact provider APIs directly.
"""
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid

import ollama_handoff
from .providers import ProviderAdapter, DoctorReport
from .schema import (AllowanceState, AuthProfile, ContractError, ExecutionReceipt, utc_now_iso)
from .providers import ExecutionOutcome
from .safety import (safe_directory, atomic_private, export_source, file_inventory, sandbox_command,
                     qualify_sandbox, qualify_ripgrep_sandbox, LoopbackHTTPServer, python_executables)
from .runtime import private_server, private_diagnostics, RuntimeFailure, category, stage_ripgrep

GROQ_MODEL = 'openai/gpt-oss-120b'
RUNCRATE_MODEL = 'deepseek-ai/DeepSeek-V4.1-Flash'


def runcrate_key():
    if os.environ.get('MAC_AI_RUNCRATE_FREE_TIER') != 'confirmed':
        raise ContractError('Confirm Runcrate free allowance, Extra usage disabled and no funded balance; set MAC_AI_RUNCRATE_FREE_TIER=confirmed')
    key = os.environ.get('MAC_AI_RUNCRATE_KEY')
    if not key or not key.strip():
        raise ContractError('Set MAC_AI_RUNCRATE_KEY explicitly')
    return key


def groq_key():
    # Account billing status is not exposed by the model catalog. Require an
    # explicit operator attestation, never infer free eligibility from a key.
    if os.environ.get('MAC_AI_GROQ_FREE_TIER') != 'confirmed':
        raise ContractError('Confirm Groq Free plan and set MAC_AI_GROQ_FREE_TIER=confirmed for this run')
    key = os.environ.get('MAC_AI_GROQ_KEY')
    if not key or not key.strip():
        raise ContractError('Set MAC_AI_GROQ_KEY explicitly')
    return key


ENDPOINTS = {
    'runcrate-free': ('api.runcrate.ai', '/v1/models', '/v1/chat/completions', 'MAC_AI_RUNCRATE_KEY'),
    'groq-free': ('api.groq.com', '/openai/v1/models', '/openai/v1/chat/completions', 'MAC_AI_GROQ_KEY'),
    'openrouter-free': ('openrouter.ai', '/api/v1/models', '/api/v1/chat/completions', 'MAC_AI_OPENROUTER_KEY'),
    'opencode-hosted-free': ('opencode.ai', '/inference/v1/models', '/inference/openai/v1/chat/completions', None),
}


def request_json(host, path, *, body=None, headers=None, timeout=15):
    conn = http.client.HTTPSConnection(host, timeout=timeout)
    try:
        conn.request('POST' if body is not None else 'GET', path,
                     json.dumps(body) if body is not None else None,
                     {'Content-Type': 'application/json', **(headers or {})})
        response = conn.getresponse()
        raw = response.read(8_000_001)
        if len(raw) > 8_000_000:
            raise ContractError('Provider response exceeds size limit')
        if response.status != 200:
            # Do not return response text, headers, tokens or user input.
            raise ContractError(f'Provider HTTP {response.status}')
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ContractError('Invalid provider object')
        return data
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ContractError('Provider request or schema verification failed') from exc
    finally:
        conn.close()


def zero(value):
    try:
        return not isinstance(value, bool) and Decimal(str(value)).is_finite() and Decimal(str(value)) == 0
    except InvalidOperation:
        return False


def qualify_model(provider, item):
    """Require explicit zero prices, no nonzero ancillary charges, and tool metadata."""
    name = item.get('id')
    if not isinstance(name, str) or not name or any(x in name for x in ('latest', 'auto', '~')):
        return None
    if provider == 'runcrate-free':
        if name != RUNCRATE_MODEL or item.get('free_tier') is not True:
            return None
        # The published model supports long context; deliberately constrain
        # initial qualification to 16K rather than assume catalog schema.
        context = item.get('context_length', item.get('context_window', 16384))
        if type(context) is not int or context < 1:
            return None
        return {'name': name, 'tools': True, 'context': min(context, 16384),
                'zero_price': None, 'free_tier_attestation_required': True}
    if provider == 'groq-free':
        # Exact documented local-function-capable model; catalog availability
        # is not a price quote. The operator must attest the account Free plan.
        context = item.get('context_window')
        if name != GROQ_MODEL or item.get('active') is not True or type(context) is not int or context < 1:
            return None
        return {'name': name, 'tools': True, 'context': context,
                'zero_price': None, 'free_tier_attestation_required': True}
    if provider == 'openrouter-free':
        prices = item.get('pricing', {})
        if not name.endswith(':free') or not all(zero(prices.get(k)) for k in ('prompt', 'completion')):
            return None
        if not all(zero(v) for v in prices.values()):
            return None
        tools = 'tools' in item.get('supported_parameters', [])
        context = item.get('context_length', 0)
    else:
        cost = item.get('cost', {})
        text = cost.get('text', {})
        if cost.get('multipliers') or item.get('type', 'chat') != 'chat':
            return None
        if not all(zero(text.get(k, {}).get('price')) for k in ('input', 'output')):
            return None
        cache = text.get('input', {}).get('cache', {})
        if not all(zero(v) for v in cache.values()) or set(cost) - {'text'}:
            return None
        tools = item.get('capabilities', {}).get('tools', {}).get('supported') is True
        context = item.get('limit', {}).get('context', 0)
    return {'name': name, 'tools': tools, 'context': context, 'zero_price': True}


def text_failure_code(detail, stage):
    """Map bounded gateway failures to stable, actionable receipt codes."""
    lowered = str(detail).lower()
    if 'request or time budget exhausted' in lowered or 'reservation budget' in lowered:
        return 'local-request-budget-exhausted'
    if 'http 429' in lowered:
        return 'upstream-rate-limit'
    if 'http 413' in lowered or 'context' in lowered:
        return 'upstream-context-rejection'
    if 'http 402' in lowered:
        return 'upstream-allowance-exhausted'
    if 'http 401' in lowered or 'http 403' in lowered:
        return 'upstream-authentication'
    if 'parent credential required' in lowered or 'set mac_ai_' in lowered:
        return 'credential-missing'
    if 'free plan' in lowered or 'free allowance' in lowered or 'free tier' in lowered:
        return 'free-tier-attestation-required'
    if 'exact approved model' in lowered or 'model is not currently available' in lowered:
        return 'model-unavailable'
    if 'model identity mismatch' in lowered or 'unapproved model' in lowered:
        return 'model-identity-mismatch'
    if 'schema' in lowered or 'choice' in lowered or 'empty text completion' in lowered:
        return 'provider-schema-error'
    if stage == 'provider-inference':
        return 'provider-request-failed'
    return 'text-preflight-failed'


def discover(provider):
    host, catalog, _, _ = ENDPOINTS[provider]
    if provider == 'runcrate-free':
        runcrate_key()  # Public catalog is not account billing verification.
    data = (request_json(host, catalog, headers={'Authorization': 'Bearer ' + groq_key()})
            if provider == 'groq-free' else request_json(host, catalog))
    items = data.get('data')
    if not isinstance(items, list):
        raise ContractError('Provider model catalog unavailable')
    return [m for item in items if isinstance(item, dict) and (m := qualify_model(provider, item))]


class BudgetGateway:
    """Allow one model and path; no redirects, fallback models or arbitrary URLs."""
    def __init__(self, provider, model, *, max_requests, max_tokens, deadline, key=None):
        if provider == 'groq-free' and (model != GROQ_MODEL or not key):
            raise ContractError('Groq requires the exact approved model and parent credential')
        if provider == 'runcrate-free' and (model != RUNCRATE_MODEL or not key):
            raise ContractError('Runcrate requires the exact approved model and parent credential')
        self.provider, self.model = provider, model
        self.max_requests, self.max_tokens = max_requests, max_tokens
        self.deadline, self.key = deadline, key
        self.requests = self.reserved = 0
        self.bearer = secrets.token_hex(32)
        self.lock = threading.Lock()
        self.failure = None

    def dispatch(self, path, body, headers):
        with self.lock:
            if path != '/v1/chat/completions' or headers.get('Authorization') != 'Bearer ' + self.bearer:
                raise ContractError('Gateway path or authorization refused')
            if body.get('model') != self.model or 'models' in body or 'route' in body:
                raise ContractError('Unapproved model or routing refused')
            if self.provider in ('groq-free', 'runcrate-free') and self.failure:
                raise ContractError(self.failure)
            if self.requests >= self.max_requests or time.monotonic() >= self.deadline:
                raise ContractError('Request or time budget exhausted')
            # Reserve an upper bound for text input tokens using UTF-8 bytes, plus
            # the entire output cap. Every retry consumes a new reservation.
            encoded = json.dumps(body, ensure_ascii=False).encode()
            output_cap = min(1024 if self.provider == 'groq-free' else 4096,
                             self.max_tokens - self.reserved - len(encoded))
            if output_cap < 1:
                raise ContractError('Token reservation budget exhausted')
            self.requests += 1
            self.reserved += len(encoded) + output_cap
            allowed = {'model', 'messages', 'tools', 'tool_choice', 'temperature', 'top_p',
                       'stop', 'seed', 'presence_penalty', 'frequency_penalty', 'parallel_tool_calls'}
            body = {k: v for k, v in body.items() if k in allowed}
            messages = body.get('messages', [])
            if not isinstance(messages, list):
                raise ContractError('Text messages required')
            for message in messages:
                if not isinstance(message, dict):
                    raise ContractError('Invalid text message')
                content = message.get('content')
                if content is not None and not isinstance(content, str):
                    if not isinstance(content, list) or any(not isinstance(p, dict) or p.get('type') != 'text'
                                                          or not isinstance(p.get('text'), str) for p in content):
                        raise ContractError('Only text inference is approved')
            if self.provider in ('groq-free', 'runcrate-free'):
                tools = body.get('tools', [])
                if not isinstance(tools, list) or any(
                        not isinstance(t, dict) or t.get('type') != 'function'
                        or not isinstance(t.get('function'), dict) for t in tools):
                    raise ContractError('Provider permits local function tools only')
            body['stream'] = False
            body['max_tokens'] = output_cap
            for forbidden in ('max_completion_tokens', 'plugins', 'web_search_options', 'transforms', 'provider', 'user'):
                body.pop(forbidden, None)
            if self.provider == 'openrouter-free':
                body['provider'] = {'allow_fallbacks': False, 'require_parameters': True,
                                    'max_price': {'prompt': 0, 'completion': 0}}
            if self.provider == 'groq-free':
                body['max_completion_tokens'] = body.pop('max_tokens')
            host, _, endpoint, _ = ENDPOINTS[self.provider]
            upstream_headers = {}
            if self.key:
                upstream_headers['Authorization'] = 'Bearer ' + self.key
            # Preserve native client attribution; do not synthesize free-tier headers.
            if self.provider == 'opencode-hosted-free':
                upstream_headers.update({k: v for k, v in headers.items()
                                         if k.lower().startswith('x-opencode-') or k.lower() == 'user-agent'})
            try:
                result = request_json(host, endpoint, body=body, headers=upstream_headers,
                                      timeout=max(1, min(60, self.deadline - time.monotonic())))
            except ContractError as exc:
                self.failure = str(exc)
                raise
            actual = result.get('model')
            approved_response_ids = {self.model}
            if self.provider == 'openrouter-free':
                approved_response_ids.add(self.model.removesuffix(':free'))
            if actual not in approved_response_ids:
                self.failure = 'Provider model identity mismatch'
                raise ContractError('Provider returned an unapproved model identity')
            return result

    def complete_text(self, messages):
        """Admit one text-only completion through the parent-held provider path.

        This method deliberately has no agent, tool schema, local HTTP listener,
        or fallback route. It shares the same exact-model and request budget as
        the sandboxed OpenCode gateway.
        """
        body = {'model': self.model, 'messages': messages}
        result = self.dispatch('/v1/chat/completions', body,
                               {'Authorization': 'Bearer ' + self.bearer})
        choices = result.get('choices')
        if not isinstance(choices, list) or len(choices) != 1:
            raise ContractError('Provider schema error: expected one completion choice')
        message = choices[0].get('message') if isinstance(choices[0], dict) else None
        content = message.get('content') if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ContractError('Provider returned an empty text completion')
        return content

    @contextmanager
    def serve(self):
        gateway = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 2_000_000 or self.headers.get('Content-Encoding'):
                        raise ContractError('Invalid request size or encoding')
                    self.connection.settimeout(5)
                    body = json.loads(self.rfile.read(size))
                    if not isinstance(body, dict):
                        raise ContractError('Invalid request body')
                    data = gateway.dispatch(self.path, body, self.headers)
                    payload = json.dumps(data).encode()
                    stream = body.get('stream') is True
                    if stream:
                        choice=data['choices'][0]
                        delta=choice['message']
                        if delta.get('tool_calls'):
                            delta={**delta,'tool_calls':[{**call,'index':i} for i,call in enumerate(delta['tool_calls'])]}
                        chunk={'id':data.get('id','chatcmpl-mac-ai'),'object':'chat.completion.chunk',
                               'created':data.get('created',0),'model':data['model'],
                               'choices':[{'index':0,'delta':delta,'finish_reason':None}]}
                        finish={**chunk,'choices':[{'index':0,'delta':{},'finish_reason':choice.get('finish_reason','stop')}],
                                'usage':data.get('usage',{})}
                        payload=('data: '+json.dumps(chunk)+'\n\ndata: '+json.dumps(finish)+'\n\ndata: [DONE]\n\n').encode()
                    self.send_response(200)
                except (ContractError, ValueError, OSError) as exc:
                    stream = False
                    gateway.failure = str(exc) if isinstance(exc, ContractError) else 'Invalid gateway request'
                    payload = json.dumps({'error': {'message': 'Mac AI gateway refused request'}}).encode()
                    self.send_response(403)
                self.send_header('Content-Type', 'text/event-stream' if stream else 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
        server = LoopbackHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def opencode_config(provider, model, port, bearer, context, tools, write):
    identity = 'opencode' if provider == 'opencode-hosted-free' else 'rootedops-free'
    permissions = [{'action': '*', 'resource': '*', 'effect': 'deny'}]
    if tools:
        permissions += [{'action': a, 'resource': '*', 'effect': 'allow'} for a in ('read', 'glob', 'grep', 'shell')]
    if write:
        permissions += [{'action': 'edit', 'resource': '*', 'effect': 'allow'}]
    config = {
        '$schema': 'https://opencode.ai/config.json', 'model': f'{identity}/{model}',
        'small_model': f'{identity}/{model}',
        'update': 'disable', 'snapshots': False, 'formatter': False,
        'permissions': permissions,
        'policies': [{'action': 'provider.use', 'resource': '*', 'effect': 'deny'},
                     {'action': 'provider.use', 'resource': identity, 'effect': 'allow'},
                     *[{'action': a, 'resource': '*', 'effect': 'deny'} for a in
                       ('mcp.use', 'plugin.use', 'skill.use', 'websearch.use')]],
        'providers': {identity: {
            'package': '@opencode/ai/providers/openai/chat',
            'settings': {'baseURL': f'http://127.0.0.1:{port}/v1', 'apiKey': bearer,
                         'encoding': 'none', 'timeout': 60000},
            'models': {model: {'name': model, 'capabilities': {'tools': True, 'input': ['text'], 'output': ['text']}, 'limit': {'context': context, 'output': 4096}}},
        }},
    }
    return identity, config


def parse_partial_events(raw):
    """Best-effort extraction of session_id and tool_status even when execution fails."""
    sessions = set()
    tools = {'attempted': 0, 'succeeded': 0, 'failed': 0, 'denied': 0}
    for line in (raw.decode('utf-8', errors='replace') if isinstance(raw, bytes) else raw).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get('sessionID'):
            sessions.add(event['sessionID'])
        if event.get('type') == 'tool_use':
            tools['attempted'] += 1
            status = (event.get('part') or {}).get('state', {}).get('status')
            if status == 'completed':
                tools['succeeded'] += 1
            elif status == 'denied':
                tools['denied'] += 1
            else:
                tools['failed'] += 1
    return (sessions.pop() if len(sessions) == 1 else None), tools


def summarize_partial_events(raw):
    """Keep bounded partial text and safe tool-name/status evidence after failure."""
    text, tools = [], []
    source = raw.decode('utf-8', errors='replace') if isinstance(raw, bytes) else str(raw)
    for line in source.splitlines()[:4096]:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        part = event.get('part') or {}
        if not isinstance(part, dict):
            part = {}
        if event.get('type') == 'text' and isinstance(part.get('text'), str):
            text.append(part['text'][:16_000])
        if event.get('type') == 'tool_use' and len(tools) < 128:
            state = (part.get('state') or {}).get('status')
            name = part.get('tool') or part.get('name')
            if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', name):
                name = 'unknown'
            if state not in ('completed', 'denied', 'error', 'failed', 'running'):
                state = 'unknown'
            tools.append({'tool': name, 'status': state})
    return {'text': '\n'.join(text)[:64_000], 'tools': tools}


def successful_response_failure(messages, tool_status):
    """Fail closed when exit-zero output is empty or tool execution was incomplete."""
    if tool_status.get('denied', 0):
        return 'sandbox-denied-action'
    if tool_status.get('failed', 0):
        return 'tool-execution-failed'
    if not any(isinstance(message, str) and message.strip() for message in messages):
        return 'empty-response'
    return None


def parse_events(raw, allow_tools):
    messages, sessions = [], set()
    tools = {'attempted': 0, 'succeeded': 0, 'failed': 0, 'denied': 0}
    finished = False
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError as exc:
            raise ContractError('Invalid OpenCode JSON event') from exc
        if not isinstance(event, dict):
            raise RuntimeFailure('configuration','The client emitted an invalid event envelope.')
        if event.get('type') == 'error':
            raise RuntimeFailure(category(line if isinstance(line,bytes) else line.encode()),
                                 'Inspect bounded private client diagnostics for the structured error.')
        if event.get('sessionID'):
            sessions.add(event['sessionID'])
        part = event.get('part', {})
        kind = event.get('type')
        if kind == 'text' and isinstance(part.get('text'), str):
            messages.append(part['text'])
        if kind == 'step_finish':
            finished = part.get('reason') == 'stop'
        if kind == 'tool_use':
            if not allow_tools:
                raise ContractError('Unauthorized tool event')
            tools['attempted'] += 1
            status = part.get('state', {}).get('status')
            tools['succeeded' if status == 'completed' else 'denied' if status == 'denied' else 'failed'] += 1
    if not finished or len(sessions) != 1:
        raise ContractError('OpenCode did not report one completed session')
    return messages, sessions.pop(), tools


class HostedOpenCodeAdapter(ProviderAdapter):
    def __init__(self, capability):
        self._capability = capability
    @property
    def capability(self):
        return self._capability
    def doctor(self, request):
        try:
            models = discover(self.capability.provider_id)
            selected = next((m for m in models if m['name'] == request.model), None) if request.model else None
            if request.model and not selected:
                raise ContractError('Exact model is not currently approved or available')
            if request.execution_mode == 'text-only':
                provider = self.capability.provider_id
                key_name = ENDPOINTS[provider][3]
                if key_name == 'MAC_AI_GROQ_KEY':
                    groq_key()
                elif key_name == 'MAC_AI_RUNCRATE_KEY':
                    runcrate_key()
                elif key_name and not os.environ.get(key_name):
                    raise ContractError(f'Parent credential required: {key_name}')
                summary = ('Exact model and parent credential/catalog are ready for direct text-only execution; native provider inference acceptance is separate.'
                           if provider != 'opencode-hosted-free' else
                           'Exact zero-price catalog entry is available; direct endpoint authentication and inference remain unqualified.')
                return DoctorReport(provider, True, 'text-only-ready', summary,
                                    checks=('read-only', 'no-agent-tools', 'no-local-listener'),
                                    allowance=AllowanceState('unknown', 'provider-does-not-publish-remaining-free-quota').to_dict(),
                                    available_models=models)
            ready = bool(shutil.which('opencode') and os.access('/usr/bin/sandbox-exec', os.X_OK)
                         and shutil.which('rg') and selected and selected['tools'])
            summary = ('Exact model has tool capability; OpenCode, native sandbox, and ripgrep are available. Native task acceptance remains separate.'
                       if ready else
                       'Tool execution requires an exact tool-capable model, OpenCode, native sandbox, and ripgrep.')
            return DoctorReport(self.capability.provider_id, ready, 'tools-ready' if ready else 'unhealthy',
                                summary,
                                allowance=AllowanceState('unknown', 'provider-does-not-publish-remaining-free-quota').to_dict(),
                                available_models=models)
        except ContractError as exc:
            return DoctorReport(self.capability.provider_id, False, 'unhealthy', str(exc))

    def execute(self, task, authorization, eligibility):
        run_id, started, clock = str(uuid.uuid4()), utc_now_iso(), time.monotonic()
        receipt = ExecutionReceipt(run_id, task.task_id, 'opencode', task.provider_id, task.model,
                    AuthProfile(task.auth_profile, 'explicit-environment' if task.provider_id in ('openrouter-free', 'groq-free', 'runcrate-free') else 'signed-out-native-client'),
                    eligibility.to_dict(), task.execution_location,
                    AllowanceState('unknown', 'provider-does-not-publish-remaining-free-quota'),
                    authorization, 'failed', started, repository=task.repository)
        outcome = ExecutionOutcome(1, receipt)
        gateway = None
        stage = 'preflight'
        try:
            if not eligibility.eligible or authorization.mode not in ('read-only', 'workspace-write'):
                raise ContractError('Task eligibility or authorization refused')
            if not task.approve_disclosure:
                raise ContractError('Hosted disclosure requires --approve-disclosure for prompt and every exported file')
            if not task.allow_unknown_allowance:
                raise ContractError('Unknown free quota requires explicit --allow-unknown-allowance; automatic dispatch refused')
            # Text-only work is a direct parent-held completion. It does not
            # start OpenCode or grant any tool schema. It is strictly read-only.
            if not authorization.allow_tools:
                if authorization.mode != 'read-only' or task.validation_commands:
                    raise ContractError('Direct text inference requires read-only authorization and no validation commands')
                receipt.execution_agent = 'direct-text-inference'
                return self._execute_text_only(task, authorization, eligibility, receipt, outcome, clock)
            binary = shutil.which('opencode')
            if not binary:
                raise ContractError('OpenCode 2.4.4 is required')
            binary = str(Path(binary).resolve())
            if not os.access('/usr/bin/sandbox-exec', os.X_OK):
                raise ContractError('macOS sandbox-exec is required; execution fails closed')
            models = discover(task.provider_id)
            model = next((m for m in models if m['name'] == task.model.name), None)
            if not model or (authorization.allow_tools and not model['tools']):
                raise ContractError('Exact approved model with required tool capability unavailable')
            if not isinstance(model['context'], int) or model['context'] < (task.model.context_budget or 16384):
                raise ContractError('Requested context exceeds verified model capability')
            env_name = ENDPOINTS[task.provider_id][3]
            key = (runcrate_key() if task.provider_id == 'runcrate-free' else
                   groq_key() if task.provider_id == 'groq-free' else
                   (os.environ.get(env_name) if env_name else None))
            if env_name and not key:
                raise ContractError(f'Set {env_name} explicitly; existing auth stores are never read')
            run = safe_directory(Path.home() / 'Library/Application Support/RootedOps/MacAI/runs') / run_id
            run.mkdir(mode=0o700)
            work, state = run / 'workspace', run / 'state'
            work.mkdir(mode=0o700)
            state.mkdir(mode=0o700)
            staged_ripgrep = None
            if authorization.allow_tools:
                stage = 'ripgrep-runtime'
                try:
                    staged_ripgrep = stage_ripgrep(run)
                    receipt.workspace_evidence = {
                        'retained_workspace': str(work),
                        'execution_artifact_directory': str(run),
                        'source': 'committed HEAD; scoped files only',
                        'sandbox_runtime': {
                            'ripgrep_version': staged_ripgrep['version'],
                            'ripgrep_sha256': staged_ripgrep['sha256'],
                            'dependencies': [{'path': item['path'], 'load_paths': item['load_paths'],
                                             'sha256': item['sha256']}
                                            for item in staged_ripgrep['dependencies']],
                        },
                    }
                    qualify_ripgrep_sandbox(run, work, staged_ripgrep['path'], staged_ripgrep['dependencies'])
                except ContractError as exc:
                    receipt.workspace_evidence = {'preflight_failure': {
                        'stage': 'ripgrep-runtime', 'reason': str(exc),
                        'retained_workspace': str(work), 'execution_artifact_directory': str(run),
                    }}
                    raise
                stage = 'preflight'
            if task.scopes:
                export_source(Path(task.repository), work, task.scopes)
            probes = qualify_sandbox(run, work, write=authorization.mode == 'workspace-write',
                                     rg_binary=staged_ripgrep['path'] if staged_ripgrep else None,
                                     rg_dependencies=staged_ripgrep['dependencies'] if staged_ripgrep else ())
            before = file_inventory(work)
            receipt.workspace_evidence = receipt.workspace_evidence or {}
            receipt.workspace_evidence.update(retained_workspace=str(work), execution_artifact_directory=str(run),
                exported_files=sorted(before), source='committed HEAD; scoped files only', sandbox_checks=probes)
            gateway = BudgetGateway(task.provider_id, task.model.name, max_requests=task.max_requests,
                                    max_tokens=task.max_tokens, deadline=clock + task.timeout_seconds, key=key)
            with gateway.serve() as port:
                identity, config = opencode_config(task.provider_id, task.model.name, port, gateway.bearer,
                                      task.model.context_budget or 16384, authorization.allow_tools,
                                      authorization.mode == 'workspace-write')
                env = {k: v for k, v in ollama_handoff.isolated_env(str(state), task.model.name, 16384).items()
                       if k != 'OPENCODE_CONFIG_CONTENT'}
                env['OPENCODE_CONFIG_CONTENT'] = json.dumps(config)
                # Prevent startup from reading ancestor/project configuration.
                env['OPENCODE_CONFIG_DIR'] = str(state / 'config')
                if staged_ripgrep:
                    env['PATH'] = f"{Path(staged_ripgrep['path']).parent}:/usr/bin:/bin"
                stage='version-verification'
                base = sandbox_command(binary, run, work, write=authorization.mode == 'workspace-write',
                                       port=port, tools=authorization.allow_tools,
                                       rg_binary=staged_ripgrep['path'] if staged_ripgrep else None,
                                       rg_dependencies=staged_ripgrep['dependencies'] if staged_ripgrep else ())
                probe = ollama_handoff.execute([*base, '--version'], cwd=state, env=env, prompt=b'', timeout=15)
                receipt.workspace_evidence['version_exit_code']=probe.returncode
                private_diagnostics(run,'version',probe,sensitive=(gateway.bearer,task.prompt))
                if probe.returncode or probe.stdout.strip() != b'opencode v2.4.4':
                    raise RuntimeFailure('version-verification','The pinned client version could not be verified.',probe.returncode)
                stage='server-startup'
                env['OPENCODE_PRINT_LOGS']='1'
                with private_server(binary,run,work,env,gateway_port=port,tools=authorization.allow_tools,
                                    write=authorization.mode=='workspace-write',deadline=clock+task.timeout_seconds,
                                    sensitive=(gateway.bearer,task.prompt),
                                    rg_binary=staged_ripgrep['path'] if staged_ripgrep else None,
                                    rg_dependencies=staged_ripgrep['dependencies'] if staged_ripgrep else ()) as (base,client_env,url,server_port):
                    receipt.workspace_evidence.update(server_ready=True,private_server_port=server_port)
                    receipt.workspace_evidence['full_runtime_sandbox_checks']=qualify_sandbox(run,work,
                        write=authorization.mode=='workspace-write',gateway_port=port,server_port=server_port,
                        rg_binary=staged_ripgrep['path'] if staged_ripgrep else None,
                        rg_dependencies=staged_ripgrep['dependencies'] if staged_ripgrep else ())
                    stage='execution'
                    result = ollama_handoff.execute([*base, 'run', '--server', url, '--model', f'{identity}/{task.model.name}',
                                 '--agent', 'build', '--format', 'json'], cwd=work, env=client_env,
                                 prompt=task.prompt.encode(), timeout=max(1, task.timeout_seconds - (time.monotonic() - clock)))
                    receipt.child_exit_code = result.returncode
                    receipt.workspace_evidence['client_diagnostics']=private_diagnostics(run,'client',result,
                        sensitive=(gateway.bearer,client_env['OPENCODE_PASSWORD'],task.prompt))
                    if result.returncode or gateway.failure:
                        partial_sid, partial_tools = parse_partial_events(result.stdout)
                        if partial_sid:
                            receipt.backend_session_id = partial_sid
                        if partial_tools['attempted'] > 0:
                            receipt.tool_status = partial_tools
                        raise RuntimeFailure(category(result.stdout,result.stderr,'execution') if not gateway.failure else
                                             category(gateway.failure.encode(),stage='provider-transport'),
                                             'Inspect private client diagnostics and gateway counts; no provider fallback was attempted.',result.returncode)
                    outcome.messages, receipt.backend_session_id, receipt.tool_status = parse_events(result.stdout, authorization.allow_tools)
                atomic_private(run / 'findings.txt', '\n'.join(outcome.messages))
                receipt.workspace_evidence['findings_path'] = str(run / 'findings.txt')
            stage='independent-validation'
            validations = []
            for command in task.validation_commands:
                argv = shlex.split(command)
                if not argv or Path(argv[0]).name != argv[0]:
                    raise ContractError('Validation executable must be a system command name')
                executable = str(python_executables()[-1]) if argv[0] == 'python3' else shutil.which(argv[0], path='/usr/bin:/bin')
                if not executable:
                    raise ContractError('Validation executable unavailable in isolated system PATH')
                validation_base = sandbox_command(executable, run, work, write=authorization.mode == 'workspace-write',
                    tools=True, rg_binary=staged_ripgrep['path'] if staged_ripgrep else None,
                    rg_dependencies=staged_ripgrep['dependencies'] if staged_ripgrep else ())
                result = ollama_handoff.execute([*validation_base, *argv[1:]], cwd=work, env=env, prompt=b'',
                         timeout=max(1, task.timeout_seconds - (time.monotonic() - clock)))
                private_diagnostics(run,'validation-'+str(len(validations)),result,sensitive=(gateway.bearer,task.prompt))
                validations.append({'argv': argv, 'exit_code': result.returncode})
                receipt.workspace_evidence['validations']=validations
            receipt.workspace_evidence['validations'] = validations
            if any(v['exit_code'] for v in validations):
                raise ContractError('Independent validation failed')
            after = file_inventory(work)
            receipt.workspace_evidence['changed_files'] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
            receipt.workspace_evidence['inference_requests'] = gateway.requests
            receipt.workspace_evidence['reserved_text_token_bound'] = gateway.reserved
            outcome.exit_code, receipt.lifecycle_state = 0, 'completed'
        except (ContractError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            timeout = isinstance(exc, subprocess.TimeoutExpired)
            if timeout and 'run' in locals():
                private_diagnostics(run,'deadline',subprocess.CompletedProcess([],124,exc.stdout or b'',exc.stderr or b''),
                                    sensitive=((gateway.bearer if gateway else ''),task.prompt))
            outcome.exit_code = 124 if timeout else 130 if isinstance(exc, KeyboardInterrupt) else 1
            receipt.lifecycle_state = 'interrupted' if outcome.exit_code in (124, 130) else 'failed'
            detail = str(exc) if isinstance(exc, ContractError) else ''
            if stage != 'execution':
                receipt.workspace_evidence = receipt.workspace_evidence or {}
                receipt.workspace_evidence['preflight_failure'] = {
                    'stage': stage,
                    'reason': detail if isinstance(exc, ContractError) else (exc.category if isinstance(exc, RuntimeFailure) else type(exc).__name__),
                    'retained_workspace': receipt.workspace_evidence.get('retained_workspace'),
                    'execution_artifact_directory': receipt.workspace_evidence.get('execution_artifact_directory'),
                }
            if isinstance(exc, RuntimeFailure):
                receipt.child_exit_code=exc.exit_code
            receipt.error_code = (exc.category if isinstance(exc, RuntimeFailure) else
                                  stage+'-timeout' if timeout else
                                  'independent-validation' if stage=='independent-validation' else
                                  'provider_rate_limited' if 'HTTP 429' in detail else
                                  'provider_authentication_required' if any(f'HTTP {code}' in detail for code in (401, 403)) else
                                  'budget_exhausted' if 'budget exhausted' in detail else
                                  'sandbox_unavailable' if 'sandbox' in detail else
                                  'model_not_approved' if 'model' in detail.lower() else
                                  'hosted_execution_refused')
            outcome.diagnostic = str(exc) if isinstance(exc, ContractError) else 'Hosted execution interrupted or failed'
        receipt.workspace_evidence=receipt.workspace_evidence or {}
        receipt.workspace_evidence.update(inference_requests=gateway.requests if gateway else 0,
            reserved_text_token_bound=gateway.reserved if gateway else 0)
        evidence = receipt.workspace_evidence
        if gateway and gateway.failure:
            # Only expose a fixed-format numeric upstream status, never raw provider data.
            for code in (400, 401, 402, 403, 404, 408, 413, 422, 429, 500, 502, 503, 504, 529):
                if gateway.failure == f'Provider HTTP {code}':
                    evidence['upstream_http_status'] = code
                    break
        if evidence.get('retained_workspace'):
            try:
                after = file_inventory(Path(evidence['retained_workspace']))
                evidence['changed_files'] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
            except OSError:
                evidence['inspection_failed'] = True
        receipt.exit_code = outcome.exit_code
        receipt.duration_ms = round((time.monotonic() - clock) * 1000)
        return outcome

    def _execute_text_only(self, task, authorization, eligibility, receipt, outcome, clock):
        """Run explicit read-only analysis without launching an agent runtime."""
        stage = 'catalog-discovery'
        run = work = None
        gateway = None
        try:
            models = discover(task.provider_id)
            model = next((m for m in models if m['name'] == task.model.name), None)
            if not model:
                raise ContractError('Exact approved model is not currently available')
            if not isinstance(model['context'], int) or model['context'] < (task.model.context_budget or 16384):
                raise ContractError('Requested context exceeds verified model capability')
            env_name = ENDPOINTS[task.provider_id][3]
            key = (runcrate_key() if task.provider_id == 'runcrate-free' else
                   groq_key() if task.provider_id == 'groq-free' else
                   os.environ.get(env_name) if env_name else None)
            if env_name and not key:
                raise ContractError(f'Set {env_name} explicitly; existing auth stores are never read')
            run = safe_directory(Path.home() / 'Library/Application Support/RootedOps/MacAI/runs') / receipt.run_id
            run.mkdir(mode=0o700)
            work = run / 'workspace'
            work.mkdir(mode=0o700)
            if task.scopes:
                export_source(Path(task.repository), work, task.scopes)
            inventory = file_inventory(work)
            source_limit = min(1_500_000, (task.model.context_budget or 16384) * 4)
            if sum((work / relative).stat().st_size for relative in inventory) > source_limit:
                raise ContractError('Scoped source exceeds direct text context byte bound')
            prompt_parts = [task.prompt]
            if inventory:
                prompt_parts.append('\n\nApproved source files (read-only):')
                for relative in sorted(inventory):
                    path = work / relative
                    try:
                        text = path.read_text(encoding='utf-8')
                    except (UnicodeError, OSError) as exc:
                        raise ContractError('Scoped source contains unreadable or non-text content') from exc
                    prompt_parts.append(f'\n\n--- BEGIN FILE {relative} ---\n{text}\n--- END FILE {relative} ---')
            user_content = ''.join(prompt_parts)
            if len(user_content.encode('utf-8')) > source_limit:
                raise ContractError('Direct text request exceeds context byte bound')
            receipt.workspace_evidence = {
                'execution_mode': 'direct-text-only', 'retained_workspace': str(work),
                'execution_artifact_directory': str(run), 'exported_files': sorted(inventory),
                'source': 'committed HEAD; scoped files only',
                'sandbox_checks': 'not applicable; no local process or tool execution',
            }
            gateway = BudgetGateway(task.provider_id, task.model.name, max_requests=task.max_requests,
                                    max_tokens=task.max_tokens, deadline=clock + task.timeout_seconds, key=key)
            stage = 'provider-inference'
            message = gateway.complete_text([{'role': 'user', 'content': user_content}])
            atomic_private(run / 'findings.txt', message)
            receipt.workspace_evidence['findings_path'] = str(run / 'findings.txt')
            receipt.workspace_evidence['inference_requests'] = gateway.requests
            receipt.workspace_evidence['reserved_text_token_bound'] = gateway.reserved
            receipt.workspace_evidence['changed_files'] = []
            receipt.child_exit_code = 0
            outcome.messages = [message]
            outcome.exit_code, receipt.lifecycle_state = 0, 'completed'
        except (ContractError, OSError) as exc:
            outcome.exit_code, receipt.lifecycle_state = 1, 'failed'
            detail = str(exc)
            code = text_failure_code(detail, stage)
            receipt.error_code = code
            receipt.workspace_evidence = receipt.workspace_evidence or {}
            receipt.workspace_evidence['failure_stage'] = stage
            receipt.workspace_evidence['failure_classification'] = code
            for status in (400, 401, 402, 403, 404, 408, 413, 422, 429, 500, 502, 503, 504, 529):
                if f'http {status}' in detail.lower():
                    receipt.workspace_evidence['upstream_http_status'] = status
                    break
            if run:
                receipt.workspace_evidence.update(retained_workspace=str(work), execution_artifact_directory=str(run))
            outcome.diagnostic = detail
        finally:
            receipt.workspace_evidence = receipt.workspace_evidence or {}
            receipt.workspace_evidence.update(
                inference_requests=gateway.requests if gateway else 0,
                reserved_text_token_bound=gateway.reserved if gateway else 0,
            )
            receipt.exit_code = outcome.exit_code
            receipt.duration_ms = round((time.monotonic() - clock) * 1000)
        return outcome
