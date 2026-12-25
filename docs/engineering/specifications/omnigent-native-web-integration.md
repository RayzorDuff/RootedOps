# Omnigent native web integration

An [AgentWorks](agentworks.md) contract for its integration with upstream Omnigent.

This specification covers how RootedOps worker infrastructure is exposed through Omnigent's native browser interface (#216, #195, #212): pinned picker agents, model selection before the first prompt, account-local provider credentials, worker readiness, the Antigravity launch guard and supervised task launch. The operator procedure is in [Omnigent operations](../../operations/omnigent.md). Routing, reservations, workspaces and recovery remain as specified in the [task orchestration decision](../decisions/omnigent-task-orchestration.md); nothing here adds a scheduler, task store or dispatcher.

## Integration provenance

Branch `feature/216-omnigent-web-integration` starts at #287 `52a94f4976f263dba952e5d93786c5f9478f3aa1` and merges, without modifying the source branches:

| PR | Branch | Head merged |
| --- | --- | --- |
| #289 | `feature/195-free-inference-providers-integration` (contains recovery checkpoint `caf9b30bc5933bf8cd3a5bbc6504ecde08a8fe6c`) | `257ae6dbda31ddeceb0d302e198505096d053971` |
| #290 | `feature/216-task-recovery` | `fe2948045c32382c76ede0b4cc0d4bfa6022109c` |
| #288 | `feature/286-dell-qualification` | `5c604ad25a5823b1d3d24b446cf753afd16060a8` |

Only `Makefile` and `CHANGELOG.md` conflicted; both keep every side's entries. `recovery/195-antigravity-checkpoint` and the original interrupted worktrees are unchanged.

## Installed version

Every native runner reports Omnigent 0.24.0 at upstream `0814a5599d516862ab6e1bfd5e5c09a31f76c559` (`direct_url.json`, `_build_info.COMMIT_SHA`). The findings below were checked against that source and against upstream `v0.26.0` (`b966114f344ebe80bc5d5315fbd42f97a2571905`) and `v0.27.0.dev20261218`.

## Native capability matrix

| Capability | Status | Mechanism or gap |
| --- | --- | --- |
| Operator-defined picker agents | Configuration (0.24.0) | Server `OMNIGENT_BUILTIN_AGENT_DIRS`: one single-file spec per entry, name = file stem, seeded at server start, one picker row per agent (`server/app.py` `_ensure_extra_builtin_agents`). |
| Exact model per agent: Claude Code, Codex, OpenCode | Configuration (0.24.0) | `executor.model` is used at native launch when the session has no `model_override`. OpenCode needs `provider/model`; an unprefixed ID is dropped and OpenCode's own default runs. |
| Exact model per agent: Antigravity | Needs upstream correction | `antigravity-native` reads only the session `model_override` (`runner/native/orchestration.py`), through v0.27-dev. |
| Removing a seeded agent | Configuration (0.24.0), indirect | Seeded rows are never deleted, and `DELETE /v1/agents/{id}` does not remove a server agent. With `OMNIGENT_SEEDED_AGENTS` set, a built-in row that no current seeding owns is hidden from `GET /v1/agents` but kept for its conversations (`_ensure_default_agents`, `_retired_builtin_agent_names`). Unset, nothing is hidden. An empty value hides every packaged agent. |
| Host or execution account per agent | Not supported in any release | Agent specs have no host field. The host is chosen in the browser or by `host_id` at session create. |
| Free-text display name | Not supported | The picker shows the capitalized slug; `description` is the hover text. |
| Model before the first prompt | Supported | Session create accepts `model_override` and no `initial_items`; Omnigent sends no title, warm-up or bootstrap inference. |
| Pre-launch model catalog: OpenCode, Antigravity | Needs upstream correction | `GET /v1/hosts/{id}/harnesses/{h}/model-options` serves codex, claude, pi and devin only. |
| Per-agent provider authentication | Runner account configuration | OpenCode merges the runner account's `opencode.json` providers and `model` into each session; `{file:/abs}` references are preserved verbatim. |
| OpenCode stored-credential import | Defect, present through v0.27-dev | `seed_opencode_auth` writes a legacy-shape seed; the key fallback skips any provider in the seed without checking that rows were imported, and non-allowlisted env keys are dropped. Fresh sessions can start unauthenticated. |
| Antigravity headless or bypass launch | Defect for unattended use, present through v0.27-dev | `should_skip_permissions` adds `--dangerously-skip-permissions` for headless CLI launches, `bypassPermissions` specs and `skip` modes. Web launches are attended (`headless=False`). |
| Project defaults | Partial (0.24.0) | Defaults cover agent, workspace and git only, with no host or model and no per-runner repository mapping. v0.26 Factory adds host and model defaults behind a feature flag, together with its own ticket scheduler. |
| Smart Routing | Configuration, not reusable for eligibility | It chooses harness and model from the message. The external backend is used only for AI-Gateway harnesses. It has no host, account, allowance or reservation input. |
| Polly | Configuration (agent override) | It delegates through `sys_session_send` in its own worktrees and schedules by prompt. Reusing it would duplicate RootedOps routing, so it is not used. |
| Scheduled tasks and workflows | Supported, not authorized | Automations perform unattended dispatch. |
| Browser extension pages | Extension (pip entry point) | `omnigent.extensions` can add pages and navigation; it is a later option for a readiness panel. |
| Usage reporting | Partial | `GET /v1/usage` and session reads give cost and tokens. Plan quota and rate-limit windows are not exposed for any harness. |

