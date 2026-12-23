"""Read-only evaluation of the installed nftables rules for one private listener.

Used on hosts that manage nftables directly instead of ufw. It answers two questions about a TCP listener:
does the ruleset admit the reviewed source network, and does it stop every other sender? Rules it cannot
interpret (for example iptables compatibility matches) make the answer "undetermined", never "safe".
"""
import ipaddress
import json

ACCEPT, DROP = 'accept', 'drop'
OUTSIDE = '203.0.113.10'  # RFC 5737: stands for any sender outside the reviewed network
IGNORED = {'counter', 'log', 'comment', 'limit_burst'}


class Unreadable(ValueError):
    pass


def ruleset(run):
    try:
        result = run(['nft', '-j', 'list', 'ruleset'])
    except FileNotFoundError:
        return None
    if result.returncode:
        return None
    try:
        items = json.loads(result.stdout)['nftables']
    except (ValueError, KeyError, TypeError):
        return None
    chains, rules, sets = {}, {}, {}
    for item in items:
        for kind, body in item.items():
            if kind == 'chain':
                chains[body['family'], body['table'], body['name']] = body
            elif kind == 'rule':
                rules.setdefault((body['family'], body['table'], body['chain']), []).append(body.get('expr', []))
            elif kind in ('set', 'map'):
                sets[body['family'], body['table'], body['name']] = body.get('elem', [])
    return dict(chains=chains, rules=rules, sets=sets)


def _value_matches(value, wanted, table, data):
    """True, False or None (unknown) for one right-hand side."""
    if isinstance(wanted, str) and wanted.startswith('@'):
        wanted = {'set': data['sets'].get((*table, wanted[1:]))}
        if wanted['set'] is None:
            return None
    if isinstance(wanted, list):
        wanted = {'set': wanted}
    if isinstance(wanted, dict):
        if 'elem' in wanted:
            return _value_matches(value, wanted['elem'].get('val'), table, data)
        if 'set' in wanted:
            results = [_value_matches(value, one, table, data) for one in wanted['set']]
            return True if True in results else None if None in results else False
        if 'range' in wanted:
            low, high = wanted['range']
            try:
                if isinstance(value, int):
                    return int(low) <= value <= int(high)
                return ipaddress.ip_address(low) <= ipaddress.ip_address(value) <= ipaddress.ip_address(high)
            except (TypeError, ValueError):
                return None
        if 'prefix' in wanted:
            try:
                net = ipaddress.ip_network(f"{wanted['prefix']['addr']}/{wanted['prefix']['len']}", strict=False)
                return ipaddress.ip_address(value) in net
            except (KeyError, TypeError, ValueError):
                return None
        return None
    if isinstance(value, int):
        return value == wanted if isinstance(wanted, int) else None
    if isinstance(wanted, str) and wanted.endswith('*'):
        return value.startswith(wanted[:-1])
    return value == wanted


def _match(expr, packet, table, data):
    left, op = expr.get('left'), expr.get('op')
    key = None
    if isinstance(left, dict) and 'payload' in left:
        key = left['payload'].get('protocol'), left['payload'].get('field')
    elif isinstance(left, dict) and 'meta' in left:
        key = 'meta', left['meta'].get('key')
    elif isinstance(left, dict) and 'ct' in left:
        key = 'ct', left['ct'].get('key')
    if key not in packet:
        # Another protocol's header (IPv6, UDP, ICMP) cannot be in this IPv4 TCP packet.
        return False if key and key[0] in ('ip6', 'udp', 'icmp', 'icmpv6', 'arp') else None
    value = packet[key]
    if value is None:
        return None
    result = _value_matches(value, expr.get('right'), table, data)
    if result is None or op in ('==', 'in'):
        return result
    return not result if op == '!=' else None


