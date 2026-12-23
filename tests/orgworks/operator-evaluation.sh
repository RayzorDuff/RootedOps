#!/usr/bin/env bash
# Bounded single-owner Test3 evaluation of the reviewed candidate images.
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
revision=5556e8246899263cec5be0e02c79a97ec7fbe701
org_unit=orgworks-final-evaluation
mail_unit=mailflow-final-evaluation
native=0
if [[ ${1:-} == native ]]; then
    shift
    native=1
    org_unit=orgworks-native-evaluation
    mail_unit=mailflow-native-evaluation
fi
operation=${1:-status}
case "$operation" in
    status|stop|start|access|launcher) ;;
    *) echo 'Use start, status, access, launcher or stop.' >&2; exit 2 ;;
esac

command_label="tests/orgworks/operator-evaluation.sh"
if [[ $native -eq 1 ]]; then
    command_label="$command_label native"
fi

unit_prop() {
    systemctl --user show "$1" -p "$2" --value 2>/dev/null || true
}

unit_ready_line() {
    local unit=$1 invocation
    invocation=$(unit_prop "$unit" InvocationID)
    [[ "$invocation" =~ ^[a-f0-9]{32}$ ]] || return 1
    journalctl --user -u "$unit" -o short-iso --no-pager -g 'evaluation ready' \
        "_SYSTEMD_INVOCATION_ID=$invocation" 2>/dev/null | tail -1 || true
}

unit_last_milestone() {
    local unit=$1 invocation
    invocation=$(unit_prop "$unit" InvocationID)
    [[ "$invocation" =~ ^[a-f0-9]{32}$ ]] || return 0
    journalctl --user -u "$unit" -o cat --no-pager "_SYSTEMD_INVOCATION_ID=$invocation" 2>/dev/null \
        | grep -Ev 'password|secret|token|\{|\}|pam_unix\(sudo:session\)' | grep -E '\S' | tail -1 || true
}

unit_diagnostics() {
    local unit=$1 invocation active sub result status_code
    active=$(unit_prop "$unit" ActiveState)
    sub=$(unit_prop "$unit" SubState)
    result=$(unit_prop "$unit" Result)
    status_code=$(unit_prop "$unit" ExecMainStatus)
    printf '  %s: ActiveState=%s SubState=%s Result=%s ExecMainStatus=%s\n' \
        "$unit" "${active:-unknown}" "${sub:-unknown}" "${result:-unknown}" "${status_code:-unknown}" >&2
    invocation=$(unit_prop "$unit" InvocationID)
    if [[ "$invocation" =~ ^[a-f0-9]{32}$ ]]; then
        printf '  Recent sanitized log lines for %s:\n' "$unit" >&2
        journalctl --user -u "$unit" -o cat --no-pager "_SYSTEMD_INVOCATION_ID=$invocation" 2>/dev/null \
            | grep -Ev 'password|secret|token|cookie|session_key' | tail -12 \
            | sed 's/^/    /' >&2 || true
    fi
}

sockets_ok() {
    local org=$1 mf=$2 sock
    local required=("$org/appsmith.sock" "$org/panel.sock" "$org/authentik.sock" "$mf/mailflow.sock" "$mf/identity.sock")
    if [[ $native -eq 1 ]]; then
        required+=("$org/viewer.sock")
    fi
    for sock in "${required[@]}"; do
        [[ -S "$sock" ]] || return 1
    done
    return 0
}