Upgrade recommendation: stay on 0.24.0. v0.26.0 fixes none of the gaps above for this use case, renames `tool_groups.gadgets` to `spaces`, and adds Factory, which would need evaluation and disabling.

## Pinned agent registration

Source: [docs/ai/omnigent-agent-catalog.json](../../ai/omnigent-agent-catalog.json). Tool: `scripts/ai_omnigent_agents.py`.

- Each catalog entry is one harness, provider and exact model with a stable `ro-` slug. Its workers or candidate hosts must exist in the routing policy, with a matching harness and billing class. Two entries may not pin the same harness and model. Names that would override packaged agents (`polly`, `*-native-ui`) are refused. OpenCode models must be `provider/model` and pass the provider's zero-cost allowlist.
- `picker_rollout` selects the production picker set: `initial` agents may be rendered, and `withheld` agents need a `picker_rollout_reason`. The initial set is Claude Code and the free OpenCode agents. A free agent in it must set `requires_acceptance`, so it is registered only for a host with an operator-recorded fresh-session acceptance whose `model` equals the pin.
- An agent is rendered only when it is in the initial rollout, its model is pinned, its harness honours a spec model and at least one host has fresh evidence. Evidence must be at most one hour old and is bound to the account named inside it:

  | Readiness kind | Evidence |
  | --- | --- |
  | `native_inventory` | An authenticated `ai_worker_inventory.py` row with status `ok` or `quota_unknown` |
  | `opencode_provider_status` | `ai_free_providers.py status` from that account showing the CLI installed, the provider configured with the model, a credential present and `provider.use` allowed |
  | `opencode_cli` | The CLI installed on the policy host |
  | `local_health` | The provider configured, plus the Dell probe reporting healthy with the model listed |

  Operator acceptance records (`{agent: {host: {fresh_session_accepted_at, model}}}`) gate agents that set `requires_acceptance`.
- Rendered specs mirror the packaged native wrapper: `executor.harness`, `executor.model`, `caller_process` with no sandbox, and a shell terminal. They set `spawn: false`, so a pinned worker cannot create child sessions outside RootedOps routing. They set no permission mode. The description carries the display name, model, billing class and ready hosts. Files are JSON, which is valid YAML.
- Staged and active definitions are separate directories, each with a manifest (`role: staged` or `role: active`). `render` writes only a staged directory and refuses an active one. `activate` promotes a verified staged directory and a roster into the active directory. `withdraw` removes agents from the active directory. Each of these replaces the directory atomically and is a no-op when nothing changed. Each moves the previous directory to a mode-0700 `.backups/<timestamp>`, refuses files it did not write and refuses a foreign manifest. `verify` checks hashes, permissions and role, and can parse every spec with the installed Omnigent loader (`--omnigent-python`). `rollback` restores a verified backup of the same role.
- The active directory's generated `server.env` holds `OMNIGENT_BUILTIN_AGENT_DIRS` (container paths of the active specs) and `OMNIGENT_SEEDED_AGENTS` (the roster). Compose reads it as an optional `env_file` from `OMNIGENT_AGENT_SPEC_DIR`. Without an active directory the file is absent and both variables are unset. `check_omnigent_config.py` refuses either variable in `.env`, and refuses an `OMNIGENT_AGENT_SPEC_DIR` that is not a verified active directory.
- The roster (`roster --discovery`) is every built-in server agent the server offers other than `ro-` agents, taken from a read-only discovery of Omnigent 0.24.0. It must be non-empty and contain no `ro-` name. Because the roster stays set, a withdrawn agent's row is hidden while conversations that used it keep their agent. Re-activating the agent reuses its row and refreshes its spec. `withdraw --all` keeps the roster with an empty agent list, which is the feature rollback. Clearing `OMNIGENT_AGENT_SPEC_DIR` would make the hidden rows reappear. `tests/fixtures/omnigent_seeding_probe.py` drives Omnigent 0.24.0's own seeding code to check these rules, and the test suite runs it when the pinned Omnigent is installed.
- Discovery excludes `ro-` agents when mapping a harness to its packaged wrapper, so registration never makes Phase 3 launch preparation ambiguous (`ai_worker_omnigent_client.native_agents`).

