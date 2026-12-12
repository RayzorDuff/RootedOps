# Develop RootedOps

Start from [architecture](ARCHITECTURE.md) and [SPEC](SPEC.md), then inspect the implementation for the affected service. RootedOps owns infrastructure and shared ERP/integration code; other applications retain their schemas, UI source and release histories.

Use a topic branch, keep changes scoped and follow [CONTRIBUTING](../CONTRIBUTING.md). Preserve private operational configuration outside Git. A disposable development environment must not inherit live mail/payment/provider credentials. Generated Appsmith artifacts belong to their owning repository's pinned exporter.

## Focused validation

Existing entry points include:

```bash
make validate
python3 scripts/validate_release.py
python3 scripts/validate_coordinated_release.py
python3 scripts/check_documentation.py
git diff --check
git diff --stat
git diff --summary
```

History-preservation checks require the recorded commits/tags to be fetched; CI uses full history. Choose the actual affected test module under `tests/`; `make commerce-test` exercises the commerce suites. Native Frappe and application/browser tests require their documented isolated fixtures. Do not repeat accepted full recovery or production exercises for prose changes. CI regressions do not establish live provider or production acceptance.

Review documentation examples against CLI parsers, Compose definitions and installed-version behavior. The supplemental `integrations/commerce/validation/` harness uses an isolated pinned PGlite database; it is not a replacement for native database acceptance. Historical detailed setup/API recipes remain accessible through the engineering index, with their original source identity.

## Mac AI development operator

`mac-ai-handoff` accepts multiline stdin, an explicit provider/model, a repository
and beneficiary, a deadline and controlled tool authorization. It never publishes,
merges, deploys or uploads a report. Use Python 3.12 or newer and OpenCode 2.4.4.
Keep development in topic worktrees and follow the review policy above.

### Install, verify and roll back

Run from a clean, reviewed RootedOps commit. The installer copies **committed HEAD
bytes**, ignoring uncommitted changes, into a revision directory beside the user
bin directory under `~/.local/share/rootedops-mac-ai/`. The installed command does
not reference a mutable development checkout. Verification hashes every installed
source file, and the installed entrypoint checks those hashes on each invocation.
These checks detect drift; they are not a signature against a compromised user.

```bash
python3 scripts/install_mac_ai_handoff.py upgrade
python3 scripts/install_mac_ai_handoff.py verify
export PATH="$HOME/.local/bin:$PATH"
mac-ai-handoff status --json
```

Use `install` for first installation, `upgrade` for an existing managed wrapper,
`rollback` to return to the previous revision installation, and `uninstall` to
remove only the managed command. Version directories, receipts and edited source
copies remain available. Unrelated commands and symlinked managed directories
are refused. An upgrade from the old mutable wrapper is supported; rollback to
that mutable wrapper is deliberately refused. No shell startup file is changed.

### Provider readiness

| Provider | Current behavior | Dispatch requirements |
| --- | --- | --- |
| `opencode-hosted-free` | Shared bounded OpenCode engine; native acceptance pending | Exact live zero-price catalog entry; signed-out official client; disclosure approval; explicit unknown-quota exception |
| `openrouter-free` | Same engine; public catalog discovery exercised without inference | Exact `:free` catalog entry with zero known charges; explicit key; disclosure approval; explicit unknown-quota exception |
| `ollama` | Consolidated local OpenCode server/client engine; supports `read-only` text and scoped `workspace-write` with `--allow-tools` and `--validate` | Cloud-disabled trusted loopback service (`127.0.0.1:11434`) and verified installed tagged model (`qwen3.5-opencode:16k`, `mimo-opencode:16k`, `gemma4-opencode:16k`, `qwen2.5-coder:7b`) |
| `google-antigravity` | SSH-based remote execution (`remote-linode`) with explicit profile isolation (`edanks`, `dank`, `rooted`) and `agy` protocol parser | Private `remote-profiles.json`, strict SSH host verification, remote identity/version/usage check, beneficiary-to-profile match, `--approve-disclosure` |
| `openai-chatgpt` | SSH-based remote execution (`remote-linode`) with explicit profile isolation (`edanks`, `dank`, `rooted`) and Codex JSONL parser | Private `remote-profiles.json`, strict SSH host verification, `codex-cli 0.174.0`, `codex login status`, `--approve-disclosure`, `--allow-unknown-allowance` |
| `google-gemini-api` | Planned; execution blocked (unfinished integration in separate Mac checkout) | Separate eligibility, privacy and free-tier qualification required; reconcile against `ProviderAdapter`, `evaluate_profile_eligibility`, `ExecutionReceipt`, `runtime.py`, and `mac_ai_acceptance.py` |