inspect_state() {
    local org_active mail_active org_result mail_result
    org_active=$(unit_prop "$org_unit" ActiveState)
    mail_active=$(unit_prop "$mail_unit" ActiveState)
    org_result=$(unit_prop "$org_unit" Result)
    mail_result=$(unit_prop "$mail_unit" Result)

    if [[ "$org_active" == failed || "$mail_active" == failed ]]; then
        EVAL_STATE=failed
        return 0
    fi
    if [[ ( "$org_active" == inactive || -z "$org_active" ) && ( "$mail_active" == inactive || -z "$mail_active" ) ]]; then
        if [[ "$org_result" == timeout || "$mail_result" == timeout ]]; then
            EVAL_STATE=expired
        elif [[ -n "$org_result" && "$org_result" != success ]] || [[ -n "$mail_result" && "$mail_result" != success ]]; then
            EVAL_STATE=failed
        else
            EVAL_STATE=inactive
        fi
        return 0
    fi

    if [[ "$org_active" == activating || "$mail_active" == activating ]]; then
        EVAL_STATE=starting
        return 0
    fi
    if [[ "$org_active" != active || "$mail_active" != active ]]; then
        EVAL_STATE=starting
        return 0
    fi

    ORG_READY_LINE=$(unit_ready_line "$org_unit" || true)
    MAIL_READY_LINE=$(unit_ready_line "$mail_unit" || true)
    if [[ "$ORG_READY_LINE" != *'Private access directory /tmp/'* || "$MAIL_READY_LINE" != *'Private access directory /tmp/'* ]]; then
        EVAL_STATE=starting
        return 0
    fi

    ORG_DIR=${ORG_READY_LINE##* }
    MAIL_DIR=${MAIL_READY_LINE##* }
    local org_started mail_started duration now
    org_started=$(date -d "${ORG_READY_LINE%% *}" +%s)
    mail_started=$(date -d "${MAIL_READY_LINE%% *}" +%s)
    duration=$(unit_prop "$mail_unit" Environment | sed -nE 's/.*MAILFLOW_EVAL_SECONDS=([0-9]+).*/\1/p')
    duration=${duration:-14400}
    ORG_END_EPOCH=$((org_started + 14820))
    MAIL_END_EPOCH=$((mail_started + duration))
    EXPIRY_EPOCH=$ORG_END_EPOCH
    ((MAIL_END_EPOCH < EXPIRY_EPOCH)) && EXPIRY_EPOCH=$MAIL_END_EPOCH
    now=$(date +%s)

    if ((now >= EXPIRY_EPOCH)) || ! sockets_ok "$ORG_DIR" "$MAIL_DIR"; then
        EVAL_STATE=expired
        return 0
    fi

    EVAL_STATE=ready
}

print_status() {
    EVAL_STATE=inactive
    ORG_READY_LINE=
    MAIL_READY_LINE=
    ORG_DIR=
    MAIL_DIR=
    ORG_END_EPOCH=0
    MAIL_END_EPOCH=0
    EXPIRY_EPOCH=0
    inspect_state

    printf 'Evaluation state: %s\n' "$EVAL_STATE"
    printf 'Checkout: %s\n' "$root"
    printf 'OrgWorks unit (%s): ActiveState=%s SubState=%s Result=%s\n' \
        "$org_unit" "$(unit_prop "$org_unit" ActiveState)" "$(unit_prop "$org_unit" SubState)" "$(unit_prop "$org_unit" Result)"
    printf 'MailFlow unit (%s): ActiveState=%s SubState=%s Result=%s\n' \
        "$mail_unit" "$(unit_prop "$mail_unit" ActiveState)" "$(unit_prop "$mail_unit" SubState)" "$(unit_prop "$mail_unit" Result)"

    case "$EVAL_STATE" in
        ready)
            local now remaining_min
            now=$(date +%s)
            remaining_min=$(( (EXPIRY_EPOCH - now) / 60 ))
            printf 'Remaining window: ~%d minutes\n' "$remaining_min"
            printf 'Access guide: cd %q && %s access\n' "$root" "$command_label"
            printf 'Mac launcher: cd %q && %s launcher\n' "$root" "$command_label"
            ;;
        starting)
            local org_note mail_note
            org_note=$(unit_last_milestone "$org_unit")
            mail_note=$(unit_last_milestone "$mail_unit")
            [[ -n "$org_note" ]] && printf 'OrgWorks latest progress: %s\n' "$org_note"
            [[ -n "$mail_note" ]] && printf 'MailFlow latest progress: %s\n' "$mail_note"
            printf 'Wait for startup to complete or re-run: cd %q && %s status\n' "$root" "$command_label"
            ;;
        failed)
            printf 'Failure diagnostics:\n' >&2
            unit_diagnostics "$org_unit"
            unit_diagnostics "$mail_unit"
            printf 'Clean up and retry: cd %q && %s stop && %s start\n' "$root" "$command_label" "$command_label" >&2
            ;;
        expired)
            printf 'Evaluation window expired or sockets are no longer available.\n'
            printf 'Start a fresh evaluation: cd %q && %s stop && %s start\n' "$root" "$command_label" "$command_label"
            ;;
        inactive)
            printf 'Start an evaluation: cd %q && %s start\n' "$root" "$command_label"
            ;;
    esac
}

