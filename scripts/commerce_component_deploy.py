"""Component-scoped, additive installation and catalog endpoint enablement.

Used by ``deploy_commerce_release_b.py`` (``plan``/``install --components ...``,
``enable-catalog``, ``disable-catalog`` and ``catalog-status``). A scoped install
writes only the selected components' units, role projections and socket bind
drop-ins. Units of other components are never rewritten, so their running
services and scheduled workers keep running and need no drain. A selected
component that is running or authorized is refused when the install would change
it; an install that changes nothing is a successful no-op.

``plan`` and ``install --dry-run`` compute exactly the blockers the real install
enforces.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import tempfile
import time
from pathlib import Path

COMPONENT_UNIT_FILES = {
    'operator': ('rootedops-order-operator.service',),
    'receiver': ('rootedops-order-receiver.service',),
    'checkout-tax': ('rootedops-checkout-tax.service',),
    'catalog-participants': ('rootedops-catalog-participant@.service',),
    'catalog-tax': ('rootedops-catalog-tax.service', 'rootedops-catalog-tax.timer'),
    'catalog-requests': ('rootedops-catalog-requests.socket', 'rootedops-catalog-requests@.service'),
    'catalog-metadata': ('rootedops-catalog-metadata.socket', 'rootedops-catalog-metadata@.service'),
    'tax-metadata': ('rootedops-tax-metadata.socket', 'rootedops-tax-metadata@.service'),
    'admission': ('rootedops-order-admission.service', 'rootedops-order-admission.timer'),
    'gift-admission': ('rootedops-order-admission.service', 'rootedops-order-admission.timer'),
    'postage': ('rootedops-postage-reconciliation.service', 'rootedops-postage-reconciliation.timer'),
    'notifications': ('rootedops-commerce-notifications.service', 'rootedops-commerce-notifications.timer'),
    'stock': ('rootedops-stock-publisher.service', 'rootedops-stock-publisher.timer'),
    'woo-scheduler': ('rootedops-woo-scheduler.service', 'rootedops-woo-scheduler.timer'),
}
COMPONENT_ROLES = {
    'operator': ('operator',), 'receiver': ('receiver',), 'checkout-tax': ('checkout-tax',),
    'catalog-participants': ('catalog-participant',), 'catalog-tax': ('catalog-tax',),
    'catalog-requests': ('catalog-requests',), 'catalog-metadata': ('catalog-metadata',),
    'tax-metadata': ('tax-metadata',),
    'admission': ('worker',), 'gift-admission': ('gift-worker',), 'postage': ('postage',),
    'notifications': ('notifications',), 'stock': ('stock',), 'woo-scheduler': ('woo-scheduler',),
}
# Units whose activity means the component is running (instances are matched by prefix).
COMPONENT_RUNTIME = {
    'catalog-requests': ('rootedops-catalog-requests.socket', 'rootedops-catalog-requests@'),
    'catalog-metadata': ('rootedops-catalog-metadata.socket', 'rootedops-catalog-metadata@'),
    'tax-metadata': ('rootedops-tax-metadata.socket', 'rootedops-tax-metadata@'),
}
LEGACY_STOCK_UNITS = ('dank-woo-stock.timer', 'dank-woo-stock.service')
CATALOG_PORTS = {'catalog-requests': 8104, 'catalog-metadata': 8105, 'tax-metadata': 8106}
ROLE_FILES = {'catalog-requests': 'commerce-catalog-requests.env', 'catalog-metadata': 'commerce-catalog-metadata.env',
              'tax-metadata': 'commerce-tax-metadata.env',
              'checkout-tax': 'commerce-checkout-tax.env', 'catalog-tax': 'commerce-catalog-tax.env',
              'catalog-participant': 'commerce-catalog-participant.env', 'operator': 'commerce-order-operator.env',
              'receiver': 'commerce-order-receiver.env', 'worker': 'commerce-order-worker.env',
              'gift-worker': 'commerce-order-worker.env', 'postage': 'commerce-postage.env',
              'notifications': 'commerce-notifications.env', 'stock': 'commerce-stock.env',
              'woo-scheduler': 'commerce-woo-scheduler.env'}
CATALOG_PROJECTIONS = {'catalog-requests': 'commerce-catalog-requests.env',
                       'catalog-metadata': 'commerce-catalog-metadata.env',
                       'tax-metadata': 'commerce-tax-metadata.env'}
CATALOG_WORKFLOWS = {'catalog-requests': 'RoCatRequests001', 'catalog-metadata': 'RoCatMetadata001',
                     'tax-metadata': 'RoTaxMeta0000001'}
OUTCOMES_WORKFLOW = 'RoCatOutcomes001'
SANDBOX_KEYS = ('User', 'Group', 'WorkingDirectory', 'Environment', 'StateDirectory', 'StateDirectoryMode',
                'NoNewPrivileges', 'ProtectSystem', 'ProtectHome', 'BindReadOnlyPaths', 'PrivateTmp',
                'PrivateDevices', 'RestrictAddressFamilies', 'RestrictSUIDSGID', 'ProtectKernelTunables',
                'ProtectKernelModules', 'ProtectControlGroups', 'CapabilityBoundingSet', 'UMask')


def _run(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, **kwargs)


# --- unit and projection analysis -------------------------------------------------------

def selected_unit_files(components):
    names = []
    for component in components:
        for name in COMPONENT_UNIT_FILES[component]:
            if name not in names:
                names.append(name)
    return names


def unit_changes(repo, systemd_dir, names, render):
    """Return [{unit, state: new|unchanged|update, sha256}] for repository units."""
    result = []
    for name in names:
        text = render(repo / 'config' / 'systemd' / name)
        if 'WantedBy=' in text:
            raise ValueError(f'Unit {name} must not define WantedBy= (writers stay inactive on install)')
        target = systemd_dir / name
        if not target.exists():
            state = 'new'
        elif target.is_symlink() or not target.is_file():
            state = 'unsafe'
        else:
            state = 'unchanged' if target.read_text() == text else 'update'
        result.append(dict(unit=name, state=state, sha256=hashlib.sha256(text.encode()).hexdigest(), text=text))
    return result


def unit_settings(text, section='Service'):
    """Ordered (key, value) pairs of one section of a rendered unit."""
    pairs, current = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(('#', ';')):
            continue
        if line.startswith('[') and line.endswith(']'):
            current = line[1:-1]
            continue
        if current == section and '=' in line:
            key, value = line.split('=', 1)
            pairs.append((key.strip(), value.strip()))
    return pairs


def sandbox_paths(text):
    return [value.lstrip('-') for key, value in unit_settings(text) if key == 'BindReadOnlyPaths' and value]


def projection_change(dotenv, run_dir, role_file, role, project):
    """Compare the projection an install would write with the staged one, byte for byte."""
    staged = run_dir / role_file
    with tempfile.TemporaryDirectory() as tmp:
        candidate = Path(tmp) / role_file
        project(dotenv, candidate, role)
        data = candidate.read_bytes()
    if not staged.exists():
        return 'new', hashlib.sha256(data).hexdigest()
    if staged.is_symlink() or not staged.is_file():
        return 'unsafe', hashlib.sha256(data).hexdigest()
    return ('unchanged' if staged.read_bytes() == data else 'update'), hashlib.sha256(data).hexdigest()


def stale_projections(dotenv, run_dir, project, components=None):
    """Staged credential files that differ from .env. An installer or an activation has to renew them."""
    stale = set()
    for component, roles in COMPONENT_ROLES.items():
        # The order worker file belongs to one of two roles; its own activation checks which.
        if (components and component not in components) or component in ('admission', 'gift-admission'):
            continue
        for role in roles:
            if (run_dir / ROLE_FILES[role]).is_file():
                try:
                    state = projection_change(dotenv, run_dir, ROLE_FILES[role], role, project)[0]
                except (SystemExit, ValueError, OSError):
                    state = 'update'  # .env no longer yields this role
                if state != 'unchanged':
                    stale.add(component)
    return sorted(stale)


CHECKOUT_CATALOG_SETTINGS = ('COMMERCE_CATALOG_ERP_READ_AUTHORIZATION', 'COMMERCE_CATALOG_ERP_ORIGIN')


def _settings(data):
    return dict(line.split('=', 1) for line in data.decode().splitlines() if '=' in line)


def refresh_checkout_catalog(dotenv, run_dir, project, *, dry_run=False):
    """Give an authorized checkout service its read-only ERPNext catalog settings during an upgrade.

    The tax policy and its authorization do not change. Any other difference from .env is a credential
    renewal and still needs its own reviewed activation.
    """
    staged = run_dir / ROLE_FILES['checkout-tax']
    if not (run_dir / 'commerce-checkout-tax-authorized').is_file() or not staged.is_file() or staged.is_symlink():
        return 'not_applicable'
    with tempfile.TemporaryDirectory() as tmp:
        candidate = Path(tmp) / 'candidate.env'
        project(dotenv, candidate, 'checkout-tax')
        wanted = _settings(candidate.read_bytes())
    current = _settings(staged.read_bytes())
    if not all(wanted.get(name) for name in CHECKOUT_CATALOG_SETTINGS):
        return 'catalog_settings_missing'
    if current == wanted:
        return 'current'
    if {k: v for k, v in wanted.items() if k not in CHECKOUT_CATALOG_SETTINGS} != \
            {k: v for k, v in current.items() if k not in CHECKOUT_CATALOG_SETTINGS} \
            or any(name in current and current[name] != wanted[name] for name in CHECKOUT_CATALOG_SETTINGS):
        return 'renewal_required'
    if not dry_run:
        project(dotenv, staged, 'checkout-tax')
    return 'pending' if dry_run else 'refreshed'


# --- runtime state --------------------------------------------------------------------

def unit_state(name, run=_run):
    result = run(['systemctl', 'show', '-p', 'LoadState', '-p', 'ActiveState', '-p', 'SubState', name])
    props = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    return props.get('LoadState', 'unknown'), props.get('ActiveState', 'unknown')


def running_instances(prefix, run=_run):
    result = run(['systemctl', 'list-units', '--plain', '--no-legend', '--all', '--state=active,activating,deactivating',
                  prefix + '*.service'])
    return [line.split()[0] for line in result.stdout.splitlines() if line.strip()]


def component_active(component, run=_run):
    units = COMPONENT_RUNTIME.get(component)
    if units is None:
        active = []
        for name in COMPONENT_UNIT_FILES[component]:
            if '@.' in name:
                active.extend(running_instances(name.split('@')[0] + '@', run))
            elif unit_state(name, run)[1] != 'inactive' and unit_state(name, run)[0] == 'loaded':
                active.append(name)
        return active
    socket_unit, prefix = units
    active = [socket_unit] if unit_state(socket_unit, run)[1] not in ('inactive', 'failed', 'unknown') else []
    return active + running_instances(prefix, run)


def unrelated_active_services(components, run=_run):
    """Active RootedOps/Dank services outside the selection; reported, never stopped."""
    result = run(['systemctl', 'list-units', '--plain', '--no-legend', '--state=active,activating',
                  'rootedops-*', 'dank-*'])
    mine = set()
    for component in components:
        for name in COMPONENT_UNIT_FILES[component]:
            mine.add(name.split('@')[0] + ('@' if '@' in name else ''))
    active = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        unit = line.split()[0]
        if not any(unit == m or (m.endswith('@') and unit.startswith(m)) for m in mine):
            active.append(unit)
    return sorted(active)


# --- network binding and firewall --------------------------------------------------------

def local_addresses(run=_run):
    result = run(['ip', '-j', 'address'])
    try:
        data = json.loads(result.stdout or '[]')
    except ValueError:
        return set()
    return {info['local'] for item in data for info in item.get('addr_info', []) if info.get('local')}


def listeners(port, run=_run):
    result = run(['ss', '-H', '-ltnp', f'sport = :{port}'])
    found = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 4:
            addr = fields[3].rsplit(':', 1)[0].strip('[]')
            owner = ' '.join(fields[5:]) if len(fields) > 5 else ''
            found.append((addr, owner))
    return found


def installed_bind(systemd_dir, component):
    conf = systemd_dir / f'rootedops-{component}.socket.d' / 'bind.conf'
    if not conf.is_file():
        return None
    listens = [line.split('=', 1)[1].strip() for line in conf.read_text().splitlines()
               if line.startswith('ListenStream=') and line.split('=', 1)[1].strip()]
    return listens[-1] if listens else None


def bind_text(address, port):
    return f'[Socket]\nListenStream=\nListenStream={address}:{port}\n'


def validate_bind(component, address, systemd_dir, *, run=_run):
    """Return (problems, info) for binding one catalog socket to address:port."""
    port = CATALOG_PORTS[component]
    problems, info = [], dict(component=component, listen=f'{address}:{port}')
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return [f'invalid_bind_address:{component}'], info
    if ip.is_unspecified or not (ip.is_loopback or ip.is_private):
        return [f'bind_address_not_private:{component}'], info
    if not ip.is_loopback and address not in local_addresses(run):
        problems.append(f'bind_address_not_local:{address}')
    ours = unit_state(f'rootedops-{component}.socket', run)[1] == 'active'
    current = installed_bind(systemd_dir, component)
    for addr, owner in listeners(port, run):
        wildcard = addr in ('0.0.0.0', '*', '::')
        same = addr == address
        if not (wildcard or same):
            info.setdefault('other_listeners_same_port', []).append(addr)
            continue
        if ours and current == f'{addr}:{port}' and same:
            continue
        problems.append(f'port_in_use:{addr}:{port}')
    return problems, info


def ufw_status(run=_run):
    try:
        result = run(['ufw', 'status'])
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def parse_ufw_rules(status):
    """Parse ``ufw status`` ALLOW rules into (to_address, port_spec, origin) tuples."""
    rules = []
    for line in status.splitlines():
        line = line.split('#', 1)[0].rstrip()
        match = re.match(r'^(?P<to>.+?)\s{2,}ALLOW(?: IN)?\s+(?P<origin>.+)$', line)
        if not match:
            continue
        to_tokens = match.group('to').replace('(v6)', '').split()
        origin = match.group('origin').replace('(v6)', '').strip().split()[0]
        address, port_spec = 'Anywhere', ''
        for token in to_tokens:
            if re.fullmatch(r'\d+(?::\d+)?(?:/(?:tcp|udp))?', token):
                port_spec = token
            elif token != 'Anywhere' and not token.startswith('('):
                address = token
        rules.append((address, port_spec, origin))
    return rules


def _port_matches(spec, port):
    if not spec:
        return True  # an address-only rule admits every port
    number, _, proto = spec.partition('/')
    if proto and proto != 'tcp':
        return False
    if ':' in number:
        low, high = number.split(':')
        return int(low) <= port <= int(high)
    return int(number) == port


def _covers(network, address):
    if network == 'Anywhere':
        return True
    try:
        return ipaddress.ip_address(address) in ipaddress.ip_network(network, strict=False)
    except ValueError:
        return False


def firewall_check(binds, source, *, run=_run):
    """Verify the host firewall admits ``source`` to each catalog bind and exposes it to nobody else.

    An active ufw is read through its rules. Without one, the installed nftables ruleset is evaluated; an
    unreadable or undetermined ruleset is a blocker, not an approval.
    Returns dict(ok, state, missing, exposure, undetermined, commands)."""
    status = ufw_status(run)
    report = dict(state='unknown', missing=[], exposure=[], undetermined=[], commands=[])
    if status is None or 'Status: active' not in status:
        import nft_input_check
        return nft_input_check.check(binds, source, run=run)
    report['state'] = 'ufw_active'
    rules = parse_ufw_rules(status)
    source_net = ipaddress.ip_network(source, strict=False)
    for bind in binds:
        address, port = bind['listen'].rsplit(':', 1)
        port = int(port)
        if ipaddress.ip_address(address).is_loopback:
            continue
        admitted = False
        for to_address, port_spec, origin in rules:
            if not (_covers(to_address, address) and _port_matches(port_spec, port)):
                continue
            if origin == 'Anywhere':
                report['exposure'].append(f'{to_address} {port_spec or "any"} from Anywhere')
                continue
            try:
                if source_net.subnet_of(ipaddress.ip_network(origin, strict=False)):
                    admitted = True
            except (ValueError, TypeError):
                continue
        if not admitted:
            report['missing'].append(bind['listen'])
            report['commands'].append(
                f"sudo ufw allow proto tcp from {source} to {address} port {port} "
                f"comment 'RootedOps {bind['component']} endpoint for n8n'")
    report['ok'] = not report['missing'] and not report['exposure']
    return report


# --- scoped plan and install ------------------------------------------------------------

def scoped_plan(*, repo, systemd_dir, run_dir, dotenv, components, render, project, validate_roles,
                runtime_root, check_runtime, catalog_bind=None, n8n_source=None, stock_policy=None, run=_run):
    blockers, warnings = [], []
    roles = sorted({role for component in components for role in COMPONENT_ROLES[component]})
    role_check = validate_roles(dotenv, roles) if dotenv else dict(ok=False, failed_roles=roles)
    if not role_check['ok']:
        blockers.append('role_environment_requirements')
    runtime = check_runtime(runtime_root / '.commerce-venv')
    if not runtime['ok']:
        blockers.append('runtime_venv_not_ready')
    units = unit_changes(repo, systemd_dir, selected_unit_files(components), render)
    for unit in units:
        if unit['state'] == 'unsafe':
            blockers.append('unsafe_installed_unit:' + unit['unit'])
        for path in sandbox_paths(unit['text']):
            if not Path(path).exists():
                blockers.append('sandbox_path_missing:' + path)
    projections = []
    if role_check['ok']:
        for role in roles:
            state, digest = projection_change(dotenv, run_dir, ROLE_FILES[role], role, project)
            if state == 'unsafe':
                blockers.append('unsafe_projection:' + ROLE_FILES[role])
            projections.append(dict(role=role, target=ROLE_FILES[role], state=state, sha256=digest))
    binds = []
    for component in components:
        if component not in CATALOG_PORTS:
            continue
        current = installed_bind(systemd_dir, component)
        if catalog_bind:
            problems, info = validate_bind(component, catalog_bind, systemd_dir, run=run)
            blockers.extend(problems)
            info['state'] = 'unchanged' if current == info['listen'] else ('new' if current is None else 'update')
            binds.append(info)
        elif current:
            binds.append(dict(component=component, listen=current, state='unchanged'))
        else:
            warnings.append(f'catalog_endpoint_loopback_only:{component}')
            binds.append(dict(component=component, listen=f'127.0.0.1:{CATALOG_PORTS[component]}', state='default'))
    firewall = None
    if n8n_source:
        firewall = firewall_check(binds, n8n_source, run=run)
        if firewall['missing']:
            blockers.append('firewall_rule_missing')
        if firewall['exposure']:
            blockers.append('firewall_public_exposure')
        if firewall['undetermined'] or firewall['state'] == 'nft_unavailable':
            blockers.append('firewall_state_unknown')
    elif any(not b['listen'].startswith('127.') for b in binds):
        warnings.append('firewall_not_validated: pass --n8n-source <n8n network CIDR>')
    stock_check = None
    if 'stock' in components and stock_policy is not None:
        # Before anything asks the operator to stop the previous publisher.
        stock_check = stock_preflight(stock_policy, runtime_root, run=run)
        blockers.extend(stock_check['problems'])
    if 'stock' in components:
        # One stock publisher per host: the legacy cutover unit and this component would double-publish.
        for legacy in LEGACY_STOCK_UNITS:
            load, active_state = unit_state(legacy, run)
            if load == 'loaded' and active_state in ('active', 'activating', 'reloading'):
                blockers.append('legacy_stock_publisher_active:' + legacy)
    changes = {}
    for component in components:
        names = set(COMPONENT_UNIT_FILES[component])
        changed = [u['unit'] for u in units if u['unit'] in names and u['state'] != 'unchanged']
        changed += [p['target'] for p in projections if p['role'] in COMPONENT_ROLES[component] and p['state'] != 'unchanged']
        changed += [b['listen'] for b in binds if b['component'] == component and b['state'] in ('new', 'update')]
        changes[component] = changed
        active = component_active(component, run)
        markers = [m for m in _component_markers(component) if (run_dir / m).exists()]
        if changed and active:
            blockers.append(f'selected_component_active:{component}')
        if changed and markers:
            blockers.append(f'selected_component_authorized:{component}')
    return dict(
        ok=not blockers, mode='component', components=components, blockers=blockers, warnings=warnings,
        roles=roles, role_requirements=role_check, runtime_venv=runtime,
        units=[{k: v for k, v in u.items() if k != 'text'} for u in units],
        projections=projections, binds=binds, firewall=firewall, changes=changes, stock_policy_check=stock_check,
        unrelated_active_services=unrelated_active_services(components, run),
        unrelated_units_untouched=True,
        next_steps=_next_steps(components, blockers, changes, projections, firewall),
    )


def stock_preflight(policy, runtime_root, *, run=_run):
    """The proposed stock policy against the running WordPress, by the runtime that will publish. Reads only."""
    if not policy.is_file():
        return dict(ok=False, problems=['stock_policy_missing:' + str(policy)])
    result = run([str(runtime_root / '.commerce-venv/bin/python'), '-B', str(runtime_root / 'scripts/commerce_stock_publish_local.py'),
                  '--preflight', '--config', str(policy)])
    try:
        report = json.loads(result.stdout.strip().splitlines()[-1])
        return dict(ok=report['ok'] is True, problems=list(report['problems']), proposed_cutoff=report.get('proposed_cutoff'), shop=report.get('shop'))
    except (ValueError, IndexError, KeyError, TypeError):
        return dict(ok=False, problems=['stock_policy_check_failed'])


def _component_markers(component):
    from deploy_commerce_release_b import COMPONENT_MARKERS
    return COMPONENT_MARKERS[component]


def _next_steps(components, blockers, changes, projections=(), firewall=None):
    steps = []
    for blocker in blockers:
        if blocker.startswith(('selected_component_active:', 'selected_component_authorized:')):
            component = blocker.split(':', 1)[1]
            if component in CATALOG_PORTS:
                steps.append(f'Disable {component} first: sudo python3 scripts/deploy_commerce_release_b.py '
                             f'disable-catalog --component {component} (then install, then enable-catalog again)')
            else:
                units = ' '.join(u for u in COMPONENT_UNIT_FILES[component] if u.endswith(('.timer', '.service'))
                                 and not (u.endswith('.service') and u[:-8] + '.timer' in COMPONENT_UNIT_FILES[component]))
                steps.append(f'Stop {component} first: sudo python3 scripts/deploy_commerce_release_b.py rollback --component {component}; '
                             f'sudo systemctl stop {units} '
                             f'(then install, then activate --component {component} with the reviewed policy hash '
                             'and start it again)')
        elif blocker == 'firewall_rule_missing':
            steps.append('Add the reported ufw rule(s), then re-run plan' if firewall and firewall.get('commands') else
                         'The nftables rules drop the n8n network. Admit it in the existing chain, then re-run plan')
        elif blocker == 'firewall_public_exposure' and firewall and firewall.get('commands'):
            steps.append('Review and add the reported nftables table, make it persistent, then re-run plan')
        elif blocker == 'firewall_state_unknown':
            steps.append('Run plan with sudo so the nftables ruleset can be read; review firewall.undetermined by hand')
        elif blocker.startswith('port_in_use:'):
            steps.append(f'{blocker}: choose a different private address for --catalog-bind; '
                         'never share an address and port with another listener')
        elif blocker.startswith('sandbox_path_missing:'):
            steps.append(f'{blocker}: deploy the complete RootedOps checkout at the runtime root')
    if not blockers:
        digests = {p['target']: p['sha256'] for p in projections}
        for component in components:
            if component in CATALOG_PORTS:
                digest = digests.get(CATALOG_PROJECTIONS[component], '<projection sha256 from catalog-status>')
                steps.append(f'After install, enable when authorized: sudo python3 scripts/deploy_commerce_release_b.py '
                             f'enable-catalog --component {component} --confirm-projection-sha256 {digest}')
    return list(dict.fromkeys(steps))


def scoped_install(plan, *, repo, systemd_dir, run_dir, dotenv, project, atomic_write, render,
                   catalog_bind=None, systemd_reload=True, run=_run):
    """Apply a successful scoped plan. Writes nothing outside the selection."""
    if not plan['ok']:
        raise RuntimeError('Plan has blockers')
    written = []
    for unit in plan['units']:
        if unit['state'] in ('new', 'update'):
            text = render(repo / 'config' / 'systemd' / unit['unit'])
            if hashlib.sha256(text.encode()).hexdigest() != unit['sha256']:
                raise RuntimeError(f"{unit['unit']} changed after planning; plan again")
            atomic_write(systemd_dir / unit['unit'], text, mode=0o644)
            written.append(unit['unit'])
    for projection in plan['projections']:
        if projection['state'] in ('new', 'update'):
            run_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(run_dir, 0o700)
            target = run_dir / projection['target']
            previous = target.read_bytes() if target.is_file() else None
            project(dotenv, target, projection['role'])
            if hashlib.sha256(target.read_bytes()).hexdigest() != projection['sha256']:
                # The private .env changed after planning: restore and refuse.
                if previous is None:
                    target.unlink()
                else:
                    atomic_write(target, previous.decode(), mode=0o600)
                raise RuntimeError(f"{projection['target']} differs from the reviewed plan; plan again")
            written.append(projection['target'])
    if catalog_bind:
        for bind in plan['binds']:
            if bind['state'] in ('new', 'update'):
                address, port = bind['listen'].rsplit(':', 1)
                atomic_write(systemd_dir / f"rootedops-{bind['component']}.socket.d" / 'bind.conf',
                             bind_text(address, port), mode=0o644)
                written.append(f"rootedops-{bind['component']}.socket.d/bind.conf")
    reloaded = False
    if written and systemd_reload and systemd_dir == Path('/etc/systemd/system'):
        run(['systemctl', 'daemon-reload'], check=True)
        reloaded = True
    return dict(written=written, daemon_reloaded=reloaded, no_changes=not written, writers_activated=False)


# --- catalog enablement ---------------------------------------------------------------

def projection_sha256(run_dir, component):
    path = run_dir / CATALOG_PROJECTIONS[component]
    if not path.is_file() or path.is_symlink():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sandbox_self_test(component, unit_text, run_dir, *, run=_run):
    """Run the endpoint's --self-test inside the installed unit's exact sandbox (transient unit)."""
    settings = unit_settings(unit_text)
    exec_start = next(value for key, value in settings if key == 'ExecStart')
    props = []
    for key, value in settings:
        if key in SANDBOX_KEYS:
            props += ['-p', f'{key}={value}']
    cred_name = 'tax-metadata.env' if component == 'tax-metadata' else 'catalog.env'
    props += ['-p', f'LoadCredential={cred_name}:{run_dir / CATALOG_PROJECTIONS[component]}']
    unit = f'rootedops-{component}-selftest-{secrets.token_hex(4)}'
    command = ['systemd-run', '--wait', '--pipe', '--quiet', '--collect', f'--unit={unit}'] + props + \
        ['--'] + exec_start.split() + ['--self-test']
    result = run(command, timeout=120)
    try:
        report = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        report = dict(ok=False, error='self-test produced no report', exit_status=result.returncode,
                      stderr=result.stderr.strip()[-400:])
    report['exit_status'] = result.returncode
    report['ok'] = bool(report.get('ok')) and result.returncode == 0
    return report


def _endpoint_token(component, run_dir):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if component == 'tax-metadata':
        from commerce_tax_metadata_endpoint import TOKEN_ENV, read_projection
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'tax-metadata.env').write_bytes((run_dir / CATALOG_PROJECTIONS[component]).read_bytes())
            settings, _ = read_projection(tmp, component)
        return settings.get(TOKEN_ENV, '')
    from commerce_catalog_endpoint import SERVICES, read_projection
    service = component.split('-', 1)[1]
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, 'catalog.env').write_bytes((run_dir / CATALOG_PROJECTIONS[component]).read_bytes())
        settings, _ = read_projection(tmp, component)
    return settings.get(SERVICES[service]['token'], '')


def _endpoint_http(component, listen, run_dir, method, path, *, body_dict=None, timeout=10):
    token = _endpoint_token(component, run_dir)
    host, port = listen.rsplit(':', 1)
    body = json.dumps(body_dict).encode() if body_dict is not None else b''
    headers = [
        f'{method} {path} HTTP/1.1',
        f'Host: {host}',
        f'Authorization: Bearer {token}',
        'Connection: close',
    ]
    if body_dict is not None:
        headers.append('Content-Type: application/json')
        headers.append(f'Content-Length: {len(body)}')
    request = ('\r\n'.join(headers) + '\r\n\r\n').encode() + body
    data = b''
    with socket.create_connection((host, int(port)), timeout=timeout) as conn:
        conn.sendall(request)
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
    head, _, resp_body = data.partition(b'\r\n\r\n')
    status = int(head.split()[1]) if head else 0
    try:
        payload = json.loads(resp_body or b'{}')
    except ValueError:
        payload = {}
    return status, payload


def endpoint_health(component, listen, run_dir, *, timeout=10):
    """GET /v1/health over the reviewed bind with the projection's token (never printed)."""
    return _endpoint_http(component, listen, run_dir, 'GET', '/v1/health', timeout=timeout)


