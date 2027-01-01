# AgentWorks 0.1.5: qualification state and evidence

Scope: state recorded on 2027-01-01 for [#216](https://github.com/RayzorDuff/RootedOps/issues/216), [#281](https://github.com/RayzorDuff/RootedOps/issues/281), [#286](https://github.com/RayzorDuff/RootedOps/issues/286) and [#299](https://github.com/RayzorDuff/RootedOps/issues/299). It is a snapshot, not a routing input. Production observations are quoted from the issues with their dates and were not repeated.

## Provider and worker matrix

"Text", "tools" and "repository" are separate levels of qualification. "Not shown" means no evidence, not failure.

| Route | Installed and signed in | Text | Tools | Repository development | Allowance | State and blocker |
| --- | --- | --- | --- | --- | --- | --- |
| Claude Code, Team (ai-rooted) | yes (production) | yes | yes, supervised | yes, supervised waves on 0.1.3 | unknown | In use. No supported allowance query for a Team seat |
| Codex (native accounts) | yes (2026-12-18) | yes | not re-shown since | not re-shown since | reported by inventory | Refresh before use |
| Antigravity (native accounts) | yes (2026-12-18) | yes | observed | permission mode unresolved | reported by inventory | Launch adds skip-permissions (#216); not for unattended use |
| OpenCode Zen free (`opencode/big-pickle`) | yes (ai-dank) | failed: free limit; another free model answered once | not shown | not shown | unknown | Pending qualification |
| OpenRouter free (`openrouter/free`, Gemma 4 31B and 26B `:free`) | key held by operator | one CLI reply through `openrouter/free` (2026-12-18) | not shown | not shown | account-wide free pool | Needs worker assignment, key reference, native canary |
| Gemini Developer API free | not configured | not shown | not shown | not shown | unknown | Needs a key from a project without billing. Public data only |
| Groq free plan | not configured | not shown | not shown | not shown | unknown | Operator reported an execution problem; plan limits unverified |
| xAI Grok | not configured | not shown | not shown | not shown | none verified | Blocked: no verified free tier |
| DeepSeek official API | not configured | not shown | not shown | not shown | none verified | Blocked: no free tier described |
| Cloudflare Workers AI, NVIDIA | not configured | not shown | not shown | not shown | unknown | Not started. NVIDIA trial terms exclude production |
| Dell Ollama (`gpt-oss-mac-ai:32k`) | endpoint reachable 2026-12-18 | yes, slow | one search observed | failed | local | Off the picker until qualified |

The two routes to activate first are OpenRouter free and Gemini free. `scripts/ai_free_worker_activation.py commands --target TARGET --account ACCOUNT` prints the ordered steps, including `--dry-run`, backup and the single canary; `ai_free_providers.py rollback` restores the previous configuration. No live activation or canary was run for this increment.

Public evidence on 2027-01-01 (unauthenticated catalogs and documentation only): the pinned OpenRouter free models and Big Pickle were listed at zero price with tool support. Details are in [the provider catalog](../../ai/free-inference-providers.json) under `verification.rechecked`.

## Claude allowance reporting (#281)

From public documentation on 2027-01-01; none of it was tried on a Team seat.

- The status line `rate_limits` field is documented for Pro, Max and Ultra, not Team, and appears only after a model response.
- Agent SDK 0.3.273 and later documents an experimental `usage_report` for the `/usage` command. A `setup-token` credential does not qualify by default.
- No `claude usage` command was found.
- The repository already has `scripts/ai_claude_usage.py`, which reads the native `/usage` screen without inference. It depends on screen layout, so it is a diagnostic, not a supported interface.

Team allowance therefore stays `unknown`. Admission of Claude work remains supervised, and observed exhaustion or rate limits hold later launches.

## Dell

`scripts/ai_dell_availability_probe.py --config` reports `disabled`, `offline`, `unknown`, `degraded`, `busy`, `outside_window` or `available`, separately from qualification. The shipped configuration is disabled. It cannot see a request that is still inside its keep-alive time, or a person using the workstation; `available_windows` is the control for the latter.

The [campaign evidence](../acceptance/dell-qualification-campaign-2026-12-28.md) covers 13 of 31 cells with one round each, so no model is qualified. To compare paths, use one model and context (`gpt-oss-mac-ai:32k`, 32768) for each of: `ai_dell_inference_benchmark.py run` on the Dell itself, the same through the tunnel, its `--harness` mode with OpenCode, and one Omnigent session graded by `ai_dell_coding_qualification.py verify`. Record text, single tool call, isolated edit, tests and checkpoint separately. All four need operator approval and an idle Dell.

## Upstream Omnigent after 0.24.0

Read from public release notes and pull requests on 2027-01-01 through a summarizing fetch. Nothing was installed or upgraded; verify against source before relying on any row.

| 0.1.4 limitation | Upstream | Effect |
| --- | --- | --- |
| No hook before session creation | Unreleased placement and host-access checks merged 31 December; neither is documented as gating creation | Keep the launch page |
| No event trigger | [Triggers](https://omnigent.ai/docs/automate/triggers) are documented with GitHub "Issue opened" from 0.22.0, polled | **Conflicts with the 0.1.4 note.** Inspect the deployed 0.24.0 before planning our own intake |
| Retry and overlap handling | 0.25.0 adds startup retry and skip or queue; 0.26.0 defers rate-limited scheduled runs | Reuse after an upgrade assessment |
| No host capacity limit | None found | AgentWorks admission stays |
| Exact model before the first prompt | Picker pull requests for OpenCode and Antigravity are open | Still a limitation |
| Quota remaining | Not found | Still a limitation |

Upgrade risks noted for 0.27.0: dropped visibility of very old project folders, a hardening change marked breaking in the changelog, and new database columns. Back up and rehearse before any upgrade.

Latest listed release: [0.27.0](https://github.com/omnigent-ai/omnigent/releases).