`implemented` in the capability inventory means source exists; it does not assert
native acceptance or dispatch readiness. Doctor returns a failing exit status for
blocked providers. Neither subscription provider is selected automatically.
Antigravity beneficiary eligibility remains restricted to Rooted Psyche,
SignatureGate nonprofit work and shared RootedOps/OrgWorks work materially
benefiting Rooted Psyche. An auth-profile label does not establish account identity.
No individual entitlement pooling or account rotation is supported.

### Provider and local model qualification

The operator-qualified baseline is commit `f0ee1bdbb1d0383995763123d072d0ed5e4c244b`.
OpenRouter Flint V1.1 Free passed native live text, shell and scoped edit with
independent tests; a later larger engineering task failed. Do not equate
synthetic acceptance with sustained development quality. OpenCode hosted
`deepseek-v4.1-flash-free` remains catalog-qualified but transport-unqualified.
Gemini Developer API direct and native OpenCode inference worked on the
operator-confirmed free-tier project; the controlled Gemini adapter remains
in a separate operator Mac checkout pending source review, rate pacing and
multi-turn tool qualification. When reconciling that checkout with this engine,
preserve compatibility with these interfaces:

- `ProviderAdapter` (`doctor(DoctorRequest)`, `execute(TaskSpec, OperationalAuthorization, EligibilityDecision)`) and `ProviderRegistry` in `scripts/mac_ai/providers.py`
- `evaluate_profile_eligibility(...)` in `scripts/mac_ai/eligibility.py` (using `DoctorRequest.auth_profile` and `TaskSpec.auth_profile`)
- `ExecutionReceipt` (`EXECUTION_LOCATIONS`, `workspace_evidence`, `tool_status`, `token_usage`, `continuation_record`) in `scripts/mac_ai/schema.py`
- `RuntimeFailure`, `category(...)`, and `private_diagnostics(...)` in `scripts/mac_ai/runtime.py`
- `safe_directory`, `export_source`, `qualify_sandbox`, and `file_inventory` in `scripts/mac_ai/safety.py`
- `classify_failure(...)` and `ACCEPTANCE_PROVIDERS` in `scripts/mac_ai_acceptance.py`

Use actual model capability and measured task outcomes to select a local model.
On the 16 GB operator Mac, compare the existing Qwen 3.5 9B and Qwen 2.5 Coder
7B with Gemma 4 12B and MiMo V2.6 9B in separate, explicitly approved runs.
Start with a 16K context, one loaded model at a time; measure peak memory
pressure, elapsed time, scope compliance, tool success, independent tests and
reviewed correctness on the same fixed source/task. A model download or
successful chat does not establish coding-agent readiness. Preserve the
local-only text adapter boundary until native tool isolation is qualified.

Hosted free options are conditional, not unlimited. As of 2026-12-05 the
operator catalog showed no qualifying OpenRouter DeepSeek entry, but OpenCode
still listed its free DeepSeek model. NVIDIA's V4 Flash, V4.1 Flash and
V4 Flash 0731 hosted playgrounds reported deprecated endpoints despite older
free-endpoint catalog labels. Do not register an executable NVIDIA DeepSeek
adapter or provision a credential for a retired endpoint. Recheck current
availability before qualification. Groq is a separate candidate; verify the
actual account free tier and exact active model before adding an adapter.
No paid fallback or billing activation is implied.

Antigravity OAuth login, Workspace Gemini app benefits and Gemini Developer
API project keys are separate entitlements. Google Workspace does not add
Antigravity starter quota. Gemini Developer API rate limits are per project,
not per key. Use explicit authentication profiles scoped to the genuine
beneficiary organization; do not pool or rotate identities to evade limits.
Keep credentials in the operator secret manager and outside source and agent
prompts. Rate-aware execution must include auxiliary inference and repeated
context, preserve deadlines and report partial results.

### Discover models and provide authentication

```bash
mac-ai-handoff doctor --provider opencode-hosted-free --json
mac-ai-handoff doctor --provider openrouter-free --json
mac-ai-handoff doctor --provider ollama --json
```

