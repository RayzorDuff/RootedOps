# Antigravity ACP operations

The Google Antigravity provider defaults to ACP v1 over strict SSH stdio. The legacy print-mode adapter remains selectable with `--antigravity-transport print`.

ACP uses the authenticated Linux account's installed Antigravity session. The adapter verifies the exact requested model against the authenticated model catalog and ACP session configuration, records the available quota observation and token usage, and keeps the remote assignment workspace for explicit reconciliation. A successful ACP `initialize` or `session/new` is not a sandbox qualification.

## Supervised operation

Run a committed synthetic fixture in an isolated development checkout. Use the account/profile already assigned to the intended beneficiary and the exact model reported by the authenticated catalog:

```sh
scripts/mac_ai_handoff.sh run RootedOps \
  --provider google-antigravity \
  --auth-profile dank \
  --beneficiary rootedops-shared-dank \
  --model gemini-4-hydrogen-high \
  --authorization-mode read-only \
  --allow-tools \
  --approve-disclosure \
  --scope path/to/fixture.txt \
  --prompt 'Run exactly: wc -l path/to/fixture.txt. Report its output and exit code.' \
  --timeout 180
```

The client displays every ACP permission request with its tool identity and full request data. Type `yes` only for the exact operation you intend to allow once. The adapter selects the server's unique `allow_once` option; it never chooses a remembered or broad approval. In a noninteractive run it rejects tool requests. A denied, failed, empty or incomplete turn remains failed even if AGY exits zero.

## Qualification boundaries

The operator accepted one supervised `wc -l fixture.txt` operation and a separate permission cancellation probe on ai-dank. This qualifies the supervised ACP request/approval/result flow. It does not qualify filesystem containment, workspace-write isolation, unattended tools, or arbitrary validation commands. AGY's report that a command is unsandboxed remains a blocking signal for unattended writes. Do not turn on global trust or skip permissions.

The objective scheduler can assign Antigravity text-only work when the assignment's prompt contains all approved source context and the resource is qualified for that capability. It refuses Antigravity shell/edit assignments in its unattended iteration runner. Use the interactive `run` command for supervised operations; then independently inspect recovered files and evidence before integration.

For interrupted sessions, do not trust a mutable PID file. The parent owns the local SSH process handle, sends ACP cancellation when supported, bounds the local process lifetime, and retains the remote run directory. Review the private local run receipt and recovered workspace before deciding whether to resume. Session resumption across separate CLI invocations is not yet implemented.

The Agent Client Protocol is a message and permission interface; its security guidance says the agent process has the permissions it was launched with, and that permission requests are advisory. Keep OS/account confinement independent from ACP, and qualify allowed and denied paths before unattended workspace-write use: [ACP security guidance](https://agentclientprotocol.com/protocol/v1/security), [ACP tool calls and permission requests](https://agentclientprotocol.com/protocol/v1/tool-calls), [ACP transports](https://agentclientprotocol.com/protocol/v1/transports).
