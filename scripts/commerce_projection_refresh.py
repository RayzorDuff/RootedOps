"""Renew the runtime files of authorized commerce components when .env changed, during a reviewed upgrade.

A component keeps running on the copy of its settings in /run/rootedops. After a change in .env that copy is old: the
component uses the earlier credential, and the next reboot refuses to start it. An upgrade therefore renews the copy.

Only credentials are renewed. A change of what the component may reach or do (another database, login, origin or
merchant, a function that is switched on) is not: it is named, and it needs its own reviewed activation. A component
without an authorization is never touched, a held one stays off, and no value is ever printed.
"""
import hashlib
from pathlib import Path
import re
import tempfile
from urllib.parse import parse_qsl, unquote, urlsplit

import commerce_component_deploy as scoped
from commerce_order_worker_env import dotenv_dsn

SHIPPING = 'mp-shipping.env'
CREDENTIAL = re.compile(r'[A-Z0-9_]+_(AUTHORIZATION|TOKEN|KEY|SECRET|CLIENT_ID)')
DSN = re.compile(r'[A-Z_]+_DSN|MP_SHIPPING_DATABASE_URL')
PICKUP, TRACKING = 'MP_SHIPPING_USPS_PICKUP_', 'MP_SHIPPING_USPS_TRACKING_'
OFF = {'', '0', 'false', 'no', 'off'}


def settings(data):
    found = {}
    for line in data.decode().splitlines():
        name, separator, value = line.partition('=')
        if separator:
            found[name.strip()] = value.strip()
    return found


def on(value):
    return str(value or '').strip('\'"').strip().lower() not in OFF


def database(value):
    """Everything of a database address except the password, or None when it cannot be compared."""
    try:
        text = dotenv_dsn(value)
        if '://' in text:
            url = urlsplit(text)
            found = dict(parse_qsl(url.query), host=url.hostname, port=str(url.port or 5432), dbname=unquote(url.path[1:]), user=unquote(url.username or ''))
        else:
            parts = re.findall(r"(\w+)\s*=\s*('(?:[^'\\]|\\.)*'|\S+)", text)
            found = {key: item.strip("'") for key, item in parts}
            found['port'] = found.get('port', '5432')
        found.pop('password', None)
        return found if found.get('user') or found.get('service') else None
    except ValueError:
        return None


def allowed(component, name, old, new, authorized):
    """May an upgrade renew this setting? old or new is None when the setting is absent."""
    if DSN.fullmatch(name):
        return old is not None and new is not None and database(old) is not None and database(old) == database(new)
    if CREDENTIAL.fullmatch(name) and not name.startswith(PICKUP):
        return new is not None  # without it an enabled function would fail
    if name in (PICKUP + 'ENABLED', PICKUP + 'PRODUCTION_AUTHORIZED'):
        return not on(new)  # an upgrade never switches carrier pickups on
    if name.startswith(PICKUP):
        return True  # address and wording of pickups; without the two settings above they do nothing
    if name.startswith(TRACKING):
        return not on(new) or 'usps-tracking' in authorized
    # The existing upgrade rule: checkout gets its read-only product source when it had none.
    return component == 'checkout-tax' and name == 'COMMERCE_CATALOG_ERP_ORIGIN' and old is None


def files(keeper, component):
    """Names of the runtime files that this component's installed units read and that .env yields."""
    names = [SHIPPING] if component.startswith('usps-') else [scoped.ROLE_FILES[r] for r in scoped.COMPONENT_ROLES[component]]
    runtime, _ = keeper.unit_files(component)  # a local override can replace the file
    return [n for n in names if n in runtime and (keeper.run_dir / n).is_file()]


def approved(keeper):
    """Digests that a refresh recorded before it changed anything: an interrupted one is finished, not refused."""
    record = keeper.load() if keeper.enrolled() else None
    return {c: {n: f['sha256'] for n, f in found['files'].items()} for c, found in (record or {'components': {}})['components'].items()}


def review(keeper, roles=('operator',)):
    """What an upgrade would renew, and what it must not. Reads only; names of settings, never values.
    roles: the caller installs these completely, so any change of theirs is part of its own review."""
    from commerce_standing import Refused, read_private, sha
    authorized, recorded, refresh, refused, finishing = keeper.authorized(), approved(keeper), {}, {}, []
    for component in authorized:
        try:
            for name in files(keeper, component):
                current, wanted = read_private(keeper.run_dir / name), keeper.projected(component, name)[1]
                started = current != wanted and recorded.get(component, {}).get(name) == sha(wanted)
                stale_marker = current == wanted and marker_names_file(component) and not marker_fits(keeper, component, wanted)
                if stale_marker and recorded.get(component, {}).get(name) == sha(wanted) or started:
                    finishing.append(component)
                    refresh.setdefault(component, [])
                if current == wanted:
                    continue
                old, new = settings(current), settings(wanted)
                changed = sorted(n for n in old.keys() | new.keys() if old.get(n) != new.get(n))
                scope = [] if started or set(scoped.COMPONENT_ROLES.get(component, ())) & set(roles) else [n for n in changed if not allowed(component, n, old.get(n), new.get(n), authorized)]
                if scope:
                    refused[component] = scope
                else:
                    refresh.setdefault(component, []).extend(changed)
        except Refused as exc:
            refused[component] = str(exc)
        except (OSError, ValueError) as exc:  # the message may quote a setting
            refused[component] = type(exc).__name__
    for component in refused:
        refresh.pop(component, None)
    return dict(refresh=refresh, refused=refused, finishing=sorted(set(finishing) - set(refused)),
                endpoints_to_start=keeper.stopped_endpoints())