def endpoint_bootstrap_run(component, listen, run_dir, *, timeout=90):
    """POST /v1/run (reason=bootstrap) to populate the initial tax-metadata cache automatically."""
    return _endpoint_http(
        component, listen, run_dir, 'POST', '/v1/run',
        body_dict={'reason': 'bootstrap', 'interval_seconds': 21600, 'max_age_hours': 20, 'warn_expiry_days': 14},
        timeout=timeout,
    )


def enable_catalog(component, *, repo, systemd_dir, run_dir, confirm_sha256, render, activate, rollback,
                   dotenv=None, project=None, health_attempts=10, run=_run, bootstrap_run=None):
    """configure -> verify -> authorize -> start -> health [-> bootstrap for tax-metadata]; fence again on failure."""
    steps = []
    report = dict(component=component, enabled=False, steps=steps)
    names = COMPONENT_UNIT_FILES[component]
    changes = unit_changes(repo, systemd_dir, names, render)
    if any(u['state'] != 'unchanged' for u in changes):
        report['error'] = 'Installed units differ from the checkout; run install --components first'
        report['units'] = [{k: v for k, v in u.items() if k != 'text'} for u in changes]
        return report
    steps.append('units_match_checkout')
    digest = projection_sha256(run_dir, component)
    if digest is None:
        report['error'] = 'The role projection is not staged; run install --components first'
        return report
    if digest != confirm_sha256:
        report['error'] = 'Projection SHA-256 mismatch; review the staged projection before enabling'
        return report
    if dotenv and stale_projections(dotenv, run_dir, project, [component]):
        report['error'] = 'The staged projection no longer matches .env; run install --components first'
        return report
    steps.append('projection_reviewed')
    service_unit = next(u for u in changes if u['unit'].endswith('@.service'))
    selftest = sandbox_self_test(component, service_unit['text'], run_dir, run=run)
    report['sandbox_self_test'] = selftest
    if not selftest['ok']:
        report['error'] = 'The endpoint cannot run inside its sandbox; nothing was authorized'
        return report
    steps.append('sandbox_self_test_passed')
    listen = installed_bind(systemd_dir, component) or f'127.0.0.1:{CATALOG_PORTS[component]}'
    report['listen'] = listen
    activate(component, run_dir, run_dir / CATALOG_PROJECTIONS[component], confirm_sha256)
    steps.append('authorized')
    socket_unit = f'rootedops-{component}.socket'
    started = run(['systemctl', 'start', socket_unit])
    if started.returncode != 0:
        rollback(component, run_dir)
        report['error'] = f'{socket_unit} did not start; authorization removed again'
        report['detail'] = started.stderr.strip()[-400:]
        return report
    steps.append('socket_started')
    status, payload, last_error = 0, {}, None
    for _ in range(health_attempts):
        try:
            status, payload = endpoint_health(component, listen, run_dir)
            break
        except OSError as exc:
            last_error = f'{type(exc).__name__}: {exc}'
            time.sleep(1)
    report['health'] = dict(status=status, authorized=payload.get('authorized'), configured=payload.get('configured'),
                            problem=payload.get('problem'), authorization_problem=payload.get('authorization_problem'),
                            error=last_error)
    if payload.get('cache') is not None:
        report['health']['cache'] = payload['cache']
    if status != 200 or payload.get('authorized') is not True or payload.get('configured') is not True:
        run(['systemctl', 'stop', socket_unit])
        rollback(component, run_dir)
        report['error'] = 'Health check failed; the socket was stopped and the authorization removed'
        return report
    steps.append('health_verified')
    if component == 'tax-metadata':
        cache_info = payload.get('cache') or {}
        cache_state = cache_info.get('status')
        if cache_state != 'fresh':
            runner = bootstrap_run or endpoint_bootstrap_run
            try:
                boot_status, boot_payload = runner(component, listen, run_dir)
            except OSError as exc:
                boot_status, boot_payload = 0, {'error': f'{type(exc).__name__}: {exc}'}
            boot_cache_info = boot_payload.get('cache') or {}
            report['bootstrap'] = dict(
                http_status=boot_status,
                status=boot_payload.get('status'),
                cache_sha256=boot_payload.get('cache_sha256') or boot_cache_info.get('cache_sha256'),
                valid_through=boot_payload.get('valid_through') or boot_cache_info.get('valid_through'),
                error=boot_payload.get('error'),
            )
            boot_cache = boot_cache_info.get('status')
            if boot_status != 200 or boot_payload.get('status') not in ('ok', 'idle', 'attention') or boot_cache != 'fresh':
                run(['systemctl', 'stop', socket_unit])
                rollback(component, run_dir)
                report['error'] = 'Initial tax-metadata cache bootstrap failed; the socket was stopped and authorization removed'
                return report
            cache_info = boot_cache_info
        else:
            report['bootstrap'] = dict(
                skipped=True,
                reason='already_fresh',
                cache_sha256=cache_info.get('cache_sha256'),
                valid_through=cache_info.get('valid_through'),
            )
        raw_cache_path = cache_info.get('cache_path')
        if raw_cache_path and Path(raw_cache_path).is_file():
            mode = stat.S_IMODE(Path(raw_cache_path).stat().st_mode)
            if (mode & 0o440) != 0o440:
                run(['systemctl', 'stop', socket_unit])
                rollback(component, run_dir)
                report['error'] = (
                    f'Tax metadata cache at {raw_cache_path} has mode {oct(mode)}; '
                    'expected owner+group readable (0640) for checkout-tax service identity'
                )
                return report
            report['bootstrap']['cache_mode'] = oct(mode)
        steps.append('metadata_cache_bootstrapped')
    report['enabled'] = True
    workflow = CATALOG_WORKFLOWS[component]
    report['next_step'] = (
        f'Publish the scheduled workflow last: python3 scripts/install_n8n_workflows.py publish '
        f'--workflow-id {OUTCOMES_WORKFLOW} --workflow-id {workflow} (or publish them in the n8n editor in that order)')
    return report