Hosted doctors inspect public catalogs, never authentication stores or inference.
Prices and tool/context capabilities are verified afresh before each dispatch.
Missing price fields, nonzero ancillary charges, alias/router names and unavailable
models are refused. No default hosted model is installed. Select an exact `name`
from doctor output; check the provider's current privacy terms before approving
source disclosure. Free models can disappear or return rate limits without notice.

For OpenRouter, create a separate restricted key in the provider console with no
paid use, no auto top-up and no BYOK fallback. Keep the existing LibreChat paid key
separate. Supply the approved key only to the parent command using the
`MAC_AI_OPENROUTER_KEY` environment variable, preferably via the operator's secret
manager. Do not paste keys into prompts, shell history or repository configuration.
The child receives only an ephemeral loopback gateway token. Clear the environment
variable after use. OpenCode hosted uses its official signed-out free tier; the
operator's existing Personal login and local-only global profile are untouched.
A free-tier access refusal is a blocker, never grounds to spoof client attribution,
copy OAuth credentials or activate a paid fallback.

### Run an approved task

`-` targets the current checkout; a repository name targets one child of
`--workspace` (default `WORKSPACE` or `~/GitHub`). A hosted task requires explicit
approval for its prompt and every exported file. `--scope` is repeatable and accepts
literal relative files/directories at committed HEAD. Untracked/local changes,
Git metadata, symlinks, submodules and common credential filenames are excluded or
refused. Filename filtering is not content redaction: inspect the committed source
before approving disclosure. Keep private data out of the approved scopes.

```bash
mac-ai-handoff run - --provider openrouter-free --model "$APPROVED_MODEL" \
  --beneficiary rootedops-shared-rooted-psyche --auth-profile shared-development \
  --approve-disclosure --allow-unknown-allowance \
  --allow-tools --authorization-mode workspace-write \
  --scope scripts/example.py --scope tests/test_example.py \
  --validate 'python3 -m unittest discover -s tests -p test_example.py' \
  --timeout 600 --max-requests 12 --max-tokens 200000 --issue RootedOps#178 <<'TASK'
Review the scoped example and tests. Implement the requested focused correction,
run the tests, and describe the changed behavior and remaining limitations.
TASK
```

Replace example scopes with actual reviewed files. Tool execution takes place in a
private retained source copy under `~/Library/Application Support/RootedOps/MacAI/runs/`.
It never modifies the original checkout. Review and manually adopt approved edits;
there is no automatic patch application, commit, push or replay. The source copy
has no original Git configuration or remote. `read-only` permits reads and optional
shell tools but denies source writes at the OS level; `workspace-write` permits
writes only in the source copy and disposable client state. `operator-approved`,
production access and unrestricted shell-network access remain unsupported.

### Enforced boundaries and budgets

The parent owns HTTPS egress to one fixed provider endpoint and any explicit API
key. The sandboxed OpenCode client and its descendants can reach only the run's
loopback inference gateway. The gateway validates every request's model and path,
rejects fallback model lists, limits requests and a conservative aggregate text
input/output reservation, forces bounded output, and refuses non-text inputs.
OpenRouter also receives zero maximum prompt/completion prices and no provider
fallback. Server-side charges still depend on provider enforcement and truthful
pricing; use provider spending controls as an additional boundary.

The macOS profile denies credential/home reads, Keychain IPC, writes outside the
private run, and direct SSH/GitHub/production networking. It allows required system
executables/libraries and the current Python runtime. Native synthetic negative
probes run before every hosted dispatch. Failure to establish the profile or run
OpenCode 2.4.4 inside it prevents dispatch. OpenCode v2 provider policies and tool
permissions supplement these OS and gateway controls. Arbitrary shell tools can
consume CPU/disk inside the retained run; the deadline terminates the client process
group. These controls are not a VM or protection against a compromised host/kernel.
Native client startup, event parsing and hosted compatibility must pass operator
acceptance; cloud unit tests cannot establish those facts.

Unknown hosted quota remains `unknown`, including after successful requests.
`--allow-unknown-allowance` is an explicit one-run policy exception; it does not
assert remaining quota. The gateway does not retry failed inference requests itself.
Client retries consume the same fixed request/token budget. Token reservations cover
serialized text request bytes plus maximum requested output; provider-internal
hidden overhead cannot be independently metered. Time and request limits remain hard
local bounds. No paid model substitution or cross-provider failure fallback occurs.