validate_prerequisites() {
    local missing=0 cmd image expected item actual
    printf '[1/5] Validating evaluation prerequisites...\n' >&2
    for cmd in flock systemctl journalctl sudo docker openssl nsenter nginx python3 realpath; do
        if ! command -v "$cmd" >/dev/null 2>&1; then
            printf 'Prerequisite missing: required command %s not found in PATH\n' "$cmd" >&2
            missing=1
        fi
    done
    if ! systemctl --user show-environment >/dev/null 2>&1; then
        printf 'Prerequisite failed: systemd --user bus is unavailable for this account\n' >&2
        missing=1
    fi
    if ! sudo -n docker info >/dev/null 2>&1; then
        printf 'Prerequisite failed: passwordless sudo docker access is unavailable\n' >&2
        missing=1
    fi

    local dev_state=${ORGWORKS_DEV_STATE:-$HOME/.local/share/orgworks-mailflow-dev}
    infra_candidate=${ORGWORKS_MAILFLOW_INFRA:-$root}
    if [[ ! -d "$infra_candidate" || ! -x "$infra_candidate/tests/mailflow/native-oidc.sh" ]]; then
        printf 'Prerequisite missing: MailFlow evaluation repo/script not found at %s\n' "$infra_candidate" >&2
        missing=1
    else
        infra=$(realpath "$infra_candidate")
    fi

    python_bin=${ORGWORKS_PYTHON:-$dev_state/venv/bin/python}
    node_bin=${ORGWORKS_NODE_BIN:-$dev_state/node-v22.16.0-linux-x64/bin/node}
    playwright=${ORGWORKS_PLAYWRIGHT:-$dev_state/playwright/node_modules/playwright}

    if [[ ! -x "$python_bin" ]]; then
        printf 'Prerequisite missing: ORGWORKS_PYTHON not executable at %s\n' "$python_bin" >&2
        missing=1
    elif ! "$python_bin" -c 'import flask, jwt, psycopg' >/dev/null 2>&1; then
        printf 'Prerequisite failed: %s is missing required packages (flask, jwt, psycopg)\n' "$python_bin" >&2
        missing=1
    fi
    if [[ ! -x "$node_bin" ]]; then
        printf 'Prerequisite missing: ORGWORKS_NODE_BIN not executable at %s\n' "$node_bin" >&2
        missing=1
    fi
    if [[ ! -d "$playwright" ]]; then
        printf 'Prerequisite missing: ORGWORKS_PLAYWRIGHT directory not found at %s\n' "$playwright" >&2
        missing=1
    fi

    local auth_image n8n_image
    auth_image=${ORGWORKS_AUTHENTIK_IMAGE:-ghcr.io/goauthentik/server@sha256:1675a017c46ba7f4f15333aeafeeb64538c581673bcbcd36af872cdf7de4e7f7}
    n8n_image=${ORGWORKS_N8N_IMAGE:-n8nio/n8n@sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2}
    for image in postgres:16 appsmith/appsmith-ce:v2.4.2 "$auth_image" "$n8n_image"; do
        if ! sudo -n docker image inspect "$image" >/dev/null 2>&1; then
            printf 'Prerequisite missing: cached Docker image %s is not present locally\n' "$image" >&2
            missing=1
        fi
    done

    local backend_id= frontend_id= label
    for item in backend frontend; do
        read -r actual label < <(sudo -n docker inspect --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}' \
            "rootedops/mailflow-$item:dev-${revision:0:12}" 2>/dev/null || echo 'missing missing') || true
        if [[ "$label" != "$revision" ]]; then
            printf 'Prerequisite mismatch: rootedops/mailflow-%s:dev-%s is %s\n' "$item" "${revision:0:12}" "$actual" >&2
            missing=1
        fi
        case "$item" in
            backend) backend_id=$actual ;;
            frontend) frontend_id=$actual ;;
        esac
    done
    if ! python3 "$root/tests/orgworks/mailflow_qualification.py" check "$revision" "$backend_id" "$frontend_id" \
        "${ORGWORKS_MAILFLOW_RECEIPT:-$dev_state/mailflow-qualification.json}" >/dev/null; then
        printf 'Prerequisite mismatch: MailFlow pair %s %s is neither the accepted pair nor a qualified local build\n' \
            "$backend_id" "$frontend_id" >&2
        missing=1
    fi

    if [[ $missing -ne 0 ]]; then
        printf 'Prerequisite validation failed. Resolve the items above before starting.\n' >&2
        exit 1
    fi
}

