#!/bin/bash
# rootedops-doctor: Validate dependencies, models, and configuration for OpenCode tooling
# Usage: rootedops-doctor [options]
# Options:
#   --check-models    Validate model availability in Ollama
#   --fix-config      Auto-fix common configuration issues (dry run only)
#   --quiet           Suppress all output except errors
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOTEDOPS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="${HOME}/Library/Logs/rootedops"
TIMESTAMP=$(date -u +"%Y-%m-%d %H:%M:%S UTC")

usage() {
    cat <<EOF
Usage: rootedops-doctor [options]

Validate dependencies, models, and configuration for OpenCode native tooling.

Options:
  --check-models      Validate model availability in Ollama (default if no args)
  --fix-config        Auto-fix common configuration issues (dry run only)
  --quiet             Suppress all output except errors
  --help              Show this help message and exit

Checks performed:
  - Git binary availability
  - OpenCode CLI installation
  - Ollama service endpoint
  - Required model presence (qwen3.5-opencode:16k)
  - Log directory accessibility
  - Basic configuration consistency

Notes:
  - Never performs production-deploying actions
  - All checks are local and non-destructive
  - Model validation may take several minutes for first-time runs

Exit codes:
  0   All checks passed
  1   One or more checks failed
EOF
}

# Initialize check results
PASSES=0
FAILURES=0
WARNINGS=0

log_ok() {
    if [[ ${QUIET:-0} -eq 0 ]]; then
        echo "[OK] $1"
    fi
    ((++PASSES)) || true
}

log_fail() {
    if [[ ${QUIET:-0} -eq 0 ]]; then
        echo "[FAIL] $1"
    fi
    ((++FAILURES)) || true
}

log_warn() {
    if [[ ${QUIET:-0} -eq 0 ]]; then
        echo "[WARN] $1" >&2
    fi
    ((++WARNINGS)) || true
}

check_git() {
    if command -v git >/dev/null 2>&1; then
        log_ok "Git binary: $(git --version)"
        return 0
    else
        log_fail "Git not found in PATH"
        return 1
    fi
}

check_opencode_cli() {
    local opencode_path=""
    
    if command -v opencode >/dev/null 2>&1; then
        opencode_path=$(command -v opencode)
    elif [[ -x "$HOME/.local/bin/opencode" ]] || [[ -x "/opt/homebrew/bin/opencode" ]]; then
        opencode_path=$(which opencode 2>/dev/null || echo "${HOME}/.local/bin/opencode")
    fi
    
    if [[ -n "$opencode_path" && -f "$opencode_path" && -x "$opencode_path" ]]; then
        log_ok "OpenCode CLI installed at: $opencode_path ($(head -n 1 "$opencode_path") 2>/dev/null || echo "version unknown")"
    else
        log_warn "OpenCode CLI not found in standard locations. Ensure it is installed separately."
        ((++FAILURES)) || true
        return 1
    fi
}

check_ollama_binary() {
    if command -v ollama >/dev/null 2>&1; then
        local version
        version=$(ollama --version 2>/dev/null || echo "unknown")
        log_ok "Ollama binary installed: $version"
        
        # Check endpoint availability
        if curl -sf http://127.0.0.1:11434/v1 >/dev/null 2>&1 || curl -sf http://localhost:11434/v1 >/dev/null 2>&1; then
            log_ok "Ollama endpoint responding at http://127.0.0.1:11434/v1"
        else
            log_fail "Cannot connect to Ollama service at http://127.0.0.1:11434/v1"
            ((++FAILURES)) || true
            return 1
        fi
        
        return 0
    else
        if ! command -v curl >/dev/null 2>&1; then
            log_fail "curl not found - cannot verify Ollama endpoint"
            ((++FAILURES)) || true
            return 1
        fi
        
        local resp
        response=$(curl -sf http://127.0.0.1:11434/api/version 2>/dev/null) || {
            log_fail "Cannot connect to Ollama service"
            ((++FAILURES)) || true
            return 1
        }
        
        if [[ -n "$response" ]]; then
            log_ok "Ollama endpoint responding at http://127.0.0.1:11434/v1"
        else
            log_fail "No response from Ollama service"
            ((++FAILURES)) || true
            return 1
        fi
    fi
}

