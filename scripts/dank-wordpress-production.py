#!/usr/bin/env python3
"""Read-only production deployment verification; no container or database writes."""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dank_wordpress_config as overrides  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FLAGS = {
    'DANK_WP_CUSTOMER_WEBHOOK_ENABLED': 'ROOTEDOPS_CUSTOMER_WEBHOOK_ENABLED',
    'DANK_MP_WOO_ENABLED': 'ROOTEDOPS_MP_WOO_ENABLED',
    'DANK_MP_CASH_ENABLED': 'ROOTEDOPS_MP_CASH_ENABLED',
    'DANK_MP_WOO_CUTOFF': 'ROOTEDOPS_MP_WOO_CUTOFF',
}
ROUTES = {
    '/rootedops/v1/orders/(?P<id>[1-9][0-9]*)/edit-link': 'GET',
    '/rootedops/v1/orders/(?P<id>[1-9][0-9]*)/shipments': 'POST',
    '/rootedops/v1/orders/(?P<id>[1-9][0-9]*)/cash-receipt': 'POST',
    '/rootedops/v1/inventory': 'POST',
}
PHP = r'''require "/var/www/html/wp-load.php";
$keys = ["ROOTEDOPS_CUSTOMER_WEBHOOK_ENABLED","ROOTEDOPS_MP_WOO_ENABLED","ROOTEDOPS_MP_CASH_ENABLED","ROOTEDOPS_MP_WOO_CUTOFF"];
$flags = [];
foreach ($keys as $key) $flags[$key] = defined($key) ? constant($key) : null;
// Digests only: the values are signing keys.
$pairs = ["clover_completion"=>["ROOTEDOPS_CLOVER_MERCHANT","ROOTEDOPS_COMPLETION_KEY"],
    "zero_balance_completion"=>["ROOTEDOPS_ZERO_BALANCE_POLICY","ROOTEDOPS_ZERO_BALANCE_KEY"],
    "paid_completion"=>["ROOTEDOPS_PAID_COMPLETION_POLICY","ROOTEDOPS_PAID_COMPLETION_KEY"],
    "cash_completion"=>["ROOTEDOPS_CASH_COMPLETION_POLICY","ROOTEDOPS_CASH_COMPLETION_KEY"]];
$signing = [];
foreach ($pairs as $name => [$a, $b]) $signing[$name] = defined($a) && defined($b) ? hash("sha256", constant($a)."|".constant($b)) : null;
$routes = [];
foreach (rest_get_server()->get_routes() as $path => $handlers) {
    if (strpos($path, "/rootedops/v1/") !== 0) continue;
    $routes[$path] = [];
    foreach ($handlers as $handler) if (isset($handler["methods"])) {
        $routes[$path] = array_merge($routes[$path], array_keys($handler["methods"]));
    }
}
echo json_encode(["flags"=>$flags,"signing"=>$signing,"home"=>get_option("home"),"siteurl"=>get_option("siteurl"),"routes"=>$routes]);'''

def run(args):
    # Do not print command output on failure: Compose may contain secrets.
    p = subprocess.run(args, capture_output=True, text=True)
    if p.returncode:
        raise ValueError('Command failed; inspect diagnostics privately: ' + ' '.join(args[:3]))
    return p.stdout

def envmap(items):
    return dict(item.split('=', 1) for item in items if '=' in item)

def expected_flags(env):
    result = {}
    for key, constant in FLAGS.items():
        value = str(env.get(key) or '')
        if key.endswith('CUTOFF'):
            if value and not re.fullmatch(r'[0-9]+', value):
                raise ValueError('Invalid cutoff')
            result[constant] = int(value) if value else None
        else:
            if value not in ('0','1'):
                raise ValueError('Invalid commerce flag: ' + key)
            result[constant] = value == '1'
    if result['ROOTEDOPS_MP_WOO_ENABLED'] and not result['ROOTEDOPS_MP_WOO_CUTOFF']:
        raise ValueError('Enabled commerce requires explicit positive cutoff')
    return result

def expected_signing(env):
    """Digest of each completion setting pair; a half-configured pair or a shared key is an error."""
    result = {}
    for name, first, second in (('clover_completion', 'DANK_MP_CLOVER_MERCHANT', 'DANK_MP_COMPLETION_KEY'),
                                ('zero_balance_completion', 'DANK_MP_ZERO_BALANCE_POLICY', 'DANK_MP_ZERO_BALANCE_KEY'),
                                ('paid_completion', 'DANK_MP_PAID_COMPLETION_POLICY', 'DANK_MP_PAID_COMPLETION_KEY'),
                                ('cash_completion', 'DANK_MP_CASH_COMPLETION_POLICY', 'DANK_MP_CASH_COMPLETION_KEY')):
        values = [str(env.get(key) or '') for key in (first, second)]
        if any(values) and not all(values):
            raise ValueError(f'Set both {first} and {second}, or neither')
        if values[1] and not re.fullmatch('[0-9a-f]{64}', values[1]):
            raise ValueError(f'{second} must be 64 hexadecimal characters')
        result[name] = hashlib.sha256('|'.join(values).encode()).hexdigest() if all(values) else None
    keys = [env[name] for name in ('DANK_MP_COMPLETION_KEY', 'DANK_MP_ZERO_BALANCE_KEY', 'DANK_MP_PAID_COMPLETION_KEY',
                                 'DANK_MP_CASH_COMPLETION_KEY')
            if env.get(name)]
    if len(keys) != len(set(keys)):
        raise ValueError('The completion keys must differ')
    return result

