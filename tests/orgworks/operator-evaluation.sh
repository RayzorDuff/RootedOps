#!/usr/bin/env bash
# Bounded single-owner Test3 evaluation of the reviewed candidate images.
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
infra=$(realpath "$root/../RootedOps-MailFlow")
revision=8afaffc37a99958085f1278a541eab5a25f76975
org_unit=orgworks-final-evaluation
mail_unit=mailflow-final-evaluation
case "${1:-status}" in
    status) systemctl --user --no-pager show -p Id -p ActiveState "$org_unit" "$mail_unit"; exit ;;
    stop)
        for unit in "$mail_unit" "$org_unit"; do
            if systemctl --user is-active --quiet "$unit"; then systemctl --user stop "$unit"; fi
        done
        exit ;;
    start) ;;
    *) echo 'Use start, status or stop.' >&2; exit 2 ;;
esac
umask 077
exec 9>"$HOME/.orgworks-final-evaluation.lock"
flock -n 9
for item in backend frontend; do
    case "$item" in
        backend) expected=sha256:9c841f4c98e60ebe105a3897934c67601875681fbc8ff92ecd02aaf010fc48e5 ;;
        frontend) expected=sha256:e9c17f8f7e93096965648c5cfddded8ab0c526c3eb6bb32f922585f39ba67f66 ;;
    esac
    [[ $(sudo -n docker inspect --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}' \
        "rootedops/mailflow-$item:dev-${revision:0:12}") == "$expected $revision" ]]
done
python_bin=${ORGWORKS_PYTHON:-/tmp/orgworks-178-venv/bin/python}
node_bin=${ORGWORKS_NODE_BIN:-$HOME/test3-tools/node-v22.16.0-linux-x64/bin/node}
playwright=${ORGWORKS_PLAYWRIGHT:-$HOME/SignatureGate/e2e/node_modules/playwright}
if ! systemctl --user is-active --quiet "$org_unit"; then
    systemd-run --user --unit "$org_unit" --collect --property=WorkingDirectory="$root" \
        --property=KillMode=mixed --property=RuntimeMaxSec=15400 \
        --setenv=ORGWORKS_EVALUATION_SECONDS=14820 --setenv=ORGWORKS_PYTHON="$python_bin" \
        --setenv=ORGWORKS_NODE_BIN="$node_bin" --setenv=ORGWORKS_PLAYWRIGHT="$playwright" \
        "$root/tests/orgworks/native-browser-worker.sh"
fi
ready_line() {
    local unit=$1 line started
    started=$(systemctl --user show "$unit" -p ActiveEnterTimestamp --value)
    for ((i=0;i<300;i++)); do
        systemctl --user is-active --quiet "$unit" || return 1
        line=$(journalctl --user -u "$unit" --since "$started" -o short-iso --no-pager -g 'evaluation ready' | tail -1 || true)
        if [[ "$line" == *'Private access directory /tmp/'* ]]; then
            printf '%s\n' "$line"
            return
        fi
        sleep 2
    done
    return 1
}
org_line=$(ready_line "$org_unit")
org=${org_line##* }
org_started=$(date -d "${org_line%% *}" +%s)
if ! systemctl --user is-active --quiet "$mail_unit"; then
    remaining=$((org_started + 14820 - $(date +%s) - 120))
    ((remaining > 0)) || { echo 'Stop the near-expiry evaluation and start again.' >&2; exit 1; }
    ((remaining > 14400)) && remaining=14400
    "$root/tests/orgworks/prepare_mailflow_broker.sh" "$org"
    systemd-run --user --unit "$mail_unit" --collect --property=WorkingDirectory="$infra" \
        --property=KillMode=mixed --property=RuntimeMaxSec="$((remaining+240))" \
        --setenv=MAILFLOW_EVAL_DIR="$org" --setenv=MAILFLOW_EVAL_SECONDS="$remaining" \
        --setenv=MAILFLOW_SOURCE_SHA="$revision" --setenv=MAILFLOW_NODE="$node_bin" \
        --setenv=MAILFLOW_PLAYWRIGHT="$playwright" --setenv=ORGWORKS_BROKER_PYTHON="$python_bin" \
        --setenv=ORGWORKS_MACHINE_RUNNER="$root/tests/orgworks/native_mailflow_broker.py" \
        --setenv=ORGWORKS_PROBE="$root/integrations/orgworks/providers/mailflow_capabilities.py" "$infra/tests/mailflow/native-oidc.sh"
fi
mail_line=$(ready_line "$mail_unit")
mail=${mail_line##* }
org_end=$(date -u -d "@$((org_started+14820))" -Iseconds)
mail_started=$(date -d "${mail_line%% *}" +%s)
duration=$(systemctl --user show "$mail_unit" -p Environment --value | sed -nE 's/.*MAILFLOW_EVAL_SECONDS=([0-9]+).*/\1/p')
mail_end=$(date -u -d "@$((mail_started+duration))" -Iseconds)
python3 tests/orgworks/operator_access.py "$org" "$mail" "$org_end" "$mail_end"
