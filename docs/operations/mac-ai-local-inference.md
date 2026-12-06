# Mac AI local inference and OpenCode tools

The local Ollama adapter runs OpenCode in the existing macOS sandbox and routes inference through the parent-held loopback gateway. Tool authorization and network restrictions remain enforced by that sandbox.

## OpenCode glob and grep runtime

When a task explicitly authorizes tools, the parent locates a trusted `rg` executable, verifies its version output, copies it into a new private runtime directory, records the exact version and SHA-256 in the execution receipt, and gives the sandbox permission to execute only that staged file. The staged copy is under the run directory but outside the agent-writable workspace and state directories. Its binary bytes are therefore fixed for the duration of the run. The sandbox does not allow an entire package-manager directory or arbitrary downloaded executables.

If no trusted ripgrep binary can be qualified or staged, preflight fails before inference. No hosted fallback is attempted. Do not resolve this by widening process execution, filesystem access, or network permissions.

For source-based runs, the private receipt records a preflight inventory with file count, total and largest file sizes, and the configured model context ceiling. The gateway validates the complete rendered JSON input envelope, including tool declarations and accumulated tool history, plus reserved output, before forwarding. It uses a conservative UTF-8 byte upper bound rather than a model tokenizer; this can reject some requests that would fit in tokens. The limit is never increased automatically. When a scope is too large, narrow it or ask the operator for an explicitly bounded file/line range. Native OpenCode read pagination and the exact production model's tokenizer accounting still require qualification.

## Context rejection and partial results

The gateway accepts only the configured local model and enforces bounded request size, a conservative UTF-8 byte ceiling over the fully rendered message history, output, and wall-clock limits. The byte ceiling is intentionally conservative; it is not model-specific tokenizer accounting. A structured `context_limit_exceeded` response remains a context failure even if unrelated diagnostic text contains authentication-like words. It is not retried with a larger limit or a different provider.

If execution fails after partial work, receipts mark the partial findings incomplete. Any partial text and bounded tool-name/status summary are stored in the private run directory; they are not reported as completed findings. Review the private client diagnostics and source-size inventory, then submit a separately bounded task after explicitly reviewing its scope and context budget.

## Required native acceptance

Deterministic tests cover the observed sequence of five failed grep calls, one successful read, then an HTTP 413 `context_limit_exceeded`, and verify that it is classified as context exhaustion while preserving partial evidence. Exit-zero responses with denied/failed tools or no non-whitespace response are recorded as failures with incomplete evidence. The native sandbox qualification now also probes nested-file `rg --files` and `rg -n` using only the staged binary. This is a test recipe, not evidence that it passed in this environment. Before qualifying a release, run a small read-only task against nested committed source in the target Mac sandbox and record successful native `glob`, `grep`, and `read`, the exact staged ripgrep version/digest, one bounded completion below the gateway limit, and the private receipt's complete failure/success counts. Do not retry the prior OrgWorks task or increase context budgets solely to obtain a passing result. Native Antigravity/Codex acceptance remains separate.
