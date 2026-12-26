# Omnigent session workspaces

## Context

Production Omnigent v0.24.0 binds a session to whatever directory it is given. A managed free worker reported a directory that did not exist, reused another task's checkout on an outdated revision, and wrote a completion report that overstated what was integrated. Isolation therefore cannot be left to the model or to the project checkout.

Investigation of the pinned release (read-only inspection of the installed package; the production installation was not modified):

- `POST /v1/sessions` and `POST /v1/hosts/{id}/runners` accept an absolute `workspace` on the host. The server validates only that it exists and lies inside the agent's `os_env.cwd` boundary. There is no hook that runs before the harness starts.
- The upstream `git` session option (`base_branch`, `branch_name`, `existing_branch`, `existing_worktree`) is implemented by `omnigent/host/git_worktree.py` with `git worktree add`. A worktree shares the source repository's object store and requires a shared checkout as its source, so it cannot give independent Git metadata or retire the shared project directory. `existing_worktree=True` merely binds a directory that already exists, which is the supported route for our provisioned path.
- `host.clone_repository` clones a URL into a new path but does not pin a revision, create branches, record identity or verify the result.
- Omnigent cannot issue a session-creation-scoped token (existing documented blocker), so server-side enforcement is not available in this increment.

## Decision

Provisioning, verification and lifecycle are a deterministic RootedOps utility, `scripts/ai_session_workspace.py`, run as the worker's own unprivileged account. It is stdlib-only and needs no production changes. A launch is permitted only when the tool's own verification of the actual working directory succeeds.

- An Omnigent project is a repository association and policy (`session-workspaces.json`), not a development directory.
- Each session gets `sessions/<id>/repositories/<Name>/`, an independent clone (`git clone --no-hardlinks` from a pristine bare cache, real origin URL restored, no alternates). The cache is refreshed from the authorized remote on every provisioning, so revision resolution never trusts a stale cache, and failure to reach the remote fails closed.
- Provisioning is staged in a hidden directory and published by one atomic rename. A crash leaves only a `.staging-*` directory that inventory reports and the next attempt removes. Per-session and per-cache `flock`s make creation idempotent and concurrency-safe; the same request returns the existing workspace, a different request for the same id is refused.
- `workspace.json` is sealed with a digest and records session, project, worker account/host/harness/model, requested and resolved revisions, branch and state history.
- Lifecycle: `provisioned → active → interrupted ⇄ recovering → completed → in_review → archived`, with deletion leaving a tombstone. Deletion is a dry run by default. Unpublished commits, uncommitted or untracked files, stashes and unreviewed artifacts block deletion unless a verified archive of exactly the observed state exists or the operator passes a token bound to that observed state. Caches are never removed.
- Recovery works from outside the worker. `recover-export` reads the workspace without modifying it (two matching inventories, process references, explicit attestation if the worker may be live) and writes a manifest-sealed package: commit bundle, staged and unstaged binary patches, explicitly reviewed untracked files, sanitized evidence. Credential-like names or content are never exported, other untracked files are listed as left in the source. `recover-import` provisions a destination workspace independently (its own cache and authorized remote), applies the package and verifies the resulting diff digest. No credentials or native session stores cross accounts; the operator transfers the package.

## Limits

- Workspace isolation is not operating-system isolation. Sessions on one Linux account can read and modify each other's directories; the tool detects and refuses wrong directories, it cannot prevent a hostile process from leaving them.
- Verification relies on the operator or launcher supplying the live working directory (`--pid`, `--session-json` or `--cwd`). Until Omnigent offers a pre-launch hook or a scoped token, the browser itself does not enforce it.
- Recovery is limited to what the workspace and previously captured packages hold. An unreachable host yields nothing new.
- "Published" is judged from `origin` remote-tracking refs unless `--verify-remote` fetches first.

## Not yet implemented (continuation)

Workstream E qualification (installed/authenticated/configured/available/quota/execution-qualified states, Codex/Antigravity/Gemini/OpenCode/Groq evidence), Workstream F server-side enforcement of host, harness and model with UI-01 to UI-05, browser presentation, integration with PR #295 publication handoff and the orchestration store, and the existing-session migration are not part of this increment. See [the operator procedure](../../operations/omnigent.md#session-workspaces).
