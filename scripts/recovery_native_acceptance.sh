#!/usr/bin/env bash
# FUTURE disposable-host procedure. Never run during the existing Test3 B/C work.
set -euo pipefail
: "${RECOVERY_REPOSITORY:?absolute clean integration checkout required}"
: "${RECOVERY_STATE_ROOT:?absolute private new state root required}"
: "${RECOVERY_PLAN:?absolute reviewed two-candidate plan required}"
: "${RECOVERY_EXISTING_REHEARSAL_FINISHED:?set yes only after native B/C owner releases the host}"
[[ "$RECOVERY_EXISTING_REHEARSAL_FINISHED" == yes ]]
cd "$RECOVERY_REPOSITORY"
SCRIPT="$RECOVERY_REPOSITORY/scripts/recovery_orchestrator.py"
action="${1:?prepare|start|status|interrupt|resume|duplicate|boundary|report|contracts}"
case "$action" in
  contracts)
    python3 -m unittest discover -s tests -p test_recovery_orchestrator.py -v
    python3 -m unittest discover -s tests -p test_recovery_second_pass.py -v
    ;;
  prepare)
    : "${RECOVERY_SYNTHETIC_ATTESTATION:?private reviewed synthetic-input attestation JSON required}"
    sudo python3 - "$RECOVERY_PLAN" "$RECOVERY_SYNTHETIC_ATTESTATION" <<'PY'
import hashlib,json,sys
from pathlib import Path
p=json.loads(Path(sys.argv[1]).read_text()); a=json.loads(Path(sys.argv[2]).read_text())
assert a['scope']=='synthetic-only' and a['private_records_present'] is False
assert a['reviewed_plan_sha256']==hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest()
cs=p['candidates']; assert len(cs)==2
assert len({c['machine_id'] for c in cs})==2
assert len({c['transport']['container_id'] for c in cs})==2
assert all(c['transport']['kind']=='qga' and c['shutdown'] is True for c in cs)
assert all((c.get('workload')=='orchestration-fixture' or c.get('startup_checks')) and c.get('application_checks') for c in cs)
assert all(x['script']!='scripts/recovery_http_acceptance.py' for c in cs for x in c['application_checks'])
PY
    [[ -z "$(sudo git status --porcelain --untracked-files=no)" ]]
    sudo python3 "$SCRIPT" prepare "$RECOVERY_PLAN" --repository "$RECOVERY_REPOSITORY" \
      --state-root "$RECOVERY_STATE_ROOT" --authorize-isolated
    ;;
  *)
    : "${RECOVERY_RUN:?set to prepare output directory}"
    RUN_ID="$(basename "$RECOVERY_RUN")"
    [[ "$RUN_ID" =~ ^[a-f0-9]{32}$ ]]
    UNIT="rootedops-orchestration-$RUN_ID"
    launch() {
      sudo systemd-run --unit="$UNIT" --property=Type=exec --property=Restart=no \
        --property=UMask=0077 --property=KillMode=process --property=StandardOutput=null \
        --property=StandardError=null -- /usr/bin/python3 "$SCRIPT" resume "$RECOVERY_RUN"
    }
    case "$action" in
      start) launch ;;
      status|report) sudo python3 "$SCRIPT" "$action" "$RECOVERY_RUN" ;;
      interrupt)
        # Kill only the controller; the exact main PID must match its birth record.
        MAIN_PID="$(sudo systemctl show "$UNIT" --property=MainPID --value)"
        sudo python3 - "$RECOVERY_REPOSITORY" "$RECOVERY_RUN" "$MAIN_PID" <<'PY'
import sys
sys.path.insert(0,sys.argv[1]+'/scripts')
import recovery_orchestrator as o
from pathlib import Path
s=o.read(Path(sys.argv[2])/'state.json'); p=s['controller']
assert s['status']=='running' and p['pid']==int(sys.argv[3]) and o.active(p)
assert s['phase'] not in ('launch','shutdown'), 'Interrupt a dispatched target worker, not host lifecycle'
attempt=s['attempts'].get(s['candidate']+':'+s['phase'])
assert attempt, 'Wait for worker dispatch first'
plan=o.read(Path(sys.argv[2])/'plan.json')
c=next(c for c in plan['candidates'] if c['id']==s['candidate'])
assert o.Transport(plan,c).invoke('inspect',s['phase'],attempt)['status']=='running', 'Wait for a live worker'
PY
        sudo systemctl kill --kill-whom=main --signal=SIGKILL "$UNIT"
        sudo python3 "$SCRIPT" status "$RECOVERY_RUN"
        ;;
      resume)
        if sudo systemctl is-active --quiet "$UNIT"; then
          echo "Controller is already active; inspect status" >&2; exit 2
        fi
        sudo systemctl reset-failed "$UNIT" || true
        # Failed transient units may still be loaded. Do not overwrite a live unit.
        sudo systemctl stop "$UNIT"
        launch
        ;;
      duplicate)
        # Must be invoked while status reports a live controller.
        set +e
        OUTPUT="$(sudo python3 "$SCRIPT" start "$RECOVERY_RUN")"
        RESULT=$?
        set -e
        [[ "$RESULT" -eq 2 && "$OUTPUT" == *controller_or_target_busy* ]]
        ;;
      boundary) sudo python3 "$SCRIPT" stop "$RECOVERY_RUN" ;;
      *) exit 2 ;;
    esac
    ;;
esac
