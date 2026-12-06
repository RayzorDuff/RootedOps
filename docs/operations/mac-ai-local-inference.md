# Mac AI local inference and OpenCode tools

The local Ollama adapter runs OpenCode in the existing macOS sandbox and routes inference through the parent-held loopback gateway. Tool authorization and network restrictions remain enforced by that sandbox.

## Hosted text-only execution

For an explicitly selected hosted provider, `mac-ai-handoff run` uses a direct parent-held completion when `--allow-tools` is absent and authorization remains `read-only`. This path does not start OpenCode, create a loopback server, submit tool schemas, run shell commands, or edit the workspace. It sends only the prompt and committed source explicitly named with `--scope`; each exported file is included as read-only text and bounded by the selected context and request limits. Disclosure approval and the explicit unknown-allowance exception remain required. The provider and exact model must be selected by the operator. The gateway makes no retries or provider fallback.

Use this mode to qualify provider text inference independently from tool execution:

```sh
mac-ai-handoff doctor --provider groq-free --model openai/gpt-oss-120b --mode text-only --json
mac-ai-handoff run RootedOps --workspace "$HOME/GitHub" \
  --provider groq-free --model openai/gpt-oss-120b \
  --beneficiary rootedops-shared-rooted-psyche --auth-profile rooted \
  --approve-disclosure --allow-unknown-allowance --scope README.md \
  --max-requests 3 --max-tokens 12000 --timeout 120 --json \
  --prompt 'Summarize the scoped README and identify one concrete follow-up.'
```

The same command shape works with these explicit model selections:

```sh
mac-ai-handoff doctor --provider runcrate-free --model deepseek-ai/DeepSeek-V4.1-Flash --mode text-only --json
mac-ai-handoff doctor --provider openrouter-free --model "$APPROVED_OPENROUTER_FREE_MODEL" --mode text-only --json
mac-ai-handoff doctor --provider opencode-hosted-free --model "$APPROVED_OPENCODE_FREE_MODEL" --mode text-only --json
```

To run them, substitute the same provider/model in the `run` command above. For Groq and Runcrate, the corresponding parent environment credential and free-tier/extra-usage confirmation are required by `hosted.py`. OpenRouter requires its parent API credential and a currently catalog-qualified `:free` model with every price at zero. The OpenCode-hosted catalog route has no separate parent API credential in this adapter; endpoint authentication and direct inference are not yet native-accepted, so select it only for an explicitly bounded qualification. No credential is read by the client process or written into receipts.

### Provider capability and qualification matrix

| Resource | Direct text path | Tool-enabled path | Workspace-write |
| --- | --- | --- | --- |
| Groq GPT-OSS 120B | Implemented; exact active model, parent key and free-plan attestation required; actual direct-path acceptance pending | Catalog advertises tools; must pass OpenCode, sandbox, ripgrep and native tool acceptance | Separate native edit and validation acceptance required |
| Runcrate DeepSeek V4.1 Flash | Implemented; exact free-tier catalog and operator no-extra-usage attestation required; actual direct-path acceptance pending | Catalog-backed tool capability; native shell acceptance pending | Separate native edit and validation acceptance required |
| OpenRouter approved `:free` | Implemented; catalog must report zero price; actual direct-path acceptance pending | Exact model must advertise tools; sandboxed OpenCode acceptance required | Separate native edit and validation acceptance required |
| OpenCode hosted free | Implemented as a catalog candidate; direct endpoint auth/inference not native-qualified | Official OpenCode client and sandbox path; actual hosted acceptance pending | Separate native edit and validation acceptance required |
| Local Ollama | Uses the separate inference-only local gateway; model/context and cloud-disabled checks apply | Separate OpenCode sandbox and qualified ripgrep runtime; native acceptance applies | Separate native edit and validation acceptance applies |

Text-only success does not qualify the provider for tools or writing. Doctor accepts `--mode text-only`, `--mode tools`, or `--mode workspace-write`; for hosted providers the latter two require an exact model that advertises tools, OpenCode, macOS sandbox support, and ripgrep. Doctor checks readiness only, not actual inference or task acceptance. Unknown free quota remains unknown and requires the per-run exception; no automatic provider fallback or paid route is available.