def _outcomes(chain, packet, data, depth=0):
    """Every verdict the chain may reach; 'continue' means it returned without one."""
    if depth > 16:
        raise Unreadable('chain depth')
    family, table, _ = chain
    found = set()
    for exprs in data['rules'].get(chain, []):
        certain, verdicts = True, None
        for expr in exprs:
            name, body = next(iter(expr.items()))
            if name == 'match':
                matched = _match(body, packet, (family, table), data)
                if matched is False:
                    break
                certain = certain and matched is True
            elif name in (ACCEPT, DROP):
                verdicts = {name}
            elif name == 'reject':
                verdicts = {DROP}
            elif name == 'return':
                verdicts = {'continue'}
            elif name in ('jump', 'goto'):
                target = body.get('target') if isinstance(body, dict) else None
                verdicts = _outcomes((family, table, target), packet, data, depth + 1)
                if name == 'jump' and 'continue' in verdicts:
                    found |= verdicts - {'continue'}
                    verdicts = None
            elif name not in IGNORED:
                # limit, iptables compatibility and anything newer: the rule may or may not apply.
                certain = False
                target = name == 'xt' and body.get('type') == 'target' and body.get('name') not in ('LOG', 'NFLOG')
                if target or name in ('vmap', 'queue', 'tproxy', 'synproxy'):
                    verdicts = {ACCEPT, DROP}
        else:
            if verdicts:
                found |= verdicts
                if certain:
                    return found
    return found | {'continue'}


def verdict(data, packet):
    """'accept' only if every base chain accepts; 'drop' if one certainly drops; otherwise 'undetermined'."""
    uncertain = False
    for key, chain in data['chains'].items():
        if chain.get('hook') not in ('prerouting', 'input') or chain.get('type') != 'filter' or key[0] not in ('ip', 'inet'):
            continue
        outcomes = _outcomes(key, packet, data)
        if 'continue' in outcomes:
            outcomes = outcomes - {'continue'} | {chain.get('policy', ACCEPT)}
        if outcomes == {DROP}:
            return DROP
        uncertain = uncertain or outcomes != {ACCEPT}
    return 'undetermined' if uncertain else ACCEPT


def packet(source, address, port, interface):
    return {('ip', 'saddr'): source, ('ip', 'daddr'): address, ('ip', 'protocol'): 'tcp', ('tcp', 'dport'): port,
            ('meta', 'l4proto'): 'tcp', ('meta', 'nfproto'): 'ipv4', ('meta', 'protocol'): 'ip',
            ('meta', 'iifname'): interface, ('meta', 'iif'): interface, ('ct', 'state'): 'new'}


def interface_for(address, run):
    """The local interface that carries this source address, or None."""
    result = run(['ip', '-j', 'route', 'get', address])
    try:
        return json.loads(result.stdout or '[]')[0].get('dev')
    except (ValueError, IndexError, AttributeError):
        return None


def check(binds, source, *, run):
    """Same report as the ufw check: ok, state, missing, exposure, undetermined and exact commands."""
    report = dict(state='nftables', ok=False, missing=[], exposure=[], undetermined=[], commands=[])
    data = ruleset(run)
    if data is None:
        report['state'] = 'nft_unavailable'
        return report
    net = ipaddress.ip_network(source, strict=False)
    host = str(next(net.hosts()) + 1) if net.num_addresses > 4 else str(net.network_address)
    interface = interface_for(host, run)
    guarded = []
    for bind in binds:
        address, port = bind['listen'].rsplit(':', 1)
        if ipaddress.ip_address(address).is_loopback:
            continue
        for sender, dev, wanted, target in ((host, interface, ACCEPT, 'missing'),
                                            (OUTSIDE, 'outside-interface', DROP, 'exposure')):
            result = verdict(data, packet(sender, address, int(port), dev))
            if result == 'undetermined':
                report['undetermined'].append(f"{bind['listen']} from {source if target == 'missing' else 'other senders'}")
            elif result != wanted:
                report[target].append(bind['listen'] if target == 'missing' else f"{bind['listen']} accepts other senders")
        guarded.append((address, port))
    report['ok'] = not (report['missing'] or report['exposure'] or report['undetermined'])
    if report['exposure']:
        address = guarded[0][0]
        ports = ', '.join(sorted({port for _, port in guarded}))
        # Own table, default accept: nothing else on the host changes and nothing is flushed.
        report['commands'] = [
            "sudo nft -f - <<'EOF'\n"
            'table inet rootedops_catalog_endpoints {\n'
            '  chain input {\n'
            '    type filter hook input priority -10; policy accept;\n'
            f'    iifname "lo" ip daddr {address} tcp dport {{ {ports} }} accept\n'
            f'    ip saddr {net} ip daddr {address} tcp dport {{ {ports} }} accept\n'
            f'    ip daddr {address} tcp dport {{ {ports} }} drop\n'
            '  }\n'
            '}\n'
            'EOF']
    return report
