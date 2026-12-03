#!/usr/bin/env python3
"""Small native orchestration workload. NOT full_restore or application recovery.

Uses the production worker's phase/owner locks, process identity and receipts.
The controller selects this executable only through a sealed, explicit workload.
"""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time
import recovery_worker as worker
from recovery_orchestrator import Blocked, digest, read, repository_seal, write


def perform(request, directory, run, diagnostic):
    c=request['candidate'];phase=request['phase'];root=Path(c['environment']);backup=Path(c['backup'])
    if c.get('workload')!='orchestration-fixture':raise Blocked('fixture_workload_must_be_explicit')
    if worker.machine_id()!=c['machine_id'] or repository_seal(c['repository'])!=request['source']:
        raise Blocked('fixture_source_or_target_changed')
    if (root/'ORCHESTRATION_FIXTURE').read_text().strip()!='synthetic-only-v1':
        raise Blocked('dedicated_fixture_target_required')
    if not os.statvfs(backup).f_flag & os.ST_RDONLY:raise Blocked('fixture_source_not_read_only')
    if any(json.loads(worker.capture(['ip',family,'-j','route','show','default'])) for family in ('-4','-6')):
        raise Blocked('fixture_guest_has_default_route')
    if digest(backup/'SHA256SUMS')!=c['manifest_sha256'] or digest(backup/'fixture-inventory.json')!=c['inventory_sha256']:
        raise Blocked('fixture_input_identity_changed')
    if shutil.disk_usage(root).free < c.get('min_free_bytes',16*1024**2):raise Blocked('insufficient_resources')
    worker.verify_inputs(backup)
    payload=json.loads((backup/'synthetic.json').read_text())
    if payload!={'scope':'synthetic-only','rows':[[1,'synthetic-alpha'],[2,'synthetic-beta']]}:
        raise Blocked('invalid_synthetic_fixture')
    db=root/'synthetic.sqlite'
    evidence={'scope':'Native synthetic orchestration only; no application images, full restore or provider acceptance',
              'workload':'orchestration-fixture','full_restore_invoked':False,'checks':1}
    if phase=='clean':
        if db.exists() or (root/'RESTORE_STARTED').exists():raise Blocked('fixture_partial_target_preserved')
    elif phase=='restore':
        write(root/'RESTORE_STARTED',{'scope':'synthetic-only'},exclusive=True)
        with sqlite3.connect(db) as connection:
            connection.execute('CREATE TABLE recovery_fixture(id INTEGER PRIMARY KEY,marker TEXT NOT NULL)')
            connection.executemany('INSERT INTO recovery_fixture VALUES(?,?)',payload['rows'])
        # Durable data exists while the controller is interrupted. Worker survives.
        delay=c.get('fixture_restore_delay',30)
        if type(delay) is not int or not 0<=delay<=300:raise Blocked('invalid_fixture_delay')
        time.sleep(delay)
    elif phase=='readiness' and request['attempt']==1 and c.get('fixture_readiness_failure') is True:
        raise Blocked('service_starting')
    elif phase in ('audit','readiness','application','evidence'):
        with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as connection:
            rows=connection.execute('SELECT id,marker FROM recovery_fixture ORDER BY id').fetchall()
        if [list(r) for r in rows]!=payload['rows']:raise Blocked('fixture_roundtrip_mismatch')
        evidence['checks']=2
        evidence['scopes']=[evidence['scope']]
    elif phase not in ('identity','inputs','images','preflight','startup'):
        raise Blocked('unsupported_fixture_phase')
    return evidence


if __name__=='__main__':
    os.umask(0o077)
    try:print(json.dumps(worker.worker(json.load(sys.stdin),phase_runner=perform)))
    except Exception:
        print(json.dumps({'status':'blocked','classification':'fixture_worker_prerequisite_failed'}))
        raise SystemExit(2) from None
