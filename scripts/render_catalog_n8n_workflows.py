#!/usr/bin/env python3
"""Render the canonical RootedOps catalog n8n workflows (MushroomProcess 099 automation).

The exports in ``n8n/`` are generated from this file; edit this file, then run

  python3 scripts/render_catalog_n8n_workflows.py            # rewrite n8n/RootedOps - Catalog *.json
  python3 scripts/render_catalog_n8n_workflows.py --check    # CI: fail if an export is stale

Each dispatcher calls one authenticated host endpoint and classifies the response
into exactly one outcome, visible in the n8n execution list and its custom data:

  idle       200, nothing queued (successful execution; MushroomProcess heartbeat updated)
  processed  200, requests settled; the Run Outcomes sub-workflow lists them and fails
             visibly when one needs operator attention
  backoff    200, the last Item Group refresh failed and its retry is not due yet
  busy       409, the previous run of the same endpoint is still running
  disabled   503, the environment is not authorized (failed execution, with the reason)
  failed     any other response or an unreachable endpoint (failed execution)

Successful, failed and manual executions are all retained (pruned by n8n's
EXECUTIONS_DATA_* settings), so an operator can see in n8n that automation runs.
Execution data holds the endpoint's sanitized response only: the bearer token is
an environment expression that is never resolved into stored data.

``RootedOps - Catalog Lookup`` is different: Inventory & Commerce Mapping calls its
webhook to have a refresh it just queued done now instead of at the next scheduled run.
The request carries no parameters, and MushroomProcess decides what is due, so a call
without a queued refresh reads nothing. The incoming request includes the webhook
credential, so this workflow saves no execution data. An administrator selects the
Header Auth credential in n8n before publishing; until then every call is refused.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = 'docs/engineering/decisions/catalog-request-execution.md'

CLASSIFY = r"""// Classify one endpoint response into exactly one outcome (no credentials are read or stored).
const item = $input.first().json;
const component = '%COMPONENT%';
const setOutcome = (outcome, extra = {}) => {
  try {
    $execution.customData.set('outcome', outcome);
    for (const [k, v] of Object.entries(extra)) $execution.customData.set(k, String(v).slice(0, 255));
  } catch (e) { /* custom execution data unavailable: the terminal node still names the outcome */ }
};
if (item.error) {
  const message = typeof item.error === 'string' ? item.error : (item.error.message || 'connection failed');
  setOutcome('failed', { reason: 'unreachable' });
  throw new Error(`Catalog ${component} endpoint unreachable: ${String(message).slice(0, 200)}. ` +
    'Check that its socket is started (catalog-status) and the n8n firewall rule exists.');
}
const code = Number(item.statusCode);
const body = item.body && typeof item.body === 'object' ? item.body : {};
const correlation_id = `n8n-${$execution.id}`;
if (code === 200 && body.status === 'idle') {
  setOutcome('idle');
  return [{ json: { outcome: 'idle', component, correlation_id } }];
}
if (code === 200 && body.status === 'backoff') {
  setOutcome('backoff');
  return [{ json: { outcome: 'backoff', component, correlation_id, observed_at: body.observed_at || null } }];
}
if (code === 200 && ['ok', 'attention'].includes(body.status)) {
  const count = Array.isArray(body.processed) ? body.processed.length : (body.refreshed ? 1 : 0);
  setOutcome('processed', { settled: count, status: body.status });
  return [{ json: { ...body, outcome: 'processed', http_status: code, correlation_id } }];
}
if (code === 409) {
  setOutcome('busy');
  return [{ json: { outcome: 'busy', component, correlation_id } }];
}
if (code === 503) {
  setOutcome('disabled');
  throw new Error(`Catalog ${component} endpoint is disabled: ${String(body.detail || 'not authorized').slice(0, 200)}. ` +
    'An administrator must authorize it (deploy_commerce_release_b.py enable-catalog) or unpublish this workflow.');
}
if (code === 401) {
  setOutcome('failed', { reason: 'unauthorized' });
  throw new Error(`Catalog ${component} endpoint rejected the n8n token (HTTP 401); ` +
    'the n8n environment and the endpoint projection hold different tokens.');
}
setOutcome('failed', { reason: `http_${code}` });
const detail = body.error || body.detail || body.status || 'no detail';
throw new Error(`Catalog ${component} run failed (HTTP ${code}): ${String(detail).slice(0, 300)}`);
"""

OUTCOME = r"""// One item per request the run settled; MushroomProcess or the tax metadata state holds durable state.
const run = $input.first().json;
if (run.component === 'catalog_metadata') {
  return [{ json: { component: run.component, correlation_id: run.correlation_id, status: run.status,
    trigger: run.trigger, group_count: run.group_count, snapshot_id: run.snapshot_id } }];
}
if (run.component === 'tax_metadata') {
  return [{ json: { component: run.component, correlation_id: run.correlation_id, status: run.status,
    reason: run.reason || null, refreshed: Boolean(run.refreshed), changed: Boolean(run.changed),
    cache_sha256: run.cache_sha256 || (run.cache && run.cache.cache_sha256) || null,
    valid_through: run.valid_through || (run.cache && run.cache.valid_through) || null,
    days_until_expiry: run.cache ? run.cache.days_until_expiry : null,
    alert: run.cache ? run.cache.alert : null,
    error: run.error || (run.cache && run.cache.alert && run.cache.alert.codes && run.cache.alert.codes.join(',')) || null } }];
}
const rows = (run.processed || []).map(r => ({ json: {
  component: run.component, correlation_id: run.correlation_id, request_id: r.request_id,
  request_kind: r.request_kind, ecommerce_id: r.ecommerce_id, mode: r.mode, status: r.status,
  error: r.error || null } }));
