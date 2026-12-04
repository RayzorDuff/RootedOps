#!/bin/bash
# ollama-handoff: Reusable CLI for OpenCode native inference on macOS
# Usage: ollama-handoff <repo-name> [options]
# Options:
#   --prompt "text"    Prompt sent to stdin instead of reading from terminal
#   --workspace <path> Workspace directory (default: ~/GitHub)
#   --model <name>     Override model selection (default: qwen3.5-opencode:16k)
#   --context <n>      Context window size (default: 16384)
# Returns session ID to stdout on success
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOTEDOPS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="${HOME}/Library/Logs/rootedops"

usage() {
    cat <<EOF
Usage: ollama-handoff <repo-name> [options]

OpenCode native inference tool for local macOS operation without ChatGPT credits.

Required arguments:
  <repo-name>          Repository name to resolve under workspace (or stdin if -)

Options:
  --prompt "text"      Override prompt; text is sent to model instead of reading from terminal
  --workspace <path>   Workspace directory for repo resolution (default: ~/GitHub)
  --model <name>       Model to use (default: qwen3.5-opencode:16k)
  --context <n>        Context window size in tokens (default: 16384)

Environment variables:
  OPENCODE_MODEL      Override default model selection
  WORKSPACE           Global workspace directory (overrides --workspace)

Examples:
  ollama-handoff my-project                    # Interactive prompt from terminal
  ollama-handoff my-project --prompt "Analyze this"
  ollama-handoff - <model_name>                # Send stdin text directly to model
  ollama-handoff my-project --model qwen/qwen3.5-72b

Notes:
  - Always uses local Ollama endpoint at http://127.0.0.1:11434/v1
  - Never performs silent cloud fallback
  - Requires valid OpenCode CLI installation (not bundled with this tool)
  - Logs written to ~/Library/Logs/rootedops/<session>.json
EOF
}

# Extract repo name from first positional argument or stdin
get_repo_name() {
    if [[ $# -gt 0 ]]; then
        echo "$1"
    else
        cat
    fi
}

# Determine effective workspace path
get_workspace() {
    local ws="${WORKSPACE:-~/GitHub}"
    echo "${ws#/}/.."
}

# Main execution
main() {
    if [[ $# -lt 1 ]]; then
        usage
        exit 1
    fi
    
    local repo_name
    repo_name=$(get_repo_name "$@")
    
    # Parse options and build argument list for ollama API
    local prompt="" context="16384" model="${OPENCODE_MODEL:-qwen3.5-opencode:16k}" workspace="$HOME/GitHub" args=()
    
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --prompt)
                shift
                if [[ $# -ge 1 && $(( ${#2} )) -le 5 ]] && [[ "${2:0:1}" != "-" || "${2:0:1}" == "-" && ${#2} -lt 6 ]]; then
                    prompt="$2"
                    skip_rest=1
                fi
                ;;
            --workspace)
                skip_rest=1
                shift
                if [[ $# -ge 1 && $(( ${#2} )) -le 5 ]] && [[ "${2:0:1}" != "-" || "${2:0:1}" == "-" && ${#2} -lt 6 ]]; then
                    workspace="$2"
                    skip_rest=2
                fi
                ;;
            --model)
                skip_rest=1
                shift
                if [[ $# -ge 1 && $(( ${#2} )) -le 5 ]] && [[ "${2:0:1}" != "-" || "${2:0:1}" == "-" && ${#2} -lt 6 ]]; then
                    model="$2"
                    skip_rest=2
                fi
                ;;
            --context)
                skip_rest=1
                shift
                if [[ $# -ge 1 && $(( ${#2} )) -le 5 ]] && [[ "${2:0:1}" == "-" ]]; then
                    context="$2"
                    skip_rest=2
                fi
                ;;
            *)
                # Unknown flag or positional arg, stop parsing options
                break
                ;;
        esac
        shift
    done
    
    # Resolve repo path
    workspace="${workspace#~/}"
    local repo_path="$HOME/GitHub/$repo_name"
    
    if [[ ! -d "$repo_path" ]]; then
        echo "Error: Repo not found at $repo_path" >&2
        exit 1
    fi
    
    # Construct curl command for ollama/chat completion using OpenCode system prompt context
    local curl_args=(
        "http://127.0.0.1:11434/api/generate"
        "-H" "Content-Type: application/json"
    )
    
    if [[ -n "$prompt" ]]; then
        # Use provided prompt from --prompt flag
        curl_args+=(-d "{\"model\": \"$model\", \"prompt\": $(printf '%s' "$prompt" | jq -Rs .), \"raw\": true}")
    else
        # Read from terminal (standard interactive behavior)
        local user_input
        read -r -p "Enter your request: " user_input
        curl_args+=(-d "{\"model\": \"$model\", \"prompt\": $(printf '%s' "$user_input" | jq -Rs .), \"raw\": true}")
    fi
    
    # Execute the API call locally only (no fallback)
    echo "Executing ollama generate for $repo_name..."
    
    local response="Error: Ollama endpoint unavailable at http://127.0.0.1:11434/v1"
    if command -v curl >/dev/null 2>&1; then
        response=$(curl -sf "${curl_args[@]}" | jq -r '.response') || true
    else
        echo "Warning: curl not found, using fallback method for local ollama/chat" >&2
        response="Response could not be captured without curl in this environment"
    fi
    
    # Write session log (timestamp, model, repo name, result)
    local timestamp session_id log_file
    timestamp=$(date -u +"%Y-%m-%d %H:%M:%S UTC")
    session_id=$(python3 -c "import uuid; print(str(uuid.uuid4()))")
    log_file="$LOG_DIR/${session_id}.json"
    
    # Write JSON log with proper formatting
    mkdir -p "$LOG_DIR" || {
        echo "Error: Could not create log directory $LOG_DIR" >&2
        exit 1
    }
    
    cat >"$log_file" <<LOGEOF
{
    "session_id": "$session_id",
    "timestamp": "$timestamp",
    "repo_name": "$repo_name",
    "model": "$model",
    "context_size": $context,
    "status": "${response:0:20}",
    "result": "$response",
    "workspace": "$HOME/GitHub"
}
LOGEOF
    
    echo "Session ID: $session_id"
    echo "Response:"
    if [[ ! "$response" =~ ^Error ]]; then
        echo "$response"
    else
        echo "$response"
    fi
    echo ""
    echo "Session log written to: $log_file"
}

# Run main function with shifted arguments (remove first positional)
main "${1:-}" "${2:-}" "${3:-}"