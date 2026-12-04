# RootedOps Operator Tools Installation Guide

Native macOS CLI tools for local OpenCode inference without relying on ChatGPT credits.

---

## Overview

This guide covers installation and verification of the `RootedOps` native macOS operator tooling suite, which provides:

- **Interactive prompt generation** with session logging
- **Environment validation** (Git, Ollama, models)
- **Local inference** at 16K+ context windows using Qwen models
- **Non-destructive installation** (no system modifications required)

---

## Prerequisites

### Required Software

| Component | Version | Notes |
|-----------|---------|-------|
| macOS | 12.0+ | Ventura or later recommended |
| OpenCode CLI | Latest | Install from https://opencode.roots.net |
| Ollama | Latest | Running at `http://127.0.0.1:11434/v1` |
| Git | Any | Required for repository access |
| curl | System | Part of macOS base system |
| Python 3 | 3.8+ | For validation tests (optional) |

### Install Ollama (if not installed)

```bash
# macOS native installation
curl -fsSL https://ollama.com/install.sh | sh

# Verify and pull the Qwen model
ollama serve
ollama pull qwen3.5-opencode:16k
ollama list  # Confirm availability
```

---

## Installation Steps

### Step 1: Clone or Access the Repository

If you don't already have this repository:

```bash
git clone https://github.com/user/RootedOps.git
cd RootedOps
```

Alternatively, access scripts directly from any Git repository that uses OpenCode tooling.

### Step 2: Add Scripts to PATH

Choose one installation method:

#### Option A: Homebrew-style (Recommended)

```bash
mkdir -p ~/.local/bin

# Copy scripts with correct names
cp RootedOps/scripts/ollama_handoff.sh ~/.local/bin/ollama-handoff
cp RootedOps/scripts/rootedops_doctor.sh ~/.local/bin/rootedops-doctor

# Make executable
chmod +x ~/.local/bin/*.sh
```

#### Option B: Use from Repository Directly

Add the scripts directory to your PATH or run via source location:

```bash
export ROOTEDOPS="$HOME/GitHub/RootedOps"
export PATH="$ROOTEDOPS/scripts:$PATH"
```

### Step 3: Verify Installation

```bash
# Check all dependencies and models
rootedops-doctor

# Expected output patterns:
# [OK] Git binary found...
# [WARN] OpenCode CLI not found at /Users/.../bin/opencode (optional)
# [OK] Ollama endpoint responding at http://127.0.0.1:11434/v1
# [OK] Model qwen3.5-opencode:16k available

# View recent sessions
cat ~/Library/Logs/rootedops/*.json 2>/dev/null | head -50
```

### Step 4: Load Shell Helpers (Optional)

Add to `~/.zshrc` or `~/.bash_profile`:

```bash
# Add to PATH
export PATH="$HOME/.local/bin:$PATH"

# Optional: enable auto-completion
source /Users/raymonddanks/GitHub/RootedOps/scripts/completion.zsh 2>/dev/null || echo "Completion script not found or optional"
```

---

## Usage Examples

### Basic Interactive Prompt

```bash
ollama-handoff my-project
# Follow prompts, wait for input, view response
```

Expected interaction:
```
[RootedOps] Session started at 2026-12-04T12:34:56Z
[RootedOps] Model: qwen3.5-opencode:16k (context: 16384)
Enter your analysis prompt: <user_input>
Response from model: ...
Session ID: ses_4a7f9d2...
Logs: ~/Library/Logs/rootedops/ses_4a7f9d2-*.json
```

### Send Custom Prompt (Non-Interactive)

```bash
ollama-handoff my-project --prompt "Summarize the codebase"
ollama-handoff repo-root --prompt "List all integration points"
```

### Use Stdin Input

```bash
# From a file
cat requirements.txt | ollama-handoff -

# With explicit prompt
echo "Dependencies:" | ollama-handoff dep-analysis
```

### Override Model and Context Window

```bash
# Use stronger model with larger context
ollama-handoff repo-root --model qwen/qwen3.5-72b --context 32768

# Use a custom Qwen variant
ollama-handoff review --model qwen/llama3-qwen:4096
```

### Batch Processing Multiple Projects

```bash
#!/bin/bash
for project in src1 src2; do
    echo "=== $project ===" 
    ollama-handoff $project --prompt "Document key functions" 2>&1 | tail -10
done
```

---

## Doctor Command Reference

```bash
# Check all dependencies (default)
rootedops-doctor

# Validate models specifically
rootedops-doctor --check-models

# Dry-run configuration fixes
rootedops-doctor --fix-config

# Silent output for automation
rootedops-doctor --quiet

# Verbose diagnostics
rootedops-doctor --verbose
```

Output examples:

```text
$ rootedops-doctor
[OK] Git: version 3.4.1 (git --version)
[WARN] OpenCode CLI not found at /Users/user/bin/opencode (install from roots.net)
[OK] Ollama endpoint: http://127.0.0.1:11434/v1 responsive
[OK] Model qwen3.5-opencode:16k listed in tags API
[OK] Logs dir: ~/Library/Logs/rootedops (exists, writable)

Summary: 5/5 checks passed (1 warning, no errors)
```

---

## Output and Logging

### Session Log Format

Each session creates a JSON log file at `~/Library/Logs/rootedops/<session>.json`:

```json
{
  "timestamp": "2026-12-04T12:34:56.789Z",
  "session_id": "ses_4a7f9d2e3c1b",
  "model": "qwen3.5-opencode:16k",
  "context_window": 16384,
  "status": "completed",
  "tool": "ollama_handoff",
  "duration_ms": 42000,
  "output": "Response text here...",
  "error": null
}
```

