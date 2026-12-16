"""One restricted reconciliation cycle. No policy enrollment or mapping activation."""
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from commerce_catalog_tax import (collect, compile_policy, inspect_cohort,
                                  mp_call, origin, policy_digest, private_json,
                                  readiness_projection, request, target)

PARTIES = ('erp', 'worker', 'woo', 'checkout')
LIMIT = 4


class Blocked(Exception):
    pass


def require(test):
    if not test:
        raise Blocked()


def prepare(base, snapshot, day):
    rows, links, woo = snapshot
    findings, _ = inspect_cohort(rows, links, woo, {}, day)
    selected, changes = [], {}
    projected = deepcopy(findings)
    for row in rows:
        key = str(row['ecommerce_id'])
        item = projected[key]
        if row['lifecycle_state'] not in ('active', 'draft', 'review_required'):
            continue
        if item['woo_change']:
            # An existing sellable product must never change taxability mid-cycle.
            if row['lifecycle_state'] == 'active':
                raise Blocked()
            changes[key] = item['woo_change']
            item.update(issue=None, woo=item['woo_change']['after'])
        if not item['issue']:
            selected.append(key)
    plan = compile_policy(base, rows, projected, selected)
    require(plan['ready'] and base.get('enabled') is True and base.get('prepayment_required') is True
            and base['valid_from'] <= day <= base['valid_through'])
    # Construct the only authorized delta independently, preserving every other term.
    allowed = deepcopy(base)
    gis = allowed['co_gis']
    gis['item_classifications'] = {}
    gis['item_reviews'] = {}
    for key in selected:
        review = projected[key]['review']
        code = review['item']
        require(allowed['item_classes'].get(code) in (None, 'grocery_food', 'cultivation_supply', 'other_reviewed'))
        allowed['item_classes'][code] = review['commercial_class']
        gis['item_reviews'][code] = review['name']
        gis['item_classifications'][code] = review['gis_classification']
    require(plan['policy'] == allowed)
    active = {target(row): plan['mappings'][target(row)] for row in rows if row['lifecycle_state'] == 'active'}
    # Draft mappings may be staged, but are absent from the checkout allowlist.
    packet = dict(rows=rows, active=active, staged=plan['mappings'], policy=allowed,
                  digest=plan['policy_sha256'], site_key=base['site_key'])
    return packet, findings, changes, plan


class Services:
    def __init__(self, config):
        self.config = config
        peers = config['participants']
        require(set(peers) == set(PARTIES))
        require(len({origin(peer['origin']) for peer in peers.values()}) == 4)
        require(len({peer['authorization'] for peer in peers.values()}) == 4)

    def snapshot(self):
        return collect(self.config, {})

    def mp(self, payload):
        return mp_call(self.config, payload, readonly=False)

    def project(self, job, change):
        require(self.peer('woo', 'project', dict(job=job, change=change)) == dict(verified=job))

    def peer(self, party, action, payload):
        remote = self.config['participants'][party]
        path = '/catalog/v1/' + action
        if action == 'observed':
            path += '/' + payload['job']
        return request(origin(remote['origin']), remote['authorization'], path,
                       'GET' if action == 'observed' else 'POST',
                       None if action == 'observed' else payload,
                       ca_file=remote.get('ca_file') or self.config.get('tls_ca_file'),
                       client_cert=remote.get('client_cert') or self.config.get('tls_client_cert'),
                       client_key=remote.get('client_key') or self.config.get('tls_client_key'))


