#!/usr/bin/env python3
"""Narrow native producers; reuse existing tests, keep raw diagnostics private."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import uuid
import urllib.error
import urllib.parse
import urllib.request
from recovery_application_acceptance import CONTRACTS
from recovery_http_acceptance import NoRedirect
from recovery_orchestrator import Blocked, digest, read, seal, write


DIAGNOSTICS=None

def run(argv, **kwargs):
    kwargs.setdefault('timeout',900)
    result = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    if result.returncode:
        if DIAGNOSTICS is not None:
            write(DIAGNOSTICS/('command-failure-'+uuid.uuid4().hex+'.json'),
                  {'stdout':result.stdout,'stderr':result.stderr},exclusive=True)
        raise Blocked('native_producer_command_failed')
    return result.stdout


def guard(context, fixture):
    if (fixture.get('synthetic_fixture') is not True
            or context['machine_id'] != Path('/etc/machine-id').read_text().strip()
            or fixture['machine_id'] != context['machine_id']):
        raise Blocked('native_fixture_identity_required')
    environment = Path(fixture['environment'])
    if (environment / 'TEST_ENVIRONMENT').read_text().strip() != 'rootedops-full-test':
        raise Blocked('marked_test_environment_required')
    for family in ('-4', '-6'):
        if json.loads(run(['ip', family, '-j', 'route', 'show', 'default'])):
            raise Blocked('native_producer_default_route_forbidden')


def container(fixture):
    cid = fixture['container_id']
    if not re.fullmatch('[0-9a-f]{64}', cid):
        raise Blocked('exact_container_identity_required')
    data = json.loads(run(['docker', 'inspect', cid]))[0]
    if data['Id'] != cid or not data['State']['Running'] or data['HostConfig']['NetworkMode'] == 'host':
        raise Blocked('wrong_native_container')
    networks = data.get('NetworkSettings', {}).get('Networks', {})
    if not networks:
        raise Blocked('native_container_network_inventory_required')
    for name in networks:
        if name != 'none' and json.loads(run(['docker','network','inspect',name]))[0].get('Internal') is not True:
            raise Blocked('native_container_not_isolated')
    for bindings in data.get('NetworkSettings', {}).get('Ports', {}).values():
        if any(x.get('HostIp') not in ('127.0.0.1','::1') for x in bindings or []):
            raise Blocked('native_public_port_forbidden')
    return cid


def pinned_repo(fixture):
    repo = Path(fixture['repository'])
    if (not repo.is_absolute() or run(['git','-C',str(repo),'rev-parse','HEAD']).strip() != fixture['revision']
            or run(['git','-C',str(repo),'status','--porcelain','--untracked-files=no']).strip()):
        raise Blocked('application_source_changed')
    # Complete tracked-file seal also covers helpers imported by the harness.
    paths = run(['git','-C',str(repo),'ls-files','-z']).split('\0')
    hashes = {p:digest(repo/p) for p in paths if p}
    if seal(hashes) != fixture['tracked_files_seal']:
        raise Blocked('application_source_changed')
    return repo


def authentik_snapshot(f):
    cid = container(f)
    # Native model names/PEM fields match the upstream Authentik crypto model.
    # No raw PEM/key leaves this process. No pgcrypto extension is required.
    sql = """BEGIN READ ONLY; SET LOCAL statement_timeout='15s';