if [[ "$operation" == status ]]; then
    print_status
    exit 0
fi

if [[ "$operation" == stop ]]; then
    for unit in "$mail_unit" "$org_unit"; do
        if systemctl --user is-active --quiet "$unit" || systemctl --user is-failed --quiet "$unit"; then
            systemctl --user stop "$unit" >/dev/null 2>&1 || true
            systemctl --user reset-failed "$unit" >/dev/null 2>&1 || true
        fi
    done
    printf 'Stopped evaluation units (%s, %s).\n' "$org_unit" "$mail_unit"
    exit 0
fi

umask 077

if [[ "$operation" == start ]]; then
    exec 9>"$HOME/.$org_unit.lock"
    flock -n 9 || { echo 'Another evaluation start is already in progress.' >&2; exit 1; }
    validate_prerequisites
    if ! systemctl --user is-active --quiet "$org_unit"; then
        systemctl --user reset-failed "$org_unit" >/dev/null 2>&1 || true
        printf '[2/5] Starting OrgWorks evaluation unit (%s)...\n' "$org_unit" >&2
        systemd-run --user --unit "$org_unit" --collect --property=WorkingDirectory="$root" \
            --property=KillMode=mixed --property=RuntimeMaxSec=15400 \
            --setenv=ORGWORKS_EVALUATION_SECONDS=14820 --setenv=ORGWORKS_PYTHON="$python_bin" \
            --setenv=ORGWORKS_NATIVE_PUBLISHED="$native" \
            --setenv=ORGWORKS_NODE_BIN="$node_bin" --setenv=ORGWORKS_PLAYWRIGHT="$playwright" \
            "$root/tests/orgworks/native-browser-worker.sh" >/dev/null
    else
        printf '[2/5] Reusing active OrgWorks evaluation unit (%s).\n' "$org_unit" >&2
    fi
else
    inspect_state
    case "$EVAL_STATE" in
        ready) ;;
        starting)
            printf 'Evaluation is still starting. Re-run status or wait for startup to finish.\n' >&2
            print_status >&2
            exit 1
            ;;
        failed)
            printf 'Evaluation failed. Review diagnostics below, stop, and start again.\n' >&2
            print_status >&2
            exit 1
            ;;
        expired)
            printf 'Evaluation expired. Stop remaining units and start a fresh evaluation.\n' >&2
            exit 1
            ;;
        *)
            printf 'Evaluation inactive. Start it with: cd %q && %s start\n' "$root" "$command_label" >&2
            exit 1
            ;;
    esac
fi