def initialize(db, base):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
          job TEXT PRIMARY KEY, packet TEXT NOT NULL, attempts INTEGER NOT NULL,
          due INTEGER NOT NULL, state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events(job TEXT, at INTEGER, state TEXT);
        CREATE TABLE IF NOT EXISTS policies(digest TEXT PRIMARY KEY, policy TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS channel(id INTEGER PRIMARY KEY CHECK(id=1), seed TEXT, current TEXT);
    """)
    seed = policy_digest(base)
    with db:
        db.execute('INSERT OR IGNORE INTO channel VALUES(1,?,?)', (seed, seed))
        db.execute('INSERT OR IGNORE INTO policies VALUES(?,?)', (seed, json.dumps(base)))
    require(db.execute('SELECT seed FROM channel').fetchone()[0] == seed)


def status(api, row, result):
    if row.get('erp_item_code'):
        api.mp(dict(action='record', ecommerce_id=row['ecommerce_id'], revision=row['revision'],
                    erp_item_code=row['erp_item_code'], result=result))


def _has_uncertain_commit(db, job):
    return db.execute(
        "SELECT 1 FROM events WHERE job=? AND state='committing' "
        "AND rowid > COALESCE((SELECT MAX(rowid) FROM events WHERE job=? AND state='recovered'), 0)",
        (job, job),
    ).fetchone() is not None


def cycle(api, db, now):
    day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    previous, raw = db.execute('SELECT digest,policy FROM policies JOIN channel ON current=digest').fetchone()
    base = json.loads(raw)
    snapshot = api.snapshot()
    rows, links, woo = snapshot
    findings, _ = inspect_cohort(rows, links, woo, {}, day)
    for row in rows:
        result = findings[str(row['ecommerce_id'])]
        if result['issue'] and not result['woo_change']:
            status(api, row, dict(issue=result['issue']))
    try:
        packet, findings, changes, plan = prepare(base, snapshot, day)
    except Blocked:
        for row in rows:
            if findings[str(row['ecommerce_id'])]['review']:
                status(api, row, dict(issue='business_review'))
        return 'business_review'
    digest = packet['digest']
    job = policy_digest(packet)
    packet['job'] = job
    packet['previous'] = previous
    with db:
        db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,0,0,'pending')", (job, json.dumps(packet)))
    stored_raw, attempts, due, state = db.execute(
        'SELECT packet,attempts,due,state FROM jobs WHERE job=?', (job,)
    ).fetchone()
    if state not in ('ready', 'recovered') and digest == previous:
        stored_previous = json.loads(stored_raw).get('previous')
        if stored_previous:
            previous = stored_previous
            packet['previous'] = previous
    uncertain = _has_uncertain_commit(db, job)

    def observe():
        observed = {}
        for party in PARTIES:
            result = api.peer(party, 'observed', dict(job=job))
            require(result == dict(job=job, party=party, digest=digest, active_sha256=policy_digest(packet['active'])))
            observed[party] = result['digest']
        return observed

    if state == 'ready' and not changes and digest == previous:
        try:
            observe()
        except Exception:
            try:
                api.mp(dict(action='revoke', provider='woocommerce', site_key=base['site_key'],
                            job=job, digest=digest, reason='observation_failed'))
            except Exception:
                pass
            with db:
                db.execute('INSERT INTO events VALUES(?,?,?)', (job, now, 'revoked'))
                db.execute("UPDATE jobs SET state='policy_pending', attempts=0, due=0 WHERE job=?", (job,))
            return 'policy_pending'
        return 'ready'
    if state == 'ready' or attempts >= LIMIT or due > now:
        return 'sync_failed' if attempts >= LIMIT or state == 'ready' else 'pending'

    def event(stage):
        db.execute('INSERT INTO events VALUES(?,?,?)', (job, now, stage))
        db.execute('UPDATE jobs SET state=? WHERE job=?', (stage, job))

    def pending(issue):
        for row in rows:
            result = findings[str(row['ecommerce_id'])]
            if row['lifecycle_state'] != 'active' and result['review'] and result['issue'] in (None, 'woo_tax_status_review'):
                status(api, row, dict(result['review'], review_id=result['review']['name'], issue=issue))

    with db:
        db.execute('UPDATE jobs SET attempts=attempts+1,due=? WHERE job=?', (now + 60 * 2**attempts, job))
        event('synchronizing')
    try:
        if not uncertain:
            pending('synchronizing')
        for party in PARTIES:
            response = api.peer(party, 'stage', packet)
            require(response == dict(staged=job, compatible=True, retained=previous))
        with db:
            event('staged')
        for change in changes.values():
            api.project(job, change)
        fresh, results, residual, plan = prepare(base, api.snapshot(), day)
        require(policy_digest(fresh) == job and not residual)
        for party in PARTIES:
            require(api.peer(party, 'activate', dict(job=job, previous=previous)) == dict(active=job))
        with db:
            event('verifying')
        observed = observe()
        fresh, results, residual, plan = prepare(base, api.snapshot(), day)
        require(policy_digest(fresh) == job and not residual)
        records = {}
        for row in rows:
            key = str(row['ecommerce_id'])
            if row['lifecycle_state'] in ('active', 'draft', 'review_required') and not results[key]['issue']:
                records[key] = readiness_projection(results[key], observed, plan, row)
        with db:
            event('committing')
        response = api.mp(dict(action='commit', provider='woocommerce', site_key=base['site_key'],
                               job=job, previous=previous, digest=digest, observed=observed,
                               rows=rows, results=records))
        require(response == dict(committed=digest))
        with db:
            db.execute('INSERT OR IGNORE INTO policies VALUES(?,?)', (digest, json.dumps(plan['policy'])))
            db.execute('UPDATE channel SET current=?', (digest,))
            event('ready')
        return 'ready'
    except Exception:
        issue = 'sync_failed' if attempts + 1 >= LIMIT else 'policy_pending'
        with db:
            event(issue)
        # An uncertain commit may already have succeeded. Do not overwrite its receipt.
        if not _has_uncertain_commit(db, job):
            pending(issue)
        return issue


def recover(api, db, job, now, *, rollback=False):
    """Operator-authorized recovery of an interrupted or failed catalog rollout."""
    row = db.execute('SELECT packet,state FROM jobs WHERE job=?', (job,)).fetchone()
    require(row is not None)
    packet = json.loads(row[0])
    previous = packet['previous']
    current_digest = db.execute('SELECT current FROM channel WHERE id=1').fetchone()[0]
    # Refuse to roll back a job that is already the committed channel policy unless explicitly requested.
    if row[1] == 'ready' and current_digest == packet['digest'] and not rollback:
        raise Blocked()
    if rollback:
        require(current_digest in (previous, packet['digest']))
        require(db.execute('SELECT 1 FROM policies WHERE digest=?', (previous,)).fetchone() is not None)
    results = {}
    for party in PARTIES:
        res = api.peer(party, 'recover', dict(job=job, previous=previous, rollback=rollback))
        if rollback:
            require(isinstance(res, dict) and res.get('active_digest') == previous)
        results[party] = res
    if rollback:
        api.mp(dict(action='revoke', provider='woocommerce', site_key=packet['site_key'],
                    job=job, digest=packet['digest'], reason='interrupted_rollout'))
    with db:
        if rollback:
            db.execute('UPDATE channel SET current=? WHERE id=1', (previous,))
        db.execute('INSERT INTO events VALUES(?,?,?)', (job, now, 'recovered'))
        db.execute("UPDATE jobs SET state='recovered', attempts=0, due=0 WHERE job=?", (job,))
    return dict(recovered=job, parties=results, current_digest=previous if rollback else current_digest)


def main():
    os.umask(0o077)
    args = sys.argv[1:]
    config_path = args[0]
    config = private_json(config_path)
    state = Path(os.environ['STATE_DIRECTORY'])
    with (state / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = sqlite3.connect(state / 'catalog.sqlite')
        base = config['channel_tax_policy']
        require(base['site_key'] == config['site_key'])
        initialize(db, base)
        if len(args) >= 3 and args[1] == '--recover':
            rollback = '--rollback' in args[3:]
            print(json.dumps(recover(Services(config), db, args[2], int(time.time()), rollback=rollback), sort_keys=True))
        else:
            print(cycle(Services(config), db, int(time.time())))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit('Catalog synchronization unavailable')