SELECT json_build_object('database',current_database(),
 'models',json_build_object('users',(SELECT count(*) FROM authentik_core_user),
 'groups',(SELECT count(*) FROM authentik_core_group)),
 'signing',coalesce((SELECT json_agg(json_build_object('certificate',certificate_data,'key',key_data))
 FROM authentik_crypto_certificatekeypair WHERE key_data <> ''),'[]'::json)); ROLLBACK;"""
    output = run(['docker','exec','-i',cid,'psql','-XqAt','-v','ON_ERROR_STOP=1',
                  '-U','authentik','-d','authentik'], input=sql)
    rows = [json.loads(line) for line in output.splitlines() if line.startswith('{')]
    if len(rows) != 1:
        raise Blocked('authentik_reference_unavailable')
    value = rows[0]
    fingerprints = sorted((hashlib.sha256(x['certificate'].encode()).hexdigest(),
                           hashlib.sha256(x['key'].encode()).hexdigest()) for x in value['signing'])
    if value['database'] != 'authentik' or not fingerprints:
        raise Blocked('authentik_reference_unavailable')
    return {'database':value['database'],'models':value['models'],'signing_sha256':[list(x) for x in fingerprints]}


def authentik(f):
    value=authentik_snapshot(f);expected=f['reference']
    if (value['models'] != expected['models']
            or sorted(tuple(x) for x in value['signing_sha256']) != sorted(tuple(x) for x in expected['signing_sha256'])):
        raise Blocked('authentik_recovery_reference_mismatch')
    return dict.fromkeys(CONTRACTS['authentik'][1], True)


def wordpress(f):
    repo = pinned_repo(f); cid = container(f)
    output = run(['/usr/bin/python3',str(repo/'scripts/dank-wordpress-production.py'),
                  '--test-deployment',f['environment'],'--container',cid,'--direct-docker'])
    proof = 'PASS: image, health, configured environment, effective constants, canonical URLs, REST routes and managed plugin hashes'
    if output.splitlines().count(proof) != 1:
        raise Blocked('wordpress_runtime_proof_missing')
    # Read the actual effective constant, without defining it in this probe.
    php = "require '/var/www/html/wp-load.php'; echo json_encode(['cron_disabled'=>defined('DISABLE_WP_CRON') && DISABLE_WP_CRON === true]);"
    live = json.loads(run(['docker','exec','--user','www-data',cid,'php','-r',php]))
    if live.get('cron_disabled') is not True:
        raise Blocked('wordpress_cron_not_disabled')
    return dict.fromkeys(CONTRACTS['wordpress-runtime'][1], True)


def validate_browser_titles(app, required_titles):
    if not isinstance(required_titles,dict) or set(required_titles)!=set(CONTRACTS[app][1]):
        raise Blocked('native_browser_assertion_map_required')
    if app == 'signaturegate':
        denial=required_titles.get('reviewer_denied','')
        if (not isinstance(denial,str) or not re.search(r'reviewer.*(denied|denial|cannot|forbidden)',denial,re.I)
                or denial in (required_titles.get('synthetic_database_identity'),required_titles.get('authorized_journey'))):
            raise Blocked('distinct_reviewer_denial_browser_test_required')


def browser_assertions(app, report, required_titles):
    validate_browser_titles(app,required_titles)
    found = {}
    def walk(suite):
        for spec in suite.get('specs', []):
            title = spec['title']
            if title in found:
                raise Blocked('ambiguous_browser_test_title')
            tests = spec.get('tests', [])
            found[title] = bool(tests) and all(t.get('expectedStatus') == 'passed'
                and len(t.get('results', [])) == 1 and t['results'][0].get('status') == 'passed' for t in tests)
        for child in suite.get('suites', []): walk(child)
    for suite in report.get('suites', []): walk(suite)
    stats = report.get('stats', {})
    if (report.get('errors') or any(stats.get(k) != 0 for k in ('unexpected','flaky','skipped'))
            or set(required_titles) != set(CONTRACTS[app][1])
            or any(not isinstance(title,str) or found.get(title) is not True for title in required_titles.values())):
        raise Blocked('native_browser_assertion_missing_or_failed')
    return dict.fromkeys(CONTRACTS[app][1], True)


def browser(app, f, directory):
    repo = pinned_repo(f); e2e = repo/'e2e'
    if not (e2e/'playwright.config.mjs').is_file() or not (e2e/'database.mjs').is_file():
        raise Blocked('existing_application_browser_harness_not_installed')
    env = dict(os.environ, **f['private_environment'])
    # Never reuse an inherited arbitrary database URL/reset opt-in.
    required_db = 'signaturegate_e2e' if app == 'signaturegate' else 'mushroomprocess_e2e'
    db = urllib.parse.urlsplit(env.get('E2E_DATABASE_URL',''))
    origin = urllib.parse.urlsplit(env.get('E2E_APPSMITH_URL',''))
    if (db.path != '/'+required_db or db.username != required_db or db.hostname not in ('127.0.0.1','localhost','postgres-e2e')
            or db.scheme not in ('postgres','postgresql') or db.query or db.fragment
            or origin.hostname not in ('127.0.0.1','localhost') or origin.scheme != 'http'
            or origin.username or origin.password or origin.query or origin.fragment or origin.path not in ('','/')
            or env.get('E2E_ALLOW_RESET') != '1' or not env.get('E2E_INSTANCE_TOKEN')):
        raise Blocked('dedicated_browser_fixture_required')
    validate_browser_titles(app,f['required_titles'])
    listed=json.loads(run(['node','node_modules/@playwright/test/cli.js','test','--list','--reporter=json'],cwd=e2e,env=env))
    available=set()
    def collect(suite):
        available.update(spec['title'] for spec in suite.get('specs',[]))
        for child in suite.get('suites',[]):collect(child)
    for suite in listed.get('suites',[]):collect(suite)
    if listed.get('errors') or any(title not in available for title in f['required_titles'].values()):
        raise Blocked('required_native_browser_tests_not_installed')
    run(['node','database.mjs','check'],cwd=e2e,env=env)
    # Execute the existing harness unchanged. It owns setup/reset/authorization.
    # No npm install/download or replacement Playwright framework is introduced.
    raw = run(['node','node_modules/@playwright/test/cli.js','test','--reporter=json',
               '--workers=1','--retries=0','--output',str(directory/'browser-artifacts')],cwd=e2e,env=env)
    write(directory/'browser-report.json',json.loads(raw),exclusive=True)
    return browser_assertions(app,json.loads(raw),f['required_titles'])


def loopback_opener(base):
    value = urllib.parse.urlsplit(base)
    if (value.scheme != 'http' or value.hostname not in ('127.0.0.1','::1') or value.username
            or value.password or value.query or value.fragment or value.path not in ('','/')):
        raise Blocked('literal_loopback_application_url_required')
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())


def nocodb(f):
    opener = loopback_opener(f['base_url'])
    if not re.fullmatch('[A-Za-z0-9_]+',f['table_id']) or not f.get('expected_row'):
        raise Blocked('synthetic_nocodb_table_required')
    url = f['base_url'].rstrip('/')+'/api/v2/tables/'+f['table_id']+'/records?limit=100'
    def request(token):
        with opener.open(urllib.request.Request(url,headers={'xc-token':token}),timeout=30) as response:
            return json.load(response)
    records = request(f['token']).get('list',[])
    expected = f['expected_row']
    if not any(all(row.get(k)==v for k,v in expected.items()) for row in records):
        raise Blocked('nocodb_representative_record_mismatch')
    try:
        request('deliberately-invalid-synthetic-token')
    except urllib.error.HTTPError as exc:
        if exc.code not in (401,403): raise
    else:
        raise Blocked('nocodb_authentication_not_enforced')
    return dict.fromkeys(CONTRACTS['nocodb'][1],True)


def validate_workflow(value, f):
    # Only manual trigger and literal Set/noOp nodes; no code, expressions,
    # credentials, schedules, webhooks, subprocesses or external-provider nodes.
    if (value.get('id') != f['workflow_id'] or value.get('active') is not False
            or value.get('settings') not in (None,{}) or value.get('pinData') not in (None,{})
            or value.get('staticData') not in (None,{})
            or value.get('name') != 'RootedOps synthetic orchestration acceptance'
            or seal({'nodes':value.get('nodes'),'connections':value.get('connections')}) != f['workflow_seal']):
        raise Blocked('n8n_synthetic_workflow_changed')
    nodes = value.get('nodes',[])
    if (not nodes or not any(n['type']=='n8n-nodes-base.manualTrigger' for n in nodes)
            or any(n['type'] not in ('n8n-nodes-base.manualTrigger','n8n-nodes-base.set','n8n-nodes-base.noOp')
                   or n.get('credentials') or n.get('disabled') for n in nodes)
            or '{{' in json.dumps(nodes)):
        raise Blocked('n8n_external_or_dynamic_nodes_forbidden')


def n8n(f):
    cid = container(f)
    if not re.fullmatch('[A-Za-z0-9_-]+',f['workflow_id']): raise Blocked('invalid_workflow_identity')
    prefix = ['docker','exec','-e','N8N_LOG_LEVEL=error',cid,'n8n']
    workflows = json.loads(run(prefix+['export:workflow','--all','--output=/dev/stdout']))
    if any(w.get('active') is not False for w in workflows):raise Blocked('n8n_other_active_workflows_forbidden')
    selected=[w for w in workflows if w.get('id')==f['workflow_id']]
    if len(selected) != 1: raise Blocked('n8n_synthetic_workflow_missing')
    validate_workflow(selected[0],f)
    result = json.loads(run(prefix+['execute','--id='+f['workflow_id'],'--rawOutput']))
    data = result['data']['resultData']
    if data.get('error') or result.get('finished') is not True:
        raise Blocked('n8n_local_execution_failed')
    runs = data['runData'][f['result_node']]
    rows = [item['json'] for entry in runs for branch in entry['data']['main'] for item in branch]
    if not any(row == f['expected_output'] for row in rows): raise Blocked('n8n_result_mismatch')
    return dict.fromkeys(CONTRACTS['n8n'][1],True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--app',choices=('authentik','wordpress-runtime','signaturegate','mushroomprocess','nocodb','n8n'),required=True)
    p.add_argument('--fixture',type=Path,required=True);p.add_argument('--fixture-sha256',required=True)
    p.add_argument('--capture-authentik-reference',action='store_true')
    p.add_argument('--context',required=True);p.add_argument('--receipt',type=Path,required=True)
    a=p.parse_args();os.umask(0o077)
    global DIAGNOSTICS
    DIAGNOSTICS=a.receipt.parent
    if digest(a.fixture)!=a.fixture_sha256:raise Blocked('native_fixture_changed')
    f=read(a.fixture);context=json.loads(a.context);guard(context,f)
    if a.capture_authentik_reference:
        if a.app!='authentik':raise Blocked('authentik_reference_capture_only')
        write(a.receipt,{'status':'reference_captured','reference':authentik_snapshot(f),'native_acceptance_claim':False},exclusive=True)
        return
    if a.app in ('signaturegate','mushroomprocess'):assertions=browser(a.app,f,a.receipt.parent)
    else:assertions={'authentik':authentik,'wordpress-runtime':wordpress,'nocodb':nocodb,'n8n':n8n}[a.app](f)
    write(a.receipt,{'status':'passed','category':CONTRACTS[a.app][0], 'context':context,
                    'external_operations':False,'assertions':assertions},exclusive=True)


if __name__=='__main__':main()