def disable_catalog(component, *, run_dir, rollback, run=_run, drain_seconds=300):
    """Stop new connections, wait for running instances, then remove the authorization."""
    socket_unit = f'rootedops-{component}.socket'
    stopped = run(['systemctl', 'stop', socket_unit])
    prefix = COMPONENT_RUNTIME[component][1]
    deadline = time.monotonic() + drain_seconds
    while running_instances(prefix, run) and time.monotonic() < deadline:
        time.sleep(2)
    remaining = running_instances(prefix, run)
    result = rollback(component, run_dir)
    return dict(component=component, socket_stopped=stopped.returncode == 0, running_instances=remaining,
                drained=not remaining, removed_markers=result.get('removed_markers', []),
                writers_fenced=result.get('writers_fenced', False),
                next_step=(f'Unpublish {CATALOG_WORKFLOWS[component]} in n8n if processing stays off; '
                           'queued requests remain queued in MushroomProcess'))


def catalog_status(component, *, repo, systemd_dir, run_dir, render, run=_run):
    changes = unit_changes(repo, systemd_dir, COMPONENT_UNIT_FILES[component], render)
    marker = run_dir / f'{component}-authorized'
    digest = projection_sha256(run_dir, component)
    authorized = False
    if marker.is_file() and digest:
        authorized = marker.read_text().strip() == f'{component}:{digest}'
    listen = installed_bind(systemd_dir, component) or f'127.0.0.1:{CATALOG_PORTS[component]}'
    status = dict(component=component, units=[{k: v for k, v in u.items() if k != 'text'} for u in changes],
                  listen=listen, projection_staged=digest is not None, projection_sha256=digest,
                  authorized=authorized, socket_state=unit_state(f'rootedops-{component}.socket', run)[1],
                  running_instances=running_instances(COMPONENT_RUNTIME[component][1], run))
    if authorized and status['socket_state'] == 'active':
        try:
            code, payload = endpoint_health(component, listen, run_dir, timeout=5)
            status['health'] = dict(status=code, authorized=payload.get('authorized'),
                                    configured=payload.get('configured'), problem=payload.get('problem'))
            if payload.get('cache') is not None:
                status['health']['cache'] = payload['cache']
        except OSError as exc:
            status['health'] = dict(error=f'{type(exc).__name__}: {exc}')
    return status