`--provider auto` considers explicitly supplied `--candidate provider=exact-model`
entries in hosted OpenCode, then OpenRouter order, only with disclosure approval and
the unknown-quota exception. An eligible healthy local Ollama text task may be
selected for `--complexity low` without tools or writes. Otherwise routing refuses;
manual provider selection remains available. Capability/quality benchmarks and Mac
memory-aware scheduling remain future work, rather than fabricated routing signals.

### Reports and continuation

Every dispatched task produces a private JSON receipt and a Markdown report under
`~/Documents/MacAI/Reports/`, with unique history and atomic `latest.md`. Override
with `--report-dir` or `MAC_AI_REPORT_DIR`. Report/receipt directories must be owned
by the user, non-symlinked and 0700; outputs are 0600. Unsafe output locations prevent
dispatch. Report-write failure returns nonzero (74), with failure recorded in the
receipt. Force-killing the parent or losing the disk can still prevent final output.

```bash
mac-ai-handoff reports open
mac-ai-handoff reports latest
mac-ai-handoff reports latest --copy
mac-ai-handoff continuation /absolute/path/to/private-receipt.json
```

Receipts capture source base/final revisions and dirty state, retained workspace,
changed file identities and independent `--validate` exit codes. Agent test claims
are not validation evidence. Raw findings remain private in `findings.txt`; reports
include observed changes/checks and explicitly omit unreviewed agent text. Review
that private file before sharing detailed findings. Continuation is durable metadata
inside each receipt. It never automatically resumes sessions or repeats side effects.

### Native acceptance and CI

```bash
python3 -m unittest discover -s tests -p 'test_mac_ai_*.py' -v
python3 -m unittest tests/test_ollama_tooling.py tests/test_native_codex_bootstrap.py tests/test_linode_ai_agents.py -v
python3 scripts/mac_ai_acceptance.py --provider ollama --model qwen3.5-opencode:16k
python3 scripts/mac_ai_acceptance.py --provider ollama --model qwen3.5-opencode:16k --live
python3 scripts/mac_ai_acceptance.py --provider runcrate-free --model deepseek-ai/DeepSeek-V4.1-Flash --stage edit --edit-max-requests 12 --live
python3 scripts/mac_ai_acceptance.py --provider openrouter-free --model "$APPROVED_MODEL" --live
```

The first acceptance command only runs native synthetic security probes. `--live`
authorizes three bounded synthetic hosted tasks: text, observed shell execution,
and a scoped code fix with independently executed tests. All reports stay local;
return the Markdown report when a stage fails. Repeat with `opencode-hosted-free`
when its public catalog and native free tier are available. No production data or
provisioning is used. Dedicated CI covers Linux/macOS and Python 3.12/3.14 without
provider credentials or live inference. A native startup failure remains a real
acceptance blocker even when all synthetic protocol fixtures pass.

Future isolated integrations include OpenHands, mini-SWE-agent, PR-Agent, GitHub
Agentic Workflows/OpenCode Actions, additional free providers and authorized Test3
execution. Separate runner compute allowance from inference allowance; do not expose
secrets to untrusted agent jobs or enable automatic merge/deploy.

## Documentation maintenance

Update an existing authoritative guide rather than creating a new issue/date-named instruction file by default. Human-facing pages must work without prior conversations. Keep task procedures, configuration reference, specifications, decisions and acceptance distinct. Use descriptive topic names and link to deeper context only where useful.

When source behavior changes, update the relevant guide and contract together. Preserve exact historical content in indexed records when retiring an old procedure. Mark it non-authoritative and update active consumers atomically; consolidate old-to-new routes in the engineering archive index instead of leaving individual obsolete-document placeholders. A deeper directory is not a privacy boundary.

Keep machine contracts at deliberate documented paths: `config/deployment/manifest.json` for the reviewed source inventory, `tests/fixtures/commerce/` for commerce inputs, `docs/engineering/examples/` for recovery examples and `docs/images/` for illustrations. Do not rewrite generated metadata or move legitimate code-adjacent references for appearance. Current examples, hashes, keys and hostnames must be distinguished from historical acceptance. Keep private evidence and credentials out of source and logs.

Maintain `docs/` as the only primary documentation directory. Update authoritative guides instead of competing standalone documents. Do not create permanent CHATGPT_HANDOFF or equivalent development-session files; AI instructions belong in AGENTS.md with maintained specifications and engineering context. Keep the repository root and application directories focused on current software and legitimate code-adjacent references.