### Review Recent Sessions

```bash
# All sessions (reverse chronological)
ls -t ~/Library/Logs/rootedops/*.json | tail -10

# JSON formatted view
find ~/Library/Logs/rootedops -name "*.json" -exec sh -c 'cat "$1"' _ {} \; \
  | python3 -m json.tool | grep -E '"session_id"|"timestamp"|"status"'

# Count by status
jq -r '.status' ~/Library/Logs/rootedops/*.json 2>/dev/null | sort | uniq -c

# Human-readable summary
python3 << 'EOF'
import json, glob, datetime
logs = glob.glob(f"~/Library/Logs/rootedops/*.json")
for f in logs[-5:]:
    with open(f) as file:
        for line in file:
            if line.strip():
                d = json.loads(line)
                print(f"[{d.get('session_id')}] {d.get('status')} - {d.get('model', '?')}")
EOF
```

### Log Rotation and Cleanup

Logs are ephemeral but can be managed:

```bash
# Keep last 30 days of logs
find ~/Library/Logs/rootedops/*.json -mtime +30 -delete
```

---

## Uninstallation

To remove the tools cleanly:

### Remove Binaries

```bash
# Clean up from PATH
rm ~/.local/bin/ollama-handoff ~/.local/bin/rootedops-doctor 2>/dev/null || true

# System-wide (if installed there) - requires sudo
sudo rm /usr/local/bin/ollama-handoff /usr/local/bin/rootedops-doctor 2>/dev/null || true
```

### Remove Logs (Optional)

```bash
rm ~/Library/Logs/rootedops/*.json    # All historical logs
mkdir ~/Library/Logs/rootedops        # Or just clear and keep structure
```

---

## Troubleshooting

### Cannot Connect to Ollama Service

**Symptom:** `curl` or requests to `http://127.0.0.1:11434/v1` fail with "Connection refused"

**Solutions:**

```bash
# Ensure Ollama is running
ollama serve  # In a separate terminal

# Or on M-series Macs with custom config
ollama serve --config /path/to/config.json

# Check endpoint
nc -zv localhost 11434   # or: curl http://127.0.0.1:11434/v1
```

### Model Not Available

**Symptom:** "Model qwen3.5-opencode:16k not found"

**Fix:**

```bash
ollama pull qwen3.5-opencode:16k
ollama list  # Verify it's now available
rootedops-doctor --check-models
```

### Logs Directory Permissions Fail

**Symptom:** `Permission denied` when creating session logs

**Fix:**

```bash
# Check current permissions
ls -la ~/Library/Logs/rootedops 2>/dev/null || echo "Directory doesn't exist"

# Create with correct ownership (user only)
mkdir -p ~/Library/Logs/rootedops
chmod 700 ~/Library/Logs/rootedops  # rwx for owner only
chown ${USER:-$(whoami)}:~~ ~/.local/bin/../logs/rootedops 2>/dev/null || chown $USER:staff ~/.local/bin/../logs/rootedops 2>/dev/null || true

# Verify permissions
ls -ld ~/Library/Logs/rootedops
```

### OpenCode CLI Not Found (Optional Dependency)

**Symptom:** Doctor warns about missing OpenCode binary

**Note:** This is optional; the tool works without it for basic inference.

To install:

```bash
curl -fsSL https://opencode.roots.net/install.sh | sh
rootedops-doctor  # Should now show [OK]
```

### Debug Mode

Enable verbose logging during troubleshooting:

```bash
ollama-handoff repo-root --debug       # Verbose output
ollama-handoff -h                      # Show all options, including debug flags
```

---

## Security Notes

### No Production Endpoints

- Always uses `http://127.0.0.1:11434/v1`
- No silent fallback to cloud APIs
- All inference happens on your Mac only

### Credential Protection

- Session logs are stored read-only (700 permissions)
- Never include credentials or secrets in prompts or model output
- Logs never uploaded automatically

### Safe Development Workflow

- Does not modify SSH keys or GitHub auth tokens
- No privilege escalation required
- Read-only system configuration for tools
- Uses standard macOS utilities without `sudo` (where possible)

---

## Performance Tips

### Context Window Optimization

For smaller documents, use lower context to reduce latency:

```bash
# 4K context for quick queries
ollama-handoff notes --model qwen/qwen3.5:4096 --context 4096

# Custom model size if you have multiple versions
ollama-handoff src code-review --model qwen/codegemma-qwen:16k
```

### Batch Processing

Process multiple files/inputs efficiently:

```bash
#!/bin/bash
for f in *.py; do
    echo "Processing $f:" >> batch_output.md
    { ollama-handoff - < "$f" --prompt "Brief summary"; } | tee -a batch_output.md
done
```

---

## Related Documentation

- [ARCHITECTURE.md](./ARCHITECTURE.md) - Service topology and configuration details
- [DEVELOPMENT.md](./DEVELOPMENT.md) - Branch policy, testing guidelines, release rules
- [AGENTS.md](../AGENTS.md) - Operator tooling scope and policies
- CHANGELOG.md - Authoritative version history

---

## Contributing

See [CONTRIBUTING.md](../CONTRIBUTING.md) for guidelines. For issues, open a GitHub issue in the repository.

**Need help?** Check the test file `tests/ollama_tooling_test.py` to see expected behaviors and validate your setup programmatically.

---

## Version

Part of the RootedOps project. See relevant repository licenses for each component.

Last updated: 4 December 2026