def blockers(found):
    """For the deployment plan. Setting names only."""
    return ['reviewed_activation_required:' + component + (':' + ','.join(why) if isinstance(why, list) else '')
            for component, why in sorted(found['refused'].items())]


def marker_names_file(component):
    return component in scoped.CATALOG_PROJECTIONS or component == 'stock'


def marker_fits(keeper, component, body):
    digest = hashlib.sha256(body).hexdigest()
    lines = (keeper.run_dir / keeper.markers(component)[0]).read_text().splitlines()
    return (f'projection:{digest}' if component == 'stock' else f'{component}:{digest}') in lines


def new_marker(keeper, component, body):
    """The same authorization for the renewed file, or None when it does not name the file."""
    from commerce_standing import Refused
    import deploy_commerce_release_b as deploy
    if component in scoped.CATALOG_PROJECTIONS:
        return f'{component}:{hashlib.sha256(body).hexdigest()}\n'.encode()
    if component != 'stock':
        return None
    before = (keeper.run_dir / keeper.markers(component)[0]).read_text().splitlines()
    with tempfile.TemporaryDirectory() as folder:
        candidate = Path(folder) / scoped.ROLE_FILES['stock']
        candidate.touch(mode=0o600)
        candidate.write_bytes(body)
        try:
            text = deploy.authorize_stock(keeper.etc_dir / 'commerce-stock.json', candidate, keeper.runtime_root, run=keeper.run)['authorization']
        except (ValueError, OSError):
            raise Refused('The stock publication target could not be read with the new credential') from None
    if [x for x in before if not x.startswith('projection:')] != [x for x in text.splitlines() if not x.startswith('projection:')]:
        raise Refused('The new stock credential reaches another target, or the stock policy changed. Activate stock again')
    return text.encode()


def refresh(keeper, roles=('operator',)):
    """Renew every file that review allows. The caller has drained the scheduled workers. Safe to repeat."""
    from commerce_standing import Refused, UNITS, write_private, sha
    found, done = review(keeper, roles), []
    if found['refused']:
        raise Refused('These components need a reviewed activation: ' + ', '.join(sorted(found['refused'])))
    prepared = {}
    for component in found['refresh']:  # everything that can be refused is found before the first change
        if any(keeper.active(u) in ('active', 'activating') for u in UNITS[component] if u.endswith('.timer')):
            raise Refused(f'{component} is running. Its timer must be stopped before its settings change')
        bodies = {n: keeper.projected(component, n)[1] for n in files(keeper, component)}
        marker = new_marker(keeper, component, next(iter(bodies.values()))) if bodies else None
        prepared[component] = (bodies, marker)
    sockets = {c: [u for u in UNITS[c] if u.endswith('.socket') and keeper.active(u) in ('active', 'activating')] for c in prepared}
    covered = approved(keeper)
    # First every private record, because components can share a file. If this stops half way, the next boot or the
    # next run finishes with these digests.
    for component, (bodies, marker) in prepared.items():
        keeper.expect(component, {n: sha(b) for n, b in bodies.items()}, sha(marker) if marker else None, sockets[component])
    for component, (bodies, marker) in prepared.items():
        for unit in sockets[component]:
            if keeper.systemctl('stop', unit).returncode:
                raise Refused(f'{unit} did not stop')
        if component in scoped.COMPONENT_RUNTIME:
            keeper.drain(scoped.running_instances(scoped.COMPONENT_RUNTIME[component][1], lambda c: keeper.run(c, text=True, capture_output=True)))
        elif UNITS[component][0].endswith('.timer'):
            keeper.drain(keeper.services(component))
        for name, body in bodies.items():
            write_private(keeper.run_dir / name, body)
        if marker:
            for name in keeper.markers(component):
                write_private(keeper.run_dir / name, marker)
        if component not in covered:
            start(keeper, sockets[component])
        done.append(component)
    waiting = keeper.stopped_endpoints()
    start(keeper, waiting)
    if waiting:
        keeper.endpoints_started(waiting)
    return dict(refreshed={c: found['refresh'][c] for c in done}, endpoints_started=waiting)


def start(keeper, units):
    from commerce_standing import Refused
    for unit in units:
        if keeper.systemctl('start', unit).returncode or keeper.active(unit) not in ('active', 'activating'):
            raise Refused(f'{unit} did not start again. Correct the cause and run the upgrade again')
