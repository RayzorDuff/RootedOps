#!/usr/bin/env python3
"""Read-only production deployment verification; no container or database writes."""
import argparse
import json
import re
import subprocess
from pathlib import Path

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
$routes = [];
foreach (rest_get_server()->get_routes() as $path => $handlers) {
    if (strpos($path, "/rootedops/v1/") !== 0) continue;
    $routes[$path] = [];
    foreach ($handlers as $handler) if (isset($handler["methods"])) {
        $routes[$path] = array_merge($routes[$path], array_keys($handler["methods"]));
    }
}
echo json_encode(["flags"=>$flags,"home"=>get_option("home"),"siteurl"=>get_option("siteurl"),"routes"=>$routes]);'''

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

def compare(desired, actual, identity, runtime):
    failures = []
    if actual['Image'] != identity:
        failures.append('image identity')
    if actual.get('State', {}).get('Health', {}).get('Status') != 'healthy':
        failures.append('container health')
    live = envmap(actual['Config']['Env'])
    for key, value in desired['environment'].items():
        if live.get(key) != str(value if value is not None else ''):
            failures.append('environment key ' + key)
    expected = expected_flags(desired['environment'])
    for key, value in expected.items():
        if type(runtime['flags'].get(key)) is not type(value) or runtime['flags'].get(key) != value:
            failures.append('effective constant ' + key)
    for key in ('home', 'siteurl'):
        if runtime.get(key, '').rstrip('/') != 'https://dankmushrooms.net':
            failures.append('canonical ' + key)
    for route, method in ROUTES.items():
        if method not in runtime.get('routes', {}).get(route, []):
            failures.append('REST route ' + route)
    return failures

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, default=ROOT/'.env')
    parser.add_argument('--container', default='dank-store-test-dank-wordpress-1')
    parser.add_argument('--direct-docker', action='store_true')
    args = parser.parse_args()
    docker = ['docker'] if args.direct_docker else ['sudo','docker']
    compose = docker + ['compose','--env-file',str(args.env_file),'-f',str(ROOT/'docker/docker-compose.dank-wordpress.yml'),'-p','dank-store-test']
    desired = json.loads(run(compose + ['config','--format','json']))['services']['dank-wordpress']
    actual = json.loads(run(docker + ['inspect',args.container]))[0]
    if actual['Config']['Labels'].get('com.docker.compose.service') != 'dank-wordpress' or actual['Config']['Labels'].get('com.docker.compose.project') != 'dank-store-test':
        raise ValueError('Not the intended Dank WordPress Compose service')
    identity = run(docker + ['image','inspect','--format','{{.Id}}',desired['image']]).strip()
    import os
    subprocess.run(['bash',str(ROOT/'scripts/dank-wordpress-mu-preflight.sh'),'--check',args.container],check=True,env=dict(os.environ,DANK_WP_DOCKER_DIRECT='1' if args.direct_docker else '0'))
    runtime = json.loads(run(docker + ['exec','--user','www-data',args.container,'php','-r',PHP]))
    failures = compare(desired, actual, identity, runtime)
    # Shipping plugin is intentionally not synthesized: verify the backed-up local copy.
    run(docker + ['exec','--user','www-data',args.container,'test','-r','/var/www/html/wp-content/mu-plugins/rootedops-shipping-default.php'])
    if failures:
        for item in failures:
            print('MISMATCH:',item)
        raise ValueError('Production configuration does not match repository Compose')
    print('PASS: image, health, configured environment, effective constants, canonical URLs, REST routes and local shipping plugin readability')
    print('Shipping plugin source/hash and functional checkout tests require separate acceptance.')

if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError):
        # Do not serialize arbitrary exceptions containing private config.
        raise SystemExit('Verification failed; review mismatch labels and private diagnostics.')