return rows.length ? rows : [{ json: { component: run.component, correlation_id: run.correlation_id,
  status: run.status, recovered: run.recovered } }];
"""

ATTENTION = r"""// Fail this execution when any request or metadata alert needs operator attention, so it is listed as an error.
const rows = $input.all().map(i => i.json);
const taxAlerts = rows.filter(r => r.component === 'tax_metadata' && ['attention', 'error', 'failed'].includes(r.status));
if (taxAlerts.length) {
  const alert = taxAlerts[0];
  const codes = (alert.alert && Array.isArray(alert.alert.codes) && alert.alert.codes.length)
    ? alert.alert.codes.join(', ') : (alert.error || alert.status);
  throw new Error(`Colorado tax administration metadata needs attention (${codes}; valid_through=${alert.valid_through || 'unknown'}, ` +
    `days_until_expiry=${alert.days_until_expiry ?? 'unknown'}). Inspect rootedops-tax-metadata.socket and checkout-tax /health.`);
}
const unsettled = rows.filter(r => ['failed', 'uncertain', 'error'].includes(r.status));
if (unsettled.length) {
  const list = unsettled.map(r => `${r.request_kind} ${r.request_id} (mapping ${r.ecommerce_id}): ${r.status}` +
    (r.error ? ` - ${String(r.error).slice(0, 160)}` : '')).join('; ');
  throw new Error(`${unsettled.length} catalog request(s) need attention in Inventory & Commerce Mapping: ${list}`);
}
return $input.all();
"""

LOOKUP_RESULT = r"""// One short state for each list. The page reads the lists themselves from MushroomProcess.
const read = name => $(name).first().json;
const state = response => {
  if (response.error) return { state: 'failed', detail: 'The catalog endpoint is unreachable or too slow.' };
  const code = Number(response.statusCode);
  const body = response.body && typeof response.body === 'object' ? response.body : {};
  if (code === 200 && body.refreshed) return { state: 'refreshed' };
  if (code === 200 && body.status === 'backoff') return { state: 'retry_later' };
  if (code === 200) return { state: 'current' };
  if (code === 409) return { state: 'running' };
  if (code === 503) return { state: 'disabled' };
  return { state: 'failed', detail: String(body.error || `HTTP ${code}`).slice(0, 200) };
};
const groups = read('HTTP - Refresh ERPNext Lists');
const lists = { item_groups: state(groups), categories: state(read('HTTP - Refresh WooCommerce Categories')) };
// The ERPNext run reports classifications it could not read without failing the Item Groups.
const warning = groups.body && groups.body.warning;
lists.tax_classifications = warning ? { state: 'failed', detail: String(warning).slice(0, 200) } : lists.item_groups;
const bad = Object.values(lists).filter(l => ['failed', 'disabled', 'retry_later'].includes(l.state)).length;
return [{ json: { status: bad ? 'partial' : 'ok', lists, correlation_id: `n8n-${$execution.id}` } }];
"""

SETTINGS = {
    'executionOrder': 'v1',
    'saveDataSuccessExecution': 'all',
    'saveDataErrorExecution': 'all',
    'saveManualExecutions': True,
    'saveExecutionProgress': False,
    'callerPolicy': 'workflowsFromSameOwner',
    'timezone': 'UTC',
}


def _node(node_id, name, kind, version, position, parameters, **extra):
    return dict(parameters=parameters, id=node_id, name=name, type=f'n8n-nodes-base.{kind}', typeVersion=version,
                position=position, **extra)


def dispatcher(wid, name, component, env_prefix, minutes, body, prefix, *,
               schedule_label=None, schedule_rule=None, http_label=None, timeout_ms=285000,
               enable_backoff=None, contract=CONTRACT):
    schedule = schedule_label or f"Schedule - Every {minutes} Minute{'s' if minutes > 1 else ''}"
    rule = schedule_rule or {'interval': [{'field': 'minutes', 'minutesInterval': minutes}]}
    http = http_label or f'HTTP - Run Catalog {component.title()} Endpoint'
    terminals = [
        ('idle', 'Idle - Nothing Queued'),
        ('processed', 'Execute - Record Run Outcome'),
        ('busy', 'Busy - Previous Run Still Active'),
    ]
    if enable_backoff is True or (enable_backoff is None and component == 'metadata'):
        terminals.append(('backoff', 'Backoff - Refresh Retry Not Due'))
    nodes = [
        _node(f'{prefix}-manual', 'Manual Trigger - Run Now (administrators)', 'manualTrigger', 1, [0, 0], {}),
        _node(f'{prefix}-schedule', schedule, 'scheduleTrigger', 1.2, [0, 220], {'rule': rule}),
        _node(f'{prefix}-http', http, 'httpRequest', 4.2, [260, 110], {
            'method': 'POST',
            'url': f'={{{{ `${{$env.{env_prefix}_URL}}/v1/run` }}}}',
            'sendHeaders': True,
            'headerParameters': {'parameters': [
                {'name': 'Authorization', 'value': f'={{{{ `Bearer ${{$env.{env_prefix}_TOKEN}}` }}}}'},
                {'name': 'X-Correlation-Id', 'value': '={{ `n8n-${$execution.id}` }}'},
            ]},
            'sendBody': True, 'specifyBody': 'json', 'jsonBody': json.dumps(body),
            'options': {'timeout': timeout_ms, 'response': {'response': {
                'fullResponse': True, 'neverError': True, 'responseFormat': 'json'}}}},
            onError='continueRegularOutput', retryOnFail=False),
        _node(f'{prefix}-classify', 'Code - Classify Run', 'code', 2, [520, 110],
              {'jsCode': CLASSIFY.replace('%COMPONENT%', component)}),
        _node(f'{prefix}-route', 'Switch - Route Outcome', 'switch', 1, [780, 110], {
            'dataType': 'string', 'value1': '={{ $json.outcome }}',
            'rules': {'rules': [{'value2': key, 'output': index} for index, (key, _) in enumerate(terminals)]},
            'fallbackOutput': -1}),
    ]
    for index, (key, label) in enumerate(terminals):
        position = [1040, index * 180]
        if key == 'processed':
            nodes.append(_node(f'{prefix}-outcome', label, 'executeWorkflow', 1, position, {
                'source': 'database', 'workflowId': 'RoCatOutcomes001', 'mode': 'each',
                'options': {'waitForSubWorkflow': True}}))
        else:
            nodes.append(_node(f'{prefix}-{key}', label, 'noOp', 1, position, {}))
    connections = {
        nodes[0]['name']: {'main': [[{'node': http, 'type': 'main', 'index': 0}]]},
        schedule: {'main': [[{'node': http, 'type': 'main', 'index': 0}]]},
        http: {'main': [[{'node': 'Code - Classify Run', 'type': 'main', 'index': 0}]]},
        'Code - Classify Run': {'main': [[{'node': 'Switch - Route Outcome', 'type': 'main', 'index': 0}]]},
        'Switch - Route Outcome': {'main': [[{'node': label, 'type': 'main', 'index': 0}] for _, label in terminals]},
    }
    settings = dict(SETTINGS, executionTimeout=300)
    return dict(id=wid, name=name, active=False, nodes=nodes, connections=connections, settings=settings,
                pinData={}, tags=[], meta={'rootedops_owner': 'RootedOps', 'rootedops_contract': contract,
                                           'rootedops_generator': 'scripts/render_catalog_n8n_workflows.py'})


def lookup():
    def call(node_id, name, env_prefix, path, body, x):
        return _node(node_id, name, 'httpRequest', 4.2, [x, 0], {
            'method': 'POST',
            'url': f'={{{{ `${{$env.{env_prefix}_URL}}{path}` }}}}',
            'sendHeaders': True,
            'headerParameters': {'parameters': [
                {'name': 'Authorization', 'value': f'={{{{ `Bearer ${{$env.{env_prefix}_TOKEN}}` }}}}'},
                {'name': 'X-Correlation-Id', 'value': '={{ `n8n-${$execution.id}` }}'},
            ]},
            'sendBody': True, 'specifyBody': 'json', 'jsonBody': json.dumps(body),
            # Both calls and the answer fit into the page's 60 second limit.
            'options': {'timeout': 25000, 'response': {'response': {
                'fullResponse': True, 'neverError': True, 'responseFormat': 'json'}}}},
            onError='continueRegularOutput', retryOnFail=False)
    nodes = [
        _node('rcl-webhook', 'Webhook - Catalog Lookup', 'webhook', 2.1, [0, 0], {
            'httpMethod': 'POST', 'path': 'rootedops/catalog/lookup', 'authentication': 'headerAuth',
            'responseMode': 'responseNode', 'options': {}}, webhookId='5b0c8f1e-2d7a-4c36-9e41-217000000001'),
        call('rcl-groups', 'HTTP - Refresh ERPNext Lists', 'COMMERCE_CATALOG_METADATA', '/v1/run',
             {'interval_seconds': 300, 'max_age_hours': 12}, 260),
        call('rcl-categories', 'HTTP - Refresh WooCommerce Categories', 'COMMERCE_CATALOG_REQUESTS', '/v1/categories',
             {}, 520),
        _node('rcl-result', 'Code - Summarize Lists', 'code', 2, [780, 0], {'jsCode': LOOKUP_RESULT}),
        _node('rcl-respond', 'Respond - Lookup Result', 'respondToWebhook', 1.4, [1040, 0], {
            'respondWith': 'json', 'responseBody': '={{ $json }}', 'options': {}}),
    ]
    return dict(
        id='RoCatLookup00001', name='RootedOps - Catalog Lookup', active=False, nodes=nodes,
        connections={a['name']: {'main': [[{'node': b['name'], 'type': 'main', 'index': 0}]]}
                     for a, b in zip(nodes, nodes[1:])},
        settings=dict(SETTINGS, executionTimeout=60, saveDataSuccessExecution='none', saveDataErrorExecution='none',
                      saveManualExecutions=False),
        pinData={}, tags=[],
        meta={'rootedops_owner': 'RootedOps', 'rootedops_contract': CONTRACT,
              'rootedops_generator': 'scripts/render_catalog_n8n_workflows.py'})


def outcomes():
    trigger, listing, attention = ('When Called by a Catalog Dispatcher', 'Code - List Settled Requests',
                                   'Code - Flag Requests Needing Attention')
    return dict(
        id='RoCatOutcomes001', name='RootedOps - Catalog Run Outcomes', active=False,
        nodes=[
            _node('rco-trigger', trigger, 'executeWorkflowTrigger', 1, [0, 0], {}),
            _node('rco-list', listing, 'code', 2, [260, 0], {'jsCode': OUTCOME}),
            _node('rco-attention', attention, 'code', 2, [520, 0], {'jsCode': ATTENTION}),
        ],
        connections={
            trigger: {'main': [[{'node': listing, 'type': 'main', 'index': 0}]]},
            listing: {'main': [[{'node': attention, 'type': 'main', 'index': 0}]]},
        },
        settings=dict(SETTINGS), pinData={}, tags=[],
        meta={'rootedops_owner': 'RootedOps', 'rootedops_contract': CONTRACT,
              'rootedops_generator': 'scripts/render_catalog_n8n_workflows.py'})


def workflows():
    return {
        'RootedOps - Catalog Requests.json': dispatcher(
            'RoCatRequests001', 'RootedOps - Catalog Requests', 'requests', 'COMMERCE_CATALOG_REQUESTS', 1,
            {'interval_seconds': 60, 'limit': 5}, 'rcr'),
        'RootedOps - Catalog Item Groups.json': dispatcher(
            'RoCatMetadata001', 'RootedOps - Catalog Item Groups', 'metadata', 'COMMERCE_CATALOG_METADATA', 5,
            {'interval_seconds': 300, 'max_age_hours': 12}, 'rcm'),
        'RootedOps - Colorado Tax Metadata.json': dispatcher(
            'RoTaxMeta0000001', 'RootedOps - Colorado Tax Metadata', 'tax_metadata', 'COMMERCE_TAX_METADATA', 360,
            {'interval_seconds': 21600, 'max_age_hours': 20, 'warn_expiry_days': 14}, 'rtm',
            schedule_label='Schedule - Every 6 Hours',
            schedule_rule={'interval': [{'field': 'hours', 'hoursInterval': 6}]},
            http_label='HTTP - Run Colorado Tax Metadata Endpoint',
            timeout_ms=115000,
            enable_backoff=True,
            contract='docs/engineering/decisions/commerce-tax-determination.md',
        ),
        'RootedOps - Catalog Run Outcomes.json': outcomes(),
        'RootedOps - Catalog Lookup.json': lookup(),
    }


def render(name, workflow):
    """Export text with the content digest the installer compares (install_n8n_workflows.py)."""
    sys.path.insert(0, str(ROOT / 'scripts'))
    from install_n8n_workflows import DIGEST_KEY, content_sha256
    workflow = json.loads(json.dumps(workflow))
    workflow['meta'][DIGEST_KEY] = content_sha256(workflow)
    return json.dumps(workflow, indent=2, ensure_ascii=False) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true', help='Fail when a committed export differs')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'n8n')
    args = parser.parse_args(argv)
    stale = []
    for name, workflow in workflows().items():
        path = args.output_dir / name
        text = render(name, workflow)
        if args.check:
            if not path.is_file() or path.read_text() != text:
                stale.append(name)
        else:
            path.write_text(text)
    if stale:
        print('Stale n8n catalog exports (run scripts/render_catalog_n8n_workflows.py): ' + ', '.join(stale))
        return 1
    print('n8n catalog exports ' + ('match their generator' if args.check else 'rendered'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