Registration eligibility is not availability: each host also reports `allowance` and `available_now`. `available_now` is `no` for exhausted, blocked or rate-limited allowance, and `unknown` when the allowance is unknown. Authentication is never reported as qualification.

## Session preflight

`ai_omnigent_agents.py check-session` verifies a picker-launched session before any task or repository context is sent. It is a supervised operator check. The browser does not run it, and nothing prevents input to an unchecked session. It reads pinned host IDs from a private `--hosts-file` through the routing policy loader (`ai_worker_routing.load_policy`). The tracked policy carries no host IDs, so without the file every session is refused. It returns `verified`, `pending` or `refused`, with exit code 0 only for `verified`. The session is refused when:

- its agent is not a registered pinned agent;
- its host is not policy-pinned (`omnigent_host_id`), is not one the agent was registered for, or has a discovered name that does not match;
- its `model_override` differs from the pin, for example a model remembered by the browser;
- it has already run a turn or reports another model;
- the Phase 3 `verify_session_model` check does not pass for the harness's assurance level.

## Account-local provider credentials

`ai_free_providers.py set-key-reference` points `providers.<id>.settings.apiKey` at `{file:/abs}` for a file directly inside `~/.config/opencode-secrets`. The directory must be mode 0700 and the file mode 0600, a regular file owned by the account and not empty. The key is never read. Every other provider, policy, MCP block and default model is preserved, and `provider.use` is not changed: activation stays `apply --enable`. `set-default-model` requires an enabled provider and a zero-cost exact model.

Credential detection is shared by status, enablement and inventory, in this order: file reference, OpenCode credential store, environment. The secret scanner accepts only environment placeholders, exact absolute `{file:}` references and the literal `apiKey: local-only`.

## Usage contract

Every `api_inference` inventory record carries `usage` with these fields:

| Field | Meaning |
| --- | --- |
| `state` | `unknown`, `observed`, `stale` (over one hour), `exhausted` or `rate_limited` |
| `quota_scope`, `quota_domain` | The shared quota pool and its private domain identifier |
| `local_observed` | Requests, input and output tokens, window and source, from operator-supplied observations |
| `rate_limit_failures` | Up to 20 entries with time, HTTP status, kind and retry-after |
| `reset_at` | Reset or cooldown time, when known |
| `provider_reported` | Fields from a documented read-only provider query |
| `free_allowance_remaining` | Always `null`: no documented source exists and nothing is estimated |

Invalid counters are dropped, not coerced. The only provider query is opt-in (`--query-provider-usage`): OpenRouter's documented `GET /api/v1/key`, authenticated with the account's referenced key and returning only listed non-secret fields. Its credit balance is never treated as free allowance.

## Antigravity launch guard

`ai_antigravity_config.py launch-guard install --apply` writes an account-local `agy` wrapper (mode 0700) that exits 126 on `--dangerously-skip-permissions`, otherwise running the real binary it resolved. A `omnigent-host.service` drop-in places the wrapper first on the runner PATH. `status` is `active` only when the running runner's PATH resolves `agy` to the guard; otherwise detached Antigravity launch remains a release blocker. The wrapper does not strip the flag, which would hang headless turns. It is a guardrail, not a boundary against the account itself.

## Upstream corrections

These are focused corrections; RootedOps keeps no fork.

- **Antigravity spec model:** `antigravity-native` should use `executor.model` when no `model_override` is set, as the other native harnesses do.
- **OpenCode credential import:** after launch, check the session's actual credential rows (or `GET /api/provider`) and connect any authorized key that is missing, instead of trusting `seeded_provider_ids`.
- **Antigravity bypass:** a server or runner setting that refuses headless or bypassed Antigravity launches instead of adding `--dangerously-skip-permissions`.
- **Pre-launch model catalogs:** serve model options for `opencode-native` and `antigravity-native`.
- **Agent host affinity and display names:** an optional host affinity and display name in agent specs.
- **Server agent removal:** an administrator operation, or a seeding option, that retires a seeded agent without the packaged-roster allowlist.
- **Pre-prompt session gate:** a server hook that holds the first message until an external check (such as `check-session`) approves the session.