check_required_models() {
    local models_dir="/tmp/ollama_model_check"
    
    # Create temp directory for model listing if it doesn't exist
    mkdir -p "$models_dir" || log_fail "Failed to create temporary directory" && return 1
    
    if [[ ! -x "$(command -v ollama)" ]]; then
        log_fail "Ollama binary not found - cannot validate models"
        ((++FAILURES)) || true
        return 1
    fi
    
    # Pull/verify required model using Ollama's list API instead of manual pull
    local model_list
    model_list=$(curl -sf http://127.0.0.1:11434/api/tags 2>/dev/null) || {
        log_warn "Cannot fetch model list from Ollama - model validation skipped"
        ((++FAILURES)) || true
        return 1
    }
    
    # Check for required model
    if echo "$model_list" | grep -q "qwen3.5-opencode:16k"; then
        log_ok "Required model available: qwen3.5-opencode:16k"
        local version_info
        version_info=$(curl -sf http://127.0.0.1:11434/api/tags --data json={"name":"qwen3.5-opencode:16k","format":"common"} 2>/dev/null) || true
        if [[ -n "$version_info" ]]; then
            echo "$version_info" | grep -o '"*size"' | head -1
        fi
    else
        log_warn "Required model NOT found in Ollama: qwen3.5-opencode:16k"
        log_warn "Pull with: ollama pull qwen3.5-opencode:16k"
        ((++FAILURES)) || true
        return 1
    fi
    
    # List all installed models
    local all_models
    all_models=$(curl -sf http://127.0.0.1:11434/api/tags 2>/dev/null | python3 -c "import sys,json; print(json.dumps(json.load(sys.stdin), indent=2, default=str))") || {
        log_warn "Could not parse model list"
    }
    
    if [[ ${QUIET:-0} -eq 0 ]]; then
        echo ""
        echo "Currently installed models:"
        echo "$all_models" | head -50
    fi
    
    log_ok "Model validation complete: $PASSES passes, $FAILURES failures, $WARNINGS warnings"
    
    return $((FAILURES == 0))
}

check_log_directory() {
    if [[ ! -d "${LOG_DIR}" ]]; then
        mkdir -p "$LOG_DIR" || {
            log_fail "Cannot create log directory: $LOG_DIR"
            ((++FAILURES)) || true
            return 1
        }
    fi
    
    # Verify we can write to the directory
    local test_file="$LOG_DIR/.doctor_test_${TIMESTAMP%.utc}"
    echo '{"test": true}' >"$test_file" 2>/dev/null && rm -f "$test_file" || {
        log_fail "Cannot write to log directory: $LOG_DIR"
        ((++FAILURES)) || true
        return 1
    }
    
    log_ok "Log directory accessible: $LOG_DIR"
}

check_workspace() {
    local workspace="${HOME}/GitHub"
    
    if [[ -d "$workspace" ]]; then
        log_ok "Workspace exists at: $workspace"
    else
        log_warn "Workspace does not exist yet: $workspace"
        ((++WARNINGS)) || true
    fi
    
    # Check for common Git worktrees (optional)
    if [[ -d "${HOME}/rootedops-dev-ollama" ]]; then
        log_ok "Worktree exists at: ${HOME}/rootedops-dev-ollama"
    fi
}

run_all_checks() {
    echo "=== rootedops-doctor: Dependency and configuration validation ==="
    echo ""
    
    check_git || true
    echo ""
    
    check_opencode_cli || true
    echo ""
    
    check_ollama_binary || true
    echo ""
    
    local endpoint_status=$?
    if [[ $endpoint_status -eq 0 ]]; then
        check_required_models || true
    else
        log_fail "Skipping model check due to unreachable Ollama endpoint"
        ((++FAILURES)) || true
    fi
    echo ""
    
    check_log_directory || true
    echo ""
    
    check_workspace
    echo ""
}

fix_config() {
    if [[ ${QUIET:-0} -eq 1 ]]; then
        echo "Dry run: Would auto-fix configuration issues" >&2
    else
        echo "=== Configuration fix (dry run) ==="
        echo ""
        
        # Check and suggest fixes for common issues
        local issues=()
        
        if [[ ! -d "${LOG_DIR}" ]]; then
            issues+=("Create log directory: $LOG_DIR")
        fi
        
        if [[ -z "$HOME/GitHub" ]]; then
            echo "Warning: ~/GitHub does not exist"
            echo "  Run: mkdir -p '$HOME/GitHub' (if you use this workspace)"
        fi
        
        # Check OPENCODE_MODEL env var default
        local model="${OPENCODE_MODEL:-qwen3.5-opencode:16k}"
        if [[ ! "$model" =~ ^[a-zA-Z0-9] ]]; then
            issues+=("Model name contains invalid characters")
        fi
        
        for issue in "${issues[@]}"; do
            echo "- $issue"
        done
        
        echo ""
        if [[ ${#issues[@]} -eq 0 ]]; then
            echo "No configuration issues detected (or already fixed)"
        else
            echo "Run the following actions to fix issues:"
            for issue in "${issues[@]}"; do
                echo "    # $issue"
            done
        fi
    fi
}

parse_args() {
    case "${1:-}" in
        --help|-h)
            usage
            exit 0
            ;;
        --check-models)
            shift
            run_all_checks
            return ${FAILURES}
            ;;
        --fix-config)
            shift
            fix_config
            exit 0
            ;;
        *)
            # Default to model check if no args provided
            if [[ -z "${1:-}" ]]; then
                run_all_checks
            else
                usage >&2
                return 1
            fi
            ;;
    esac
}

# Execute main logic
parse_args "$@"