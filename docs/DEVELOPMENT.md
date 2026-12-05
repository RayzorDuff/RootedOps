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

## Local OpenCode handoff on macOS

Run the tools from the repository with Python 3 and OpenCode 2.4.4 on PATH. Use a
trusted Ollama service on `127.0.0.1:11434` that reports cloud features disabled
through `/api/status` and already has the selected model. Ollama supports local-only
operation with `OLLAMA_NO_CLOUD=1` in its server environment. The scripts make no
changes to the service or installed configuration.

```bash
./scripts/rootedops_doctor.sh
printf '%s\n' 'Summarize the following development notes.' 'Add focused unit coverage.' |
  ./scripts/ollama_handoff.sh -
./scripts/ollama_handoff.sh RootedOps --workspace "$HOME/GitHub" --prompt 'Suggest a test plan.'
python3 -m unittest discover -s tests -p 'test_ollama_tooling.py' -v
```

Use `-` for the current Git checkout or supply one checkout name under
`--workspace` (default `WORKSPACE` or `~/GitHub`). The prompt comes from stdin
through EOF unless you pass `--prompt`. The default model is
`qwen2.5-coder:7b`; set `--model` or `OPENCODE_MODEL` to select another
installed local tag. `--context` sets the OpenCode context budget (default 16384).
Ollama's actual context is set by its service or model configuration. The
OpenCode run defaults to a 300-second deadline. Change it with `--timeout`.
A deadline expiry stops the private OpenCode process group and returns 124.

Supply the material you want reviewed in the prompt. The checkout is recorded
in the receipt. OpenCode runs from a disposable directory with an isolated
configuration and a tool-deny policy. Model replies appear on stdout after event
verification, and the receipt path appears on stderr. Receipts use mode 0600
under `~/Library/Logs/rootedops` (mode 0700). They contain run metadata and exit
status. Prompts, model output and raw child diagnostics are excluded.

The macOS sandbox limits outbound TCP connections to loopback, permits execution of the
selected OpenCode binary, and limits writes to the disposable directory and
`/dev/null`. OpenCode's standalone server needs a separate loopback port.
The adapter also requires Ollama's cloud-disabled status and a local model listing
with a digest. These checks rely on the identity and truthful responses of the
service bound to that port. OpenCode's tool policy is an application control.
The process still runs as your user with ordinary file-read access. Use a trusted
binary and host. The tests exercise tool denial and local sandbox controls.
Other loopback services remain reachable by the OpenCode process. SSH, GitHub and
production authorization are outside the adapter's contract.
A forcibly terminated adapter can leave an empty or incomplete receipt. Use the
completed receipt and a zero CLI exit status to verify success.

### Provider-neutral mac-ai-handoff foundation

`scripts/mac_ai_handoff.sh` (backed by `scripts/mac_ai/`) provides the
provider-neutral contract and CLI foundation above the local Ollama adapter:

```bash
./scripts/mac_ai_handoff.sh status
./scripts/mac_ai_handoff.sh doctor --provider ollama
./scripts/mac_ai_handoff.sh doctor --provider google-antigravity --beneficiary rootedops-shared-rooted-psyche
./scripts/mac_ai_handoff.sh run - --provider ollama --beneficiary rootedops-shared-rooted-psyche --prompt 'Suggest a test plan.'
./scripts/mac_ai_handoff.sh run - --provider google-antigravity --beneficiary rootedops-shared-rooted-psyche --effort low --timeout 60 --prompt 'Summarize repository status.'
python3 -m unittest discover -s tests -p 'test_mac_ai_*.py' -v
```

The common contract separates execution agent, inference provider, model,
non-secret auth profile, organization eligibility, execution location, available
allowance, operational authorization, and task lifecycle/continuation
(`pending`, `running`, `completed`, `failed`, `interrupted`, `quota-exhausted`,
`awaiting-approval`, `resumable`). Continuation records preserve completed work,
Git revision/branch, worktree identity, validation results, and outstanding
requirements.

Registered providers in this increment:

- `ollama` (`implemented`): wraps the verified local OpenCode 2.4.4 + Ollama adapter.
- `google-antigravity` (`implemented`): wraps the verified Antigravity CLI (`agy` 1.5.24) adapter with `--sandbox`, `--effort`, `--model`, `--output-format stream-json`, `--print-timeout`, `agy usage` quota discovery and reset timestamps, `agy models` discovery, conversation ID capture, tool execution status, token usage metadata, and continuation records. Never uses `--dangerously-skip-permissions`. Note: `--sandbox` and prompt restrictions do not establish complete credential or filesystem isolation because the `agy` process runs as the local user with access to its OAuth session and Google backend.
- `openai-chatgpt`, `openrouter-free`, `opencode-hosted-free`, `google-gemini-api` (`planned`): registered capability metadata only; `doctor` and `run` fail closed without external API calls or silent fallback.

Organization-restricted Google allowances (`google-antigravity`,
`google-gemini-api`) evaluate eligibility from the intended task
`--beneficiary` (`rooted-psyche`, `signaturegate-nonprofit`,
`rootedops-shared-rooted-psyche`, `opsworks-shared-rooted-psyche`), not the
repository name alone. Excluded (`mushroomprocess`, `dank-mushrooms-only`,
`personal`, `commercial-only`) and `unknown` beneficiaries fail closed before
dispatch.

Antigravity CLI help also exposes `--remote-agent` (with `--project`),
`--remote-control`, and `agy remote-control <start|status|stop>`; remote agents
are not launched or enabled in this increment.

Planned future compatibility (documented only, not implemented in this
increment): automatic provider routing, Codex quota discovery, Gemini API and
OpenRouter integration, Mac resource monitoring, Test3 build/test offloading,
and automatic cross-provider continuation.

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

The default `python3 scripts/validate_coordinated_release.py` validates the immutable [2026.12 archive](../releases/archive/coordinated/README.md), including its original manifest hash and 44 development release archives. Add `--workspace ..` to verify component artifacts and provenance at the recorded published commits. Current application versions/files need not match this historical baseline. These commands do not create tags, deploy, reactivate migrations or reopen completed acceptance gates.