The structured receipt records `execution_mode=direct-text-only`, inference request count, reserved UTF-8 token upper bound, private findings path, failure stage, and one of the stable failure classes: local request budget, upstream context rejection, model identity mismatch, provider schema, upstream authentication, upstream rate limit, or allowance exhaustion. Raw responses and credentials are not included in receipts. The byte-derived reservation is conservative and is not model-specific tokenization.

Use `--allow-tools` to select the separate OpenCode path. That path requires the native sandbox, qualified ripgrep runtime and exact tool capability. Passing text-only acceptance does not imply shell or workspace-write qualification. Workspace-write also requires explicit `--authorization-mode workspace-write`, committed scopes, and independent validation commands.

## OpenCode glob and grep runtime

When a task explicitly authorizes tools, the parent locates a trusted `rg` executable, verifies its version output, copies it into a new private runtime directory, and records its exact version and SHA-256 in the private receipt. On macOS, the parent recursively inspects the Mach-O load commands with the system `otool`. System libraries remain covered by the platform paths already present in the base profile. Every non-system dependency must resolve to a trusted, non-writable regular file under Homebrew's canonical Cellar tree; the receipt binds its load path, canonical path, and SHA-256. The sandbox receives read access to only those verified literal dependency paths and execute access to only the staged `rg` file. It does not receive access to a package-manager subtree or arbitrary downloaded executable. Missing, unresolved, changed, mutable, unsupported, or out-of-root dependencies fail before inference.

If the ripgrep binary or any dependency cannot be qualified or staged, preflight fails before inference. The private receipt identifies the preflight stage, exact reason, retained workspace, and artifact directory. Doctor reports the dependency-closure and nested glob/grep/read checks separately from basic model/client readiness. No hosted fallback is attempted. Do not resolve this by widening process execution, filesystem access, or network permissions.

For source-based runs, the private receipt records a preflight inventory with file count, total and largest file sizes, and the configured model context ceiling. The gateway validates the complete rendered JSON input envelope, including tool declarations and accumulated tool history, plus reserved output, before forwarding. It uses a conservative UTF-8 byte upper bound rather than a model tokenizer; this can reject some requests that would fit in tokens. The limit is never increased automatically. When a scope is too large, narrow it or ask the operator for an explicitly bounded file/line range. Native OpenCode read pagination and the exact production model's tokenizer accounting still require qualification.

## Context rejection and partial results

The gateway accepts only the configured local model and enforces bounded request size, a conservative UTF-8 byte ceiling over the fully rendered message history, output, and wall-clock limits. The byte ceiling is intentionally conservative; it is not model-specific tokenizer accounting. A structured `context_limit_exceeded` response remains a context failure even if unrelated diagnostic text contains authentication-like words. It is not retried with a larger limit or a different provider.

If execution fails after partial work, receipts mark the partial findings incomplete. Any partial text and bounded tool-name/status summary are stored in the private run directory; they are not reported as completed findings. Review the private client diagnostics and source-size inventory, then submit a separately bounded task after explicitly reviewing its scope and context budget.

## Required native acceptance

Deterministic tests cover the observed sequence of five failed grep calls, one successful read, then an HTTP 413 `context_limit_exceeded`, and verify that it is classified as context exhaustion while preserving partial evidence. They also verify exact dependency-closure parsing, missing-library failure, narrow sandbox rules, and exit-zero responses with denied/failed tools or no non-whitespace response. The native probe directly exercises nested-file `rg --files`, `rg -n`, and sandboxed file reading without invoking inference. The current managed execution host blocks creation of native macOS sandbox processes, so that probe could not be qualified locally here. Before release acceptance, run Doctor on the operator Mac and record its three passing native checks, the exact staged ripgrep version/digest and dylib paths/digests, then run an explicitly bounded local-only completion. These checks do not rerun OrgWorks or use hosted inference. Model-specific tokenizer accounting remains a separate open item; the byte upper bound is still conservative and may reject requests that would fit.