def compare(desired, actual, identity, runtime,canonical_url='https://dankmushrooms.net'):
    failures = []
    if actual['Image'] != identity:
        failures.append('image identity')
    if actual.get('State', {}).get('Health', {}).get('Status') != 'healthy':
        failures.append('container health')
    live = envmap(actual['Config']['Env'])
    for key, value in desired['environment'].items():
        expected_value=str(value if value is not None else '')
        # Compose config re-escapes dollars in PHP code for serialization;
        # the created container receives the unescaped environment value.
        if key=='WORDPRESS_CONFIG_EXTRA':expected_value=expected_value.replace('$$','$')
        if live.get(key) != expected_value:
            failures.append('environment key ' + key)
    expected = expected_flags(desired['environment'])
    for key, value in expected.items():
        if type(runtime['flags'].get(key)) is not type(value) or runtime['flags'].get(key) != value:
            failures.append('effective constant ' + key)
    for name, value in expected_signing(desired['environment']).items():
        if runtime.get('signing', {}).get(name) != value:
            failures.append('effective setting ' + name)
    for key in ('home', 'siteurl'):
        if runtime.get(key, '').rstrip('/') != canonical_url:
            failures.append('canonical ' + key)
    for route, method in ROUTES.items():
        if method not in runtime.get('routes', {}).get(route, []):
            failures.append('REST route ' + route)
    return failures

def compose_files(actual, source, docker=('docker',)):
    """The files the running container was created from, so a preserved override is part of what is checked."""
    labels = actual.get('Config', {}).get('Labels', {})
    label = labels.get('com.docker.compose.project.config_files') or ''
    if not label:
        return [source]
    files = overrides.override_files(label, labels.get('com.docker.compose.project.working_dir'), docker)
    if source.resolve() not in [item.resolve() for item in files]:
        raise ValueError('The running container was not created from this checkout and its override files')
    return files

def isolated_target(output):
    import yaml
    from commerce_staging_targets import targets
    config=yaml.safe_load((output/'dank.yml').read_text())
    target=targets(output)['shop']
    if not config.get('networks') or any(n.get('internal') is not True or n.get('external') for n in config['networks'].values()):
        raise ValueError('Every isolated test network must be internal')
    for service in config['services'].values():
        if service.get('network_mode') or any(not str(p).startswith('127.0.0.1:') for p in service.get('ports',[])):
            raise ValueError('Isolated test requires private networking and loopback ports')
    if config.get('name')!='dank-store-test':raise ValueError('Dedicated Dank test project required')
    return target

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path)
    parser.add_argument('--test-deployment',type=Path,help='Verify an explicitly marked internal test deployment and its receipt-matched test URL')
    parser.add_argument('--container', default='dank-store-test-dank-wordpress-1')
    parser.add_argument('--direct-docker', action='store_true')
    args = parser.parse_args()
    if args.test_deployment and args.env_file:parser.error('Use --test-deployment or --env-file, not both')
    docker = ['docker'] if args.direct_docker else ['sudo','docker']
    canonical_url='https://dankmushrooms.net'
    env=args.env_file or ROOT/'.env'
    source=ROOT/'docker/docker-compose.dank-wordpress.yml'
    if args.test_deployment:
        output=args.test_deployment.resolve()
        canonical_url=isolated_target(output)
        env,source=output/'.env',output/'dank.yml'
    actual = json.loads(run(docker + ['inspect',args.container]))[0]
    sources = [source] if args.test_deployment else compose_files(actual, source, docker)
    compose = docker + ['compose','--env-file',str(env)] + [a for f in sources for a in ('-f',str(f))] + ['-p','dank-store-test']
    desired = json.loads(run(compose + ['config','--format','json']))['services']['dank-wordpress']
    if actual['Config']['Labels'].get('com.docker.compose.service') != 'dank-wordpress' or actual['Config']['Labels'].get('com.docker.compose.project') != 'dank-store-test':
        raise ValueError('Not the intended Dank WordPress Compose service')
    if args.test_deployment:
        networks=actual.get('NetworkSettings',{}).get('Networks',{})
        if not networks or actual.get('HostConfig',{}).get('NetworkMode')=='host':raise ValueError('Live test container is not isolated')
        for name in networks:
            network=json.loads(run(docker+['network','inspect',name]))[0]
            if network.get('Internal') is not True:raise ValueError('Live test network permits external egress')
        for bindings in actual.get('NetworkSettings',{}).get('Ports',{}).values():
            if any(p.get('HostIp')!='127.0.0.1' for p in bindings or []):raise ValueError('Live test ports must be loopback-only')
    identity = run(docker + ['image','inspect','--format','{{.Id}}',desired['image']]).strip()
    import os
    subprocess.run(['bash',str(ROOT/'scripts/dank-wordpress-mu-preflight.sh'),'--check',args.container],check=True,env=dict(os.environ,DANK_WP_DOCKER_DIRECT='1' if args.direct_docker else '0'))
    runtime = json.loads(run(docker + ['exec','--user','www-data',args.container,'php','-r',PHP]))
    failures = compare(desired, actual, identity, runtime,canonical_url)
    if sources != [source]:
        failures += ['setting hidden by an override: ' + name
                     for name in overrides.blocking(overrides.Deployment(docker, 'dank-store-test', env, sources).compare())]
    if failures:
        for item in failures:
            print('MISMATCH:',item)
        raise ValueError('Runtime configuration does not match selected Compose')
    print('PASS: image, health, configured environment, effective constants, canonical URLs, REST routes and managed plugin hashes')
    print('Functional checkout tests require separate acceptance.')

if __name__ == '__main__':
    try:
        main()
    except overrides.ConfigError as error:
        raise SystemExit(f'Verification failed: {error}')
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError):
        # Do not serialize arbitrary exceptions containing private config.
        raise SystemExit('Verification failed; review mismatch labels and private diagnostics.')
