# Free-worker activation: provider observations and blockers

Scope: what read-only, key-less queries from the development host established on 2026-12-21, and what still prevents each free provider from becoming a registered worker. No credential was used, no inference was run, no credit was purchased, and no worker or provider configuration was changed. The worker accounts and their provider configuration are on the production host, so account-level evidence (provider status, credential presence, fresh-session acceptance) is not available here.

## Public catalog observations (unauthenticated GET only)

| Candidate | Source | Observed |
| --- | --- | --- |
| OpenRouter Free Models Router `openrouter/free` | OpenRouter public models | zero prompt/completion price, tools supported, 200,000 context |
| `google/gemma-4-31b-it:free` | OpenRouter public models | zero price, tools supported, 262,144 context |
| `google/gemma-4-26b-a4b-it:free` | OpenRouter public models | zero price, tools supported, 262,144 context |
| OpenCode Big Pickle `big-pickle` | OpenCode Zen public models | price 0 input/0 output, tools supported, 200,000 context; the catalog also lists ten other zero-priced Zen models (not evaluated) |
| Gemini free-tier models | Google model list | requires a key (HTTP 403 without one) |
| Groq models | Groq model list | requires a key (HTTP 401 without one) |

Free pricing for the OpenCode-hosted models is temporary; the check is repeated by `scripts/ai_free_worker_activation.py evidence --live` and must be current when billing evidence is recorded.

## What prevents activation, by provider

`ai_free_worker_activation.py report` computes these from the routing policy, the managed-agent catalog and supplied evidence. Items marked *operator* need the production host or a credential.

| Provider | Blockers |
| --- | --- |
| **OpenRouter Free router** (`ro-opencode-openrouter-free`) | Not blocked by billing policy: it is classified a verified free-only router and stays admissible. Remaining: worker unassigned and `planned` in the routing policy, no provider-status evidence from a host, no fresh-session acceptance, no recorded qualification record and billing evidence in the form the launch guard reads (*operator*). |
| **OpenRouter exact models** (`gemma-4-31b`, `gemma-4-26b-a4b`) | Added as pinned agents and planned workers (withheld from registration). Both are zero-priced with tools today. Remaining: assign a host, per-account key reference, provider-status and acceptance evidence, qualification, billing evidence (*operator*). They share the router's account-wide free pool (20 requests/minute; 50/day, or 1,000/day once at least 10 credits were purchased). |
| **Gemini Free** (`ro-opencode-gemini-free`, `google/gemini-3.8-flash`) | The operator's API key is not on this host: key reference, provider status and acceptance missing. The model list needs the key (read-only GET). Free-tier entitlement is per Google Cloud project: the project must have no active Billing account, which only the operator can confirm in the console. Free-tier RPM/RPD are not published, so allowance stays unknown (bounded manual use). Free-tier prompts may be used for training: public or synthetic data only. Worker unassigned and `planned`. |
| **Big Pickle** (`ro-opencode-free`) | No key is needed. Worker `ai-dank/opencode-native/opencode-big-pickle` is `pending_qualification`; edit/test containment is unqualified; no provider-status or fresh-session acceptance evidence from `ai-dank`; free pricing must be rechecked at activation. |
| **Groq** (`ro-opencode-groq-free`) | Withheld from the initial rollout because the operator reported an execution problem. Key reference, provider status and acceptance missing; whether the published limits are the Free or Developer plan is unverified (console Settings → Limits); worker unassigned and `planned`. |

Codex and Antigravity remain later work.

## Operator commands

`python3 scripts/ai_free_worker_activation.py commands --target TARGET --account ACCOUNT` prints, for one target and worker account, the exact ordered commands: status snapshot, typed private key file (the key never passes through RootedOps), `set-key-reference`, `apply --dry-run` then `apply`, `validate`, the OpenRouter read-only usage query, a re-run of the blocker report, and one supervised synthetic canary. The canary is the only step that spends inference; it is manual and each plan contains exactly one.