ready_line() {
    local unit=$1 label=$2 line invocation attempts=1 i last_note="" note elapsed
    invocation=$(unit_prop "$unit" InvocationID)
    [[ "$invocation" =~ ^[a-f0-9]{32}$ ]] || {
        printf 'Unit %s has no active invocation.\n' "$unit" >&2
        unit_diagnostics "$unit"
        return 1
    }
    [[ "$operation" != start ]] || attempts=300
    for ((i=0;i<attempts;i++)); do
        if ! systemctl --user is-active --quiet "$unit"; then
            printf 'Evaluation service %s stopped before becoming ready.\n' "$unit" >&2
            unit_diagnostics "$unit"
            return 1
        fi
        line=$(journalctl --user -u "$unit" -o short-iso --no-pager -g 'evaluation ready' "_SYSTEMD_INVOCATION_ID=$invocation" 2>/dev/null | tail -1 || true)
        if [[ "$line" == *'Private access directory /tmp/'* ]]; then
            printf '%s\n' "$line"
            return 0
        fi
        if [[ "$operation" == start ]]; then
            note=$(unit_last_milestone "$unit")
            if [[ -n "$note" && "$note" != "$last_note" ]]; then
                printf '  [%s] %s\n' "$label" "$note" >&2
                last_note=$note
            elif ((i > 0 && i % 10 == 0)); then
                elapsed=$((i * 2))
                printf '  [%s] still starting... (%ds elapsed)\n' "$label" "$elapsed" >&2
            fi
        fi
        ((i + 1 >= attempts)) || sleep 2
    done
    printf 'Timed out waiting for evaluation service %s to become ready.\n' "$unit" >&2
    unit_diagnostics "$unit"
    return 1
}

org_line=$(ready_line "$org_unit" "OrgWorks")
org=${org_line##* }
org_started=$(date -d "${org_line%% *}" +%s)

if [[ "$operation" == start ]] && ! systemctl --user is-active --quiet "$mail_unit"; then
    remaining=$((org_started + 14820 - $(date +%s) - 120))
    ((remaining > 0)) || { echo 'Stop the near-expiry evaluation and start again.' >&2; exit 1; }
    ((remaining > 14400)) && remaining=14400
    printf '[3/5] Preparing MailFlow machine broker binding...\n' >&2
    "$root/tests/orgworks/prepare_mailflow_broker.sh" "$org"
    systemctl --user reset-failed "$mail_unit" >/dev/null 2>&1 || true
    printf '[4/5] Starting MailFlow evaluation unit (%s)...\n' "$mail_unit" >&2
    systemd-run --user --unit "$mail_unit" --collect --property=WorkingDirectory="$infra" \
        --property=KillMode=mixed --property=RuntimeMaxSec="$((remaining+240))" \
        --setenv=MAILFLOW_EVAL_DIR="$org" --setenv=MAILFLOW_EVAL_SECONDS="$remaining" \
        --setenv=MAILFLOW_SOURCE_SHA="$revision" --setenv=MAILFLOW_NODE="$node_bin" \
        --setenv=MAILFLOW_PLAYWRIGHT="$playwright" --setenv=ORGWORKS_BROKER_PYTHON="$python_bin" \
        --setenv=ORGWORKS_MACHINE_RUNNER="$root/tests/orgworks/native_mailflow_broker.py" \
        --setenv=ORGWORKS_PROBE="$root/integrations/orgworks/providers/mailflow_capabilities.py" \
        "$infra/tests/mailflow/native-oidc.sh" >/dev/null
elif [[ "$operation" == start ]]; then
    printf '[3/5] Reusing active MailFlow evaluation unit (%s).\n' "$mail_unit" >&2
fi

mail_line=$(ready_line "$mail_unit" "MailFlow")
mail=${mail_line##* }
org_end=$(date -u -d "@$((org_started+14820))" -Iseconds)
mail_started=$(date -d "${mail_line%% *}" +%s)
duration=$(unit_prop "$mail_unit" Environment | sed -nE 's/.*MAILFLOW_EVAL_SECONDS=([0-9]+).*/\1/p')
duration=${duration:-14400}
mail_end=$(date -u -d "@$((mail_started+duration))" -Iseconds)
if [[ "$operation" == start ]]; then
    printf '[5/5] Evaluation ready. Generating operator access guide...\n' >&2
fi
python3 tests/orgworks/operator_access.py "$org" "$mail" "$org_end" "$mail_end" "$operation" "$root"
