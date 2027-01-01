# Omnigent task orchestration and worker handoff

An [AgentWorks](../specifications/agentworks.md) decision.

Status: proposed for review (#216 Phase 2 and Phase 3; prerequisites: worker routing PR #283, workspace lifecycle PR #284, durable orchestration PR #285; coordinating with #212, #210, #195, #281 and #286). Session dispatch is disabled in this increment.

## Context

Phase 1 ([Omnigent worker routing](omnigent-worker-routing.md)) recommends a worker for a request but keeps no state: each run sees only the reservations passed to it, and a task exists only for as long as one Omnigent conversation does. Work routinely outlives a conversation. A subscription runs out, an authentication expires, a model's context fills, the wrong harness is chosen or a runner disconnects. The next worker may be on another host, under another Linux account, with another harness, and cannot see the first worker's worktree.

Omnigent v0.24.0 owns sessions, harness processes and git worktree creation. #212 (developed concurrently on `ai-edanks`) owns workspace inventory, provisioning and cleanup. This decision adds the durable layer between them and does not duplicate either.

## Decision

### Persistence

Task state lives in one SQLite database (Python standard library) in WAL mode, owned by the operator account that runs orchestration, at a private path outside Git (default `~/.local/state/rootedops/orchestration.sqlite3`, directory mode 0700, file mode 0600).

- Every mutation runs in one `BEGIN IMMEDIATE` transaction, so concurrent CLI invocations, automation and restart recovery serialize on the write lock. Readers never block.
- Lifecycle changes use compare-and-set on a per-task `version`; a stale writer fails with a conflict rather than overwriting.
- Uniqueness is enforced by the database, not by callers: one task per submission key, at most one active attempt per task, at most one active reservation per task, one dispatch key per attempt.
- History is append-only. Each event stores the digest of the previous event for its task, so later edits are detectable.

SQLite fits because every runner shares one machine, all writes come through the operator's orchestration account (workers report through it rather than writing directly) and the volume is a few writes per task-minute. It needs no service, credential or migration tooling, and it survives process restarts with atomic commits. The store is isolated behind one class. Postgres (already deployed for application data) is the upgrade path if orchestration moves to more than one machine or needs concurrent writers in different accounts; worker accounts must not be given write access to this file.

### Task identity and lifecycle

A task is provider-independent. Its ID is derived from a submission key: an explicit idempotency key, or else the canonical digest of repository, GitHub issue, objectives, source revision and task branch. Resubmitting the same content returns the existing task. Reusing a key with different content is refused.

The record holds the repository, issue, objectives, acceptance criteria and their status, priority, deadline, complexity, capabilities and the Phase 1 routing request, the exact source revision (a full 40-character SHA) and task branch. Assignment (worker, provider, model, harness, host, account), Omnigent session references, workspace receipts, attempts and checkpoints are separate rows linked to the task, so a task can pass through any number of workers.

States: `submitted`, `recommended`, `awaiting_approval`, `provisioning`, `running`, `paused`, `quota_blocked`, `approval_blocked`, `checkpointed`, `awaiting_handoff`, `completed`, `failed`, `cancelled`. Only listed transitions are allowed; the last three are terminal. Guards apply in addition to the graph: provisioning needs an operator approval and an active reservation (or a bounded manual authorization); running needs a workspace receipt and a dispatch record; completion needs every acceptance criterion satisfied and, for repository tasks, a verified published checkpoint at the final SHA.

`awaiting_approval` is the operator approving a reservation before provisioning. `approval_blocked` is a running session waiting for a harness permission decision.

### Shared-quota reservations

A reservation is a durable admission claim on one or more Phase 1 quota pools for one task attempt.

- Reserving re-runs the Phase 1 recommender inside the write transaction, with every other active reservation as the ledger. The named worker must still be eligible after those deductions, so two tasks cannot both claim the last allowance of a pool. The loser receives a deterministic `reservation_conflict` with the Phase 1 reasons.
- The governing observation must be fresh at reservation time (Phase 1 freshness). The reservation records that observation's time and digest.
- Reservations expire (`expires_at` from the expected duration plus a bounded grace). Expired, released and consumed reservations stop counting. Expiry is committed in its own transaction before every admission decision (recommend, reserve, approve, reconcile), so neither a crash nor a refused request can leave allowance claimed forever.
- Reconciliation marks the reservation of an ended attempt consumed. An active reservation stays deducted even after a newer observation already reflects some of its use. Double-counting fails closed; the alternative risks over-admission.
- Unknown allowance stays unknown. An undeclared worker is reserved only through an explicitly authorized bounded manual execution: an operator approval reference, at most 60 minutes, supervised, one active per worker, recorded with `fraction: null` and `allowance: unknown`.
- Metered and paid workers are never reserved automatically, and no reservation falls back to another tier. Any change of worker is a new recommendation and a new approval.

### Transferring a task, not a conversation

A handoff transfers the task: objectives, acceptance criteria, the published checkpoint and the record of what was done. It never transfers a conversation. The previous Omnigent session is referenced for context only (`conversation_transfer: false`). The replacement starts a new session in a new workspace from the published checkpoint SHA. A conversation does not contain filesystem state, and the previous worktree is assumed unavailable to the replacement.

The handoff record contains the original objectives and acceptance criteria, completed work and test evidence, branch and exact commit SHA, checkpoint verification, outstanding work and known failures, workspace requirements and dependencies, previous worker and attempt, proposed replacement and a structured reason: `quota_exhausted`, `auth_failed`, `context_exhausted`, `wrong_harness`, `worker_disconnected` or `operator_request`.

A replacement is authorized only when the conditions below hold. They are evaluated inside the reserving transaction for any task that a session has worked on, whichever command led there (`authorize-handoff`, or `recommend` followed by `reserve`), so no path bypasses them and no concurrent change slips between the check and the reservation:

1. the previous session is recorded as ended (a closed or failed session, or a structured failure); a live session blocks handoff;
2. the latest checkpoint is verified published: the remote branch resolves to the checkpoint SHA, as reported by a checkpoint receipt;
3. that receipt describes the previous attempt's own workspace (`workspace_id`), was verified after the attempt ended (`verified_at`) and reports no unpublished state (`dirty_count`, `untracked_count`, `stash_count` and `unpublished_commits` all zero). Unknown workspace state, for example after a disconnection, blocks authorization until a #212 inventory of that workspace reports it;
4. every external side effect recorded as intended has been confirmed or resolved by the operator. Effects whose outcome is uncertain are listed, never replayed automatically;
5. the proposed replacement passes Phase 1 eligibility and holds its own reservation. `auth_failed` never proposes another identity of the same provider account, and `wrong_harness` excludes the harness that was chosen by mistake.

### Duplicate dispatch and restart recovery

Each attempt has a dispatch key (task ID and attempt number) carried as an Omnigent label. An attempt moves `planned`, `dispatch_prepared`, `dispatched`, `ended`. A prepared but unconfirmed dispatch found after a restart becomes `dispatch_uncertain`. It is resolved by looking up the dispatch key in Omnigent session labels, never by launching again. Reconciliation after a restart also expires reservations, maps observed session status onto task states, turns intended-but-unconfirmed side effects into uncertain ones and reports what needs an operator.

### Omnigent adapter

`scripts/ai_worker_omnigent_adapter.py` builds and validates `POST /v1/sessions` bodies for an attempt and interprets session snapshots. It does not send anything: `dispatch` always refuses. The facts below were read from the installed upstream package (0.24.0, commit `0814a5599d516862ab6e1bfd5e5c09a31f76c559`). Tests compare the encoded permission modes, version and revision with that package when it is present.

- `agent_id` is required. A native harness is selected by binding its wrapper agent. Omnigent refuses `harness_override` for agents whose executor is not `omnigent` (`_validated_harness_override`), so the Phase 1 session draft is informational and the adapter never sends `harness_override`. The durable wrapper agent ID per harness and host is discovery data.
- Capabilities are discovered, not assumed: host readiness per harness (`GET /v1/hosts/{id}`), harness capability records (`GET /v1/harnesses`) and the per-host model catalog (`.../model-options`). An exact model must appear in the catalog. If the catalog is unavailable, the model cannot be verified and launch is refused.
- `permission_mode` must be one the harness offers (`native/permission_modes.py`). Approval-skipping modes (`bypassPermissions`, `dontAsk`, `full-access`, `bypass`, `yolo`, `skip`, `dangerous`) are refused. Omnigent refuses them at create as well, and opencode-native offers none.
- The model must be an exact identifier. Workers whose policy entry relies on a harness default (`model: null`) cannot be launched until it is pinned. Discovery data older than 15 minutes is refused.
- An external-host session needs an absolute `workspace` and pinned `host_id`. The #212 receipt supplies the path, and the adapter launches into that existing worktree (`existing_worktree: true`).
- Labels carry task, attempt, dispatch-key, worker and workspace identifiers within the 128/256-character storage limits, outside the server-owned `cost_control.*` and sandbox-profile namespaces.
- Status is `idle`, `launching`, `running`, `waiting` or `failed`. A pending approval is a non-empty `pending_elicitations`. A failure carries `last_task_error.code`, and reachability is `host_online`/`host_resumable`. antigravity-native reports elicitation `NONE`, so its approval requests are not observable through Omnigent.
- Session create has no idempotency key, and the session list has no label filter. Duplicate launch is therefore prevented by the orchestration dispatch state, and recovery finds a session by reading labels from a paged listing.
- Continuation (`POST /v1/sessions/{id}/events`) is used only within the same attempt. Fork or rebinding to another host or harness is not used for handoff.
- Antigravity Auto mode is treated as a host feature whose AppArmor user-namespace prerequisite must be recorded as qualified for that host. The qualification is described in the operations guide.

### #212 integration contract

- **Workspace request** (`rootedops.workspace_request`, emitted by `workspace-request`): `task_id`, `attempt_id`, `dispatch_key`, `workspace_type` (`repository` or `scratch`; scratch requests carry no repository fields), `repository`, exact `base_sha` (the source revision, or the latest verified checkpoint for a replacement), `branch`, `existing_branch`, `owner_linux_account`, `omnigent_host_name`, `write_access`, `recommendation_id` and `request_digest` (canonical SHA-256 of the other fields).
- **Workspace receipt** (`rootedops.workspace_receipt`, produced by #212): `request_digest`, `workspace_id` (`ws-` plus 16 hex, as in the #212 inventory), `repository`, `linux_account`, `omnigent_host_name`, absolute `path`, `branch`, `base_rev`, `head_rev`, `dirty_count`, `untracked_count`, `stash_count` (entries recorded on the task branch) and `unpublished_commits` (all zero for a new workspace), `provisioner` (`name`, content-addressed `revision`), `task_id`, `attempt_id`, `dispatch_key`, `workspace_type`, `start_verified` and `authorization` (`read: verified_fetch`; `write: verified_push_dry_run` when the request needs write access). The digest, attempt identity, account, host, repository, branch and base revision must match the request exactly, and `head_rev` must equal `base_sha`. `ai_workspace_cleanup.py provision-task` produces it.
- **Checkpoint receipt** (`rootedops.checkpoint_receipt`, produced by #212 inventory or the worker's publication step): `repository`, `branch`, `commit_sha`, `remote`, `remote_verified_rev`, the four clean-state counts, `workspace_id` and `verified_at`. A checkpoint is verified only when `remote_verified_rev` equals `commit_sha` and every count is zero. An independent `git ls-remote`, when requested, must agree.

Field names reuse the #212 inventory record (`workspace_id`, `head_rev`, `base_rev`, `remote_verified_rev`, `unpublished_commits`, `dirty_count`, `untracked_count`, `stash_count`, `snapshot_digest`), so a #212 inventory of a workspace can be projected into either receipt without translation.

Orchestration never inventories, adopts or removes workspaces. `provision` asks the worker account to provision through the #212 implementation and records the receipt; it does not create the sudo rule that cross-account provisioning uses.

### Phase 3: native discovery, provisioning and model selection

Facts below were read from the deployed Omnigent 0.24.0 source (commit 0814a5599d516862ab6e1bfd5e5c09a31f76c559); file references are relative to the installed `omnigent` package.

- **Read-only discovery.** Omnigent has no read-only credential scope: path-scoped tokens (`server/auth.py`) reach `/v1/{agents,hosts,sessions,runners,...}` with every method, and only the device authorization grant yields an operator-approved token that sees the operator's hosts and sessions. `ai_worker_omnigent_client.py` therefore enforces read-only itself (GET to a fixed allowlist), takes the token from a private file and refuses Omnigent's own stores. Projects are read through `/v1/sessions/projects`, the scoped equivalent of `/v1/projects`. Hosts carry no Linux account, so execution identity remains a reviewed policy binding that discovery checks against the registered host ID and name.
- **Reconciliation listing.** `GET /v1/sessions` has no label filter and list items omit `pending_elicitations` and `last_task_error`, so the client pages the complete list and reads each RootedOps-labelled session. An incomplete listing is `None`, never partial, because reconciliation reads absence as "not dispatched".
- **Workspace provisioning.** Integration review found that the #212 provisioner started task worktrees at the branch tip rather than the exact base, could not emit this receipt and, on handoff, would have recreated the task branch from `main` instead of the checkpoint. `provision-task` now starts at the exact published SHA, resumes only an unmoved checkpoint branch, confirms the account and runner host, verifies repository authorization and holds a per-account lock.
- **Model selection.** Session create accepts `model_override` and both OpenCode (per-session `opencode.json`) and Antigravity (`--model`) apply it at launch, so no prompt is needed to select a model. What is missing upstream is verification: `GET /v1/hosts/{id}/harnesses/{h}/model-options` supports only codex, claude, pi and devin (`host/connect.py`), OpenCode's catalog exists only after its per-session server starts, OpenCode drops a model ID without a `provider/` prefix (`harnesses/opencode_native/provider.py`), and Antigravity reports its model only after a turn and has no `model_change` handler (`runner/app.py`). RootedOps therefore launches with no `initial_items`, verifies the effective model per harness and releases the task prompt once. Antigravity needs explicit operator acceptance of first-turn verification. The context limit comes from RootedOps inventory because Omnigent's pre-turn `context_window` is a default estimate.
- **Shared local resources.** A physical inference resource used by several accounts (the Dell) is a `shared_resources` entry: one health observation, one reservation pool sized by `max_concurrent_sessions`, and reviewed per-capability qualifications that health never overrides.
- **Web submission.** Omnigent has no session-creation policy phase and extensions cannot add server routes or write sessions, so RootedOps cannot gate the native new-chat form. Each workflow step is an idempotent CLI command that an operator-facing Omnigent agent (or a gadget action) runs, with no separate dashboard.

Upstream requests that would remove RootedOps-side workarounds: pre-launch model catalogs for `opencode-native` and `antigravity-native` in `HostConnection._handle_model_options`, an antigravity `model_change` handler, reporting the launched model before the first turn, a read-only token scope, a label filter on `GET /v1/sessions`, and an idempotency key on session create.

### Interrupted-task recovery

`scripts/ai_task_recovery.py` is the producer of the checkpoint receipt that the handoff gate demands after an attempt ends. It does not add a second lifecycle. It records the failure, checkpoint, uncertain effects and handoff through the existing functions, and it adds one table, `recoveries`, created on demand with `CREATE TABLE IF NOT EXISTS`, so the schema version is unchanged. A partial unique index allows one in-progress recovery per task, and the recovery ID (task, attempt, workspace state digest) makes repeats idempotent. Preservation never modifies the original worktree or index: the snapshot commit is built from a temporary index and chained onto any earlier recovery snapshot, so publication is always a fast-forward. Quiescence combines native session state, a `/proc` scan of the owning account and two agreeing inventories. An unknown session state needs explicit operator attestation. Sensitive-looking files are withheld from Git, and their presence keeps the checkpoint unverified until acknowledged. Recovery runs as the owning account; cross-account access remains a worker-side invocation.

## Consequences

Task state survives conversations, workers and restarts, and concurrent tasks cannot oversubscribe one pool. Handoff is deliberately conservative: a lost workspace with unknown state blocks replacement until it is inventoried, and an uncertain external effect waits for an operator. Workspaces are provisioned only after approval, as the worker account, and nothing is reset or removed. Nothing here launches a session, sends a prompt, alters permissions or activates paid resources. Enabling dispatch is a later, separately reviewed change.

## Model-independent context package (assessment, not implemented)

A reasoning model, local or subscribed, should be able to reconstruct project state without private conversation history. The inputs already exist: GitHub issues and pull requests, `docs/` specifications and decisions, source at a named revision, acceptance records, orchestration task events and handoffs, worker observations, and rollout receipts.

- **Shape.** A generated, read-only directory per question: a manifest listing each item with its source, repository, revision or issue number, retrieval time and SHA-256, plus the items. A model cites manifest ids, so a claim can be checked against its source.
- **Selection.** Start from the task's repository and issue, follow explicit references (linked issues, paths named in them, the decision index), then add the newest handoff and acceptance records. Mark superseded items as such; do not silently drop them. Keep the package within the model's effective context, which is 16K–32K for local agent sessions today, so retrieval must be selective.
- **Excluded by construction.** Only an allowlist of sources is read. No credentials, `.env`, private configuration, login state, conversation transcripts unrelated to the task, or repositories outside the task's authorized project.
- **Authority.** A model may recommend and may submit a structured dispatch request through `ai_worker_orchestration.py`, which applies the same eligibility and billing checks as for a person. It cannot issue authorizations, weaken billing policy, approve a deployment or hold administrative access; those stay with the root issuer and the operator.

Remaining work: the generator and its manifest schema, a GitHub reader with a repository allowlist, a redaction test, and a qualification exercise that uses a generated package instead of a hand-written fixture.
