#!/usr/bin/env python3
"""Render the n8n workflows that schedule commerce workers (#405, #406). Edit this file, then run it.

  python3 scripts/render_worker_n8n_workflows.py            # rewrite the exports
  python3 scripts/render_worker_n8n_workflows.py --check    # fail if an export is stale

An execution ends on one named node: Done, Attention, Busy or Off. A disabled or failed run is
an error execution. Attention is not an error, because an item that waits for a person would
otherwise raise a new error every minute.
"""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from render_catalog_n8n_workflows import SETTINGS, _node, render  # noqa: E402

CLASSIFY = r"""// Turn one endpoint answer into one outcome. No credential is read or stored.
const item = $input.first().json;
const label = '%LABEL%';
const outcome = (name, extra = {}) => {
  try {
    $execution.customData.set('outcome', name);
    for (const [k, v] of Object.entries(extra)) $execution.customData.set(k, String(v).slice(0, 255));
  } catch (e) { /* custom execution data unavailable: the last node still names the outcome */ }
};
if (item.error) {
  const message = typeof item.error === 'string' ? item.error : (item.error.message || 'connection failed');
  outcome('failed', { reason: 'unreachable' });
  throw new Error(`${label}: endpoint unreachable (${String(message).slice(0, 200)}). Check its socket and the n8n firewall rule.`);
}
const code = Number(item.statusCode);
const body = item.body && typeof item.body === 'object' ? item.body : {};
if (code === 409) {
  outcome('busy');
  return [{ json: { outcome: 'busy' } }];
}
if (code === 200 && ['idle', 'ok', 'attention', 'off'].includes(body.status)) {
  const name = ['idle', 'ok'].includes(body.status) ? 'done' : body.status;
  outcome(name, { status: body.status, attention: body.attention_total || 0 });
  return [{ json: { ...body, outcome: name } }];
}
const detail = String(body.error || body.detail || body.status || 'no detail').slice(0, 300);
if (code === 503) {
  outcome('disabled');
  throw new Error(`${label}: not authorized (${detail}). Authorize it or unpublish this workflow.`);
}
outcome('failed', { reason: `http_${code}` });
throw new Error(`${label}: run failed (HTTP ${code}): ${detail}`);
"""
OUTCOMES = (('done', 'Done'), ('attention', 'Attention - Items to Review'), ('busy', 'Busy - Previous Run Still Active'),
            ('off', 'Off - Disabled in the Policy'))


def worker(wid, name, label, prefix, env, timeout_ms):
    manual, schedule, http = 'Manual Trigger - Run Now (administrators)', 'Schedule - Every Minute', 'HTTP - Run Once'
    classify, route = 'Code - Classify Run', 'Switch - Route Outcome'
    nodes = [
        _node(f'{prefix}-manual', manual, 'manualTrigger', 1, [0, 0], {}),
        _node(f'{prefix}-schedule', schedule, 'scheduleTrigger', 1.2, [0, 220],
              {'rule': {'interval': [{'field': 'minutes', 'minutesInterval': 1}]}}),
        _node(f'{prefix}-http', http, 'httpRequest', 4.2, [260, 110], {
            'method': 'POST', 'url': f'={{{{ `${{$env.{env}_URL}}/v1/run` }}}}', 'sendHeaders': True,
            'headerParameters': {'parameters': [
                {'name': 'Authorization', 'value': f'={{{{ `Bearer ${{$env.{env}_TOKEN}}` }}}}'},
                {'name': 'X-Correlation-Id', 'value': '={{ `n8n-${$execution.id}` }}'}]},
            'sendBody': True, 'specifyBody': 'json', 'jsonBody': '{}',
            'options': {'timeout': timeout_ms, 'response': {'response': {
                'fullResponse': True, 'neverError': True, 'responseFormat': 'json'}}}},
              onError='continueRegularOutput', retryOnFail=False),
        _node(f'{prefix}-classify', classify, 'code', 2, [520, 110], {'jsCode': CLASSIFY.replace('%LABEL%', label)}),
        _node(f'{prefix}-route', route, 'switch', 1, [780, 110], {
            'dataType': 'string', 'value1': '={{ $json.outcome }}', 'fallbackOutput': -1,
            'rules': {'rules': [{'value2': key, 'output': i} for i, (key, _) in enumerate(OUTCOMES)]}}),
        *(_node(f'{prefix}-{key}', text, 'noOp', 1, [1040, i * 180], {}) for i, (key, text) in enumerate(OUTCOMES)),
    ]

    def to(*names):
        return {'main': [[{'node': n, 'type': 'main', 'index': 0}] for n in names]}
    return dict(id=wid, name=name, active=False, nodes=nodes,
                connections={manual: to(http), schedule: to(http), http: to(classify), classify: to(route),
                             route: to(*(text for _, text in OUTCOMES))},
                settings=dict(SETTINGS, executionTimeout=180), pinData={}, tags=[],
                meta={'rootedops_owner': 'RootedOps',
                      'rootedops_contract': 'docs/engineering/specifications/integration-inventory.md',
                      'rootedops_generator': 'scripts/render_worker_n8n_workflows.py'})


def workflows():
    return {'RootedOps - Customer Notifications.json': worker(
        'RoNotifyRun00001', 'RootedOps - Customer Notifications', 'Customer notifications', 'rcn',
        'COMMERCE_NOTIFICATIONS', 140000),
            'RootedOps - Customer Sync.json': worker(
        'RoCustomerSync01', 'RootedOps - Customer Sync', 'Customer sync', 'rcs',
        'COMMERCE_CUSTOMER_SYNC', 160000)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true', help='Fail when a committed export differs')
    args = parser.parse_args(argv)
    stale = []
    for name, workflow in workflows().items():
        path, text = ROOT / 'n8n' / name, render(name, workflow)
        if not args.check:
            path.write_text(text)
        elif not path.is_file() or path.read_text() != text:
            stale.append(name)
    if stale:
        print('Stale exports (run scripts/render_worker_n8n_workflows.py): ' + ', '.join(stale))
    return 1 if stale else 0


if __name__ == '__main__':
    sys.exit(main())
