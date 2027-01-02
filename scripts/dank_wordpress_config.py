#!/usr/bin/env python3
"""Find settings of this checkout that a preserved Compose override hides from WordPress.

An override replaces the whole WORDPRESS_CONFIG_EXTRA value, so a constant added to the repository later never takes
effect. check reports that, by name only. reconcile writes one more private override that adds the hidden statements
and nothing else. Neither changes a container, .env or an existing override.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT / 'docker/docker-compose.dank-wordpress.yml'
SERVICE = 'dank-wordpress'
EXTRA = 'WORDPRESS_CONFIG_EXTRA'
CONTAINER = 'dank-store-test-dank-wordpress-1'
VOLATILE = ('/tmp', '/run', '/var/run')  # emptied by a reboot


class ConfigError(ValueError):
    """A message that is safe to print: it never contains a value."""


def run(args):
    result = subprocess.run([str(a) for a in args], capture_output=True, text=True)
    if result.returncode:  # Compose output may contain secrets
        raise ConfigError('Command failed; run it privately to see why: ' + ' '.join(str(a) for a in args[:3]))
    return result.stdout


def privilege(docker):
    return ['sudo'] if docker[0] == 'sudo' else []


def override_files(label, workdir, docker):
    """The Compose files of the running container, checked with the Docker privilege: an override may be root-only."""
    files = [Path(workdir or '.') / item for item in label.split(',') if item]
    for path in files:
        if subprocess.run([*privilege(docker), 'test', '-s', str(path)], capture_output=True).returncode:
            raise ConfigError(f'Compose file missing, empty or not readable with the Docker privilege: {path}')
    return files


def statements(php):
    """Top-level statements of a configuration snippet, without comments; enough for define() and if blocks."""
    found, current, depth, i = [], '', 0, 0
    while i < len(php):
        char = php[i]
        if char in '\'"':
            end = i + 1
            while end < len(php) and php[end] != char:
                end += 2 if php[end] == '\\' else 1
            if end >= len(php):
                raise ConfigError(f'Unterminated string in {EXTRA}')
            current += php[i:end + 1]
            i = end + 1
            continue
        if char == '#' or php.startswith('//', i):
            i = php.find('\n', i) if '\n' in php[i:] else len(php)
            continue
        if php.startswith('/*', i):
            i = php.find('*/', i) + 2
            if i == 1:
                raise ConfigError(f'Unterminated comment in {EXTRA}')
            continue
        current += char
        depth += (char in '({[') - (char in ')}]')
        if depth < 0:
            raise ConfigError(f'Unbalanced brackets in {EXTRA}')
        ends = depth == 0 and (char == ';' or char == '}' and not re.match(r'\s*else\b', php[i + 1:]))
        if ends:
            found.append(current.strip())
            current = ''
        i += 1
    if depth or current.strip():
        raise ConfigError(f'Incomplete statement in {EXTRA}')
    return found


def constants(php):
    return sorted(set(re.findall(r'''\bdefine\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]''', php)))


def squeeze(text):
    return re.sub(r'\s+', '', text)


def compare(canonical, effective):
    """Names only. hidden: absent from WordPress. changed: defined differently. override_only: unknown to this checkout."""
    wanted, present = (statements(str(env.get(EXTRA) or '').replace('$$', '$')) for env in (canonical, effective))
    seen = {squeeze(item) for item in present}
    # Comments do not count as definitions, so names come from the parsed statements.
    defined, known = set(constants('\n'.join(present))), set(constants('\n'.join(wanted)))
    result = {'hidden': [], 'conflict': [], 'changed': [], 'environment': [], 'override_only': sorted(defined - known), 'missing': []}
    for item in wanted:
        if squeeze(item) in seen:
            continue
        names = constants(item)
        absent = [name for name in names if name not in defined]
        if names and not absent:
            result['changed'] += names
        elif absent and len(absent) < len(names):
            result['conflict'] += names
        else:
            result['hidden'] += names or ['a statement that defines no constant (proxy or server handling)']
            result['missing'].append(item)
    for key in sorted(set(canonical) | set(effective)):
        if key != EXTRA and str(canonical.get(key) or '') != str(effective.get(key) or ''):
            result['environment' if key in canonical else 'override_only'].append(key)
    return result


def blocking(result):
    """An old override may also pin a DANK_ setting that was since changed in .env."""
    return result['hidden'] + result['conflict'] + [key for key in result['environment'] if key.startswith('DANK_')]


class Deployment:
    def __init__(self, docker, project, env_file, files):
        self.base = [*docker, 'compose', *(['--env-file', str(env_file)] if env_file else []), '-p', project]
        self.files = files

    def render(self, files):
        try:
            return json.loads(run(self.base + [a for f in files for a in ('-f', f)] + ['config', '--format', 'json']))
        except json.JSONDecodeError:
            raise ConfigError('Compose returned no configuration') from None

    def compare(self, extra=()):
        environment = [(self.render(files)['services'][SERVICE].get('environment') or {})
                       for files in ([CANONICAL], [*self.files, *extra])]
        return compare(*environment)


def inspect(docker, container, env_file, files=None):
    label = lambda name: run([*docker, 'inspect', '--format', f'{{{{index .Config.Labels "com.docker.compose.{name}"}}}}', container]).strip()  # noqa: E731
    workdir = label('project.working_dir')
    selected = override_files(','.join(files) if files else label('project.config_files') or str(CANONICAL), workdir, docker)
    return Deployment(docker, label('project'), env_file, selected)


def volatile(path):
    return any(path.is_relative_to(place) for place in VOLATILE)


def report(result, files):
    for path in files:
        print(f'Compose file: {path}')
        if volatile(path):
            print('  WARNING: this file does not survive a reboot; move it before the next deployment')
    for name in result['hidden']:
        print(f'HIDDEN by an override: {name}')
    for name in result['conflict']:
        print(f'PARTLY HIDDEN, needs a manual edit: {name}')
    for name in result['environment']:
        print(f'{"DIFFERS from .env" if name.startswith("DANK_") else "Note: pinned by an override"}: {name}')
    for name in result['changed']:
        print(f'Note: defined differently by an override: {name}')
    for name in result['override_only']:
        print(f'Note: set only in an override, so not part of a restore: {name}')


def reconcile(deployment, output):
    result = deployment.compare()
    if result['conflict']:
        raise ConfigError('An override defines part of a statement; edit it by hand: ' + ', '.join(result['conflict']))
    if not result['missing']:
        raise ConfigError('Nothing is hidden; no file is needed')
    if not output.is_absolute() or output.resolve().is_relative_to(ROOT) or volatile(output):
        raise ConfigError('Write the private override to a lasting absolute path outside the repository')
    before = deployment.render(deployment.files)
    extra = str(before['services'][SERVICE]['environment'].get(EXTRA) or '').replace('$$', '$')
    extra = extra.rstrip() + '\n' + '\n'.join(result['missing']) + '\n'
    override = {'services': {SERVICE: {'environment': {EXTRA: extra.replace('$', '$$')}}}}
    try:
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as error:
        raise ConfigError(f'Cannot create {output}: {error.strerror}') from None
    try:
        with os.fdopen(descriptor, 'w') as handle:
            json.dump(override, handle, indent=2)
        after = deployment.render([*deployment.files, output])
        remaining = deployment.compare([output])
        for rendered in (before, after):
            rendered['services'][SERVICE]['environment'].pop(EXTRA, None)
        if before != after or remaining['hidden'] or remaining['conflict']:
            raise ConfigError('The result would change more than the hidden statements')
    except BaseException:
        output.unlink()
        raise
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('check', 'reconcile'))
    parser.add_argument('--container', default=CONTAINER)
    parser.add_argument('--env-file', type=Path, default=ROOT / '.env')
    parser.add_argument('--compose-file', action='append', help="instead of the running container's files; repeatable")
    parser.add_argument('--output', type=Path, help='reconcile: new private override, for example /etc/rootedops/NAME.json')
    parser.add_argument('--direct-docker', action='store_true', help='call docker without sudo')
    args = parser.parse_args(argv)
    if (args.action == 'reconcile') != bool(args.output):
        parser.error('--output is required by reconcile, and only there')
    docker = ['docker'] if args.direct_docker else ['sudo', 'docker']
    env_file = args.env_file if args.env_file.is_file() else None
    deployment = inspect(docker, args.container, env_file, args.compose_file)
    if args.action == 'check':
        result = deployment.compare()
        report(result, deployment.files)
        if blocking(result):
            print('FAILED: WordPress would not receive every setting of this checkout. See "Preserved overrides" in '
                  'docs/operations/websites-and-publication.md')
            return 1
        print('PASS: no override hides a setting of this checkout')
        return 0
    result = reconcile(deployment, args.output)
    print(f'Wrote {args.output}. It adds only: ' + ', '.join(result['hidden']))
    print('Nothing was recreated. Use these files, in this order, from now on:')
    print('  ' + ' '.join(f'-f {path}' for path in [*deployment.files, args.output]))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except ConfigError as error:
        sys.exit(f'STOP: {error}')
    except (KeyError, TypeError, OSError):
        sys.exit('STOP: the configuration could not be read; check Docker access and the Compose files privately')