Keep temporary release preparation packets separate from published version notes. Archive completed packets with original paths, revisions and hashes. Use the consolidated historical lookup instead of obsolete-document placeholders. Preserve machine-readable contracts at deliberate documented locations, updating all actual consumers atomically; inspect cross-repository references and qualify immutable historical links with their original revisions. `LINODE_SETUP.md` is the sole retired-path exception: backup captures it as `linode-setup-md.tgz`, so preserve that identity and format.

## Release maintenance

VERSION identifies a prepared/accepted milestone. Routine commits and CI use Git SHAs; routine PRs add meaningful Unreleased entries to root `CHANGELOG.md`. Do not bump VERSION or create a release directory per development phase.

| Event | Identity |
| --- | --- |
| Development/CI | Commit SHA or build ID |
| Release candidate | Prerelease identifier if distributed |
| Accepted feature milestone | Minor version |
| Accepted correction | Patch version |
| Incompatible public contract | Major version when warranted |

Prepare from a clean reviewed branch with `make prepare-release VERSION=x.y.z RELEASE_DATE=YYYY-MM-DD`. Complete the dated changelog entry and `releases/vX.Y.Z/RELEASE_NOTES.md`, run `make release-check` and applicable focused checks, then open a PR for owner review. These commands do not deploy or publish.

Release notes are the human-readable GitHub Release body: overview, meaningful highlights, upgrade/compatibility guidance and material limitations. Put detailed engineering closeout/evidence elsewhere. Never publish placeholder notes, preparation-stage narration or commit-by-commit history as the user announcement.

After approval, tag the exact reviewed release commit and publish its versioned notes. Preserve existing tags/assets and coordinated compatibility receipts; final merged identity can be recorded in an external immutable receipt to avoid a circular self-SHA. Source/version metadata alone does not authorize migrations or container recreation. Follow [UPGRADING](UPGRADING.md) for operational adoption and [the release-directory index](../releases/README.md) for historical records.

### Coordinated publication and receipts

Prepare a new coordination manifest outside `releases/archive/` (preferably `releases/vX.Y.Z/coordination.json`). Record reviewed component versions, accepted/candidate revisions, artifact hashes, migration scope, any required rollback metadata and intended annotated tags. Do not copy an earlier compatibility baseline as a requirement on changed artifacts. Validate the explicit candidate with `python3 scripts/validate_coordinated_release.py --manifest /path/to/new/manifest.json --workspace ..`; this mode reads current candidate files and versions. Keep the pinned runtime source separate from the documentation merge base: a version bump does not repin export provenance. Compact runtime inventories can verify unchanged bytes independently of version metadata. Record external component candidate SHAs directly; resolve RootedOps’ own candidate through its reviewed PR and final tagged commit to avoid a self-referential SHA. Commit the reviewed manifest at a deliberate repository-relative path before tagging when a compatibility receipt will refer to it.

For publication, confirm each PR is merged and its final CI passed; resolve the actual merge SHA from GitHub and verify its VERSION and reviewed scope. Create annotated component tags at those exact commits in dependency order (UI source, owning application, dependent applications, infrastructure). Existing tags/releases require inspection, never overwrite. Publish notes read from each tagged commit's versioned RELEASE_NOTES.md, rather than an arbitrary working tree. Owner approval remains required for tags and publication.

Once all reviewed tags are fetched, `scripts/write_coordinated_release_receipt.py --workspace .. --manifest <committed-packet>/manifest.json --output <new-file>` verifies annotated tags, source ancestry, versions and exact manifest bytes at the RootedOps tag. It records final commits and the manifest SHA256 without a circular self-SHA. It requires an unused output filename. Review before attaching a new asset without replacement. The writer refuses archived packets; never regenerate a published receipt.

The default `python3 scripts/validate_coordinated_release.py` validates the immutable [2026.12 archive](../releases/archive/coordinated/README.md), including its original manifest hash and 44 development release archives. Add `--workspace ..` to verify component artifacts and provenance at the recorded published commits. Current application versions/files need not match this historical baseline. CI also runs `python3 scripts/validate_coordinated_release.py --current`: for an already tagged VERSION it verifies that the published manifest remains byte-identical to the tagged record and that the tag is an ancestor of the candidate, without comparing development runtime files to that release. For an unpublished VERSION with a coordination manifest it runs strict candidate validation. Explicit `--manifest` always validates current candidate bytes. A normal feature PR must not bump VERSION merely to pass CI. These commands do not create tags, deploy, reactivate migrations or reopen completed acceptance gates.
