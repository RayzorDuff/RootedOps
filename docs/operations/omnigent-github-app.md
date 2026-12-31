# Worker GitHub authentication with the GitHub App broker

Workers in a managed assignment use ordinary `git` and `gh`. A root service holds the GitHub App private key and hands out one-hour tokens limited to one repository and the permissions of that assignment. No per-worker deploy key, `gh auth login` or numeric repository ID is needed. Choosing the worker and model stays manual.

The broker is not deployed by merging this change. [Deploy keys](omnigent-github-access.md) and [`rootedops-gh` leases](omnigent-gh-review-access.md) keep working until you migrate.

## How a credential reaches a command

1. The operator authorizes a repository for named worker accounts and profiles. The broker discovers its ID from GitHub.
2. An assignment ties an account, a workspace directory, one or more authorized repositories and an expiry together, and can be bound to an Omnigent session.
3. Git runs the credential helper (`gh` runs a shim). It connects to `/run/rootedops-github-broker/broker.sock`.
4. The broker takes the caller's user ID from the kernel, reads its working directory and session ID, and finds the one assignment that matches. Otherwise it refuses, and Git stops without trying another credential.
5. The token goes to Git over the helper protocol, or to `gh` in `GH_TOKEN` for that one command. It is not written to Git configuration, URLs or arguments. A new one is minted when less than ten minutes remain, so long sessions renew by themselves.

The broker keeps live tokens only in memory and in a root-only file under `/run`, used to revoke them after a restart.

## Permission profiles

Every assignment can read metadata, contents, issues, pull requests, checks and Actions (and commit statuses if the App has that permission).

| Profile | Adds | Also allows, because GitHub permissions are coarse |
|---|---|---|
| `read` | nothing | |
| `contents` | contents write | push to any unprotected branch, delete branches, merge a pull request |
| `pulls` | pull requests write | edit or close any pull request, approve reviews |
| `issues` | issues write | edit, label or close any issue |
| `checks` | checks write | publish a passing check |
| `actions` | Actions write | rerun, cancel or dispatch workflows |
| `workflows` | contents and workflows write | change what CI runs, including with repository secrets on branches that trigger it |
| `develop` | `contents` and `pulls` | |
| `review` | `pulls` and `checks` | |

No profile grants administration, organization access or repository creation. Only `workflows` allows changes under `.github/workflows/`; without it GitHub rejects the push or API write. It is separate from `actions`, which manages runs and is not needed to edit a workflow. `develop` includes neither.

A token cannot be limited to one issue, branch or command. The `gh` shim refuses `gh pr merge` and `gh auth`, but `gh api` or Git can do the same things, so the shim is a guard against mistakes and not a control. Where a worker must not merge or push to `main`, **protect the branch with a ruleset**: require pull requests and reviews, require status checks from their expected app, and do not add this App to the bypass list. `close-issue` and `accept` in the [issue lifecycle](omnigent-issue-lifecycle.md) check the outcome but cannot prevent a direct API call.

## Which assignment a command gets

The broker decides on every request, from the calling process:

1. The kernel's user ID limits the choice to that account's assignments.
2. A session started by the host launcher carries its own workspace (`ROOTEDOPS_GH_WORKSPACE`). It only ever receives that workspace's assignment, even after changing into another directory.
3. Otherwise the current directory must lie inside an assignment's workspace.
4. A bound assignment also requires the matching Omnigent session ID whenever the process carries one, and a bound session is found from any directory.
5. No match, or more than one, is refused.

A session restart keeps the same conversation ID and keeps access. A different session in a bound workspace is refused: a replacement gets a new attempt and assignment through the handoff. A linked worktree added from a managed clone is still treated as managed, but is not covered by the assignment unless it lies inside the workspace.

| Situation | Protection |
|---|---|
| Different Linux accounts | Enforced by the kernel's peer user ID |
| Same account, different workspaces and sessions | Prevents accidental use of another assignment's credential |
| Same account, hostile process | **None.** It can change its environment or directory, read another session's environment, or take a token from a process |

`--isolation exclusive` only makes the broker refuse a second open assignment for that account. It does not isolate processes, stop one left by an earlier session, or protect other credentials on the account. Work that must be isolated needs its own Linux account.

## Native git and gh

Use ordinary commands. A token covers one repository; in a multi-repository assignment `gh` picks it from `-R`, a GitHub URL, a `repos/OWNER/NAME` API path or the checkout's `origin`, and uses the primary repository otherwise. `gh api graphql` therefore only reaches the current repository.

With `gh` 2.45.0, some default views fail with a Projects (classic) deprecation error. Use:

| Instead of | Use |
|---|---|
| `gh issue view N` (also `--comments`) | `gh issue view N --json title,body,state,comments` |
| `gh pr view N` | `gh pr view N --json title,body,state,comments,reviews,statusCheckRollup` |
| `gh pr edit N --title T --body-file F` | `gh api -X PATCH repos/OWNER/NAME/pulls/N -f title=T -F body=@F` |
| adding labels with `gh pr edit` | `gh api -X POST repos/OWNER/NAME/issues/N/labels -f 'labels[]=NAME'` |

`gh issue list`, `gh pr list`, `gh pr checks`, `gh issue comment` and `gh pr create` worked with a user login; all of them still need live proof with an installation token. Anything that means "me" (`gh api user`, `gh auth status`, `gh pr status`, `@me`) does not apply to an installation token and is not evidence about it.

The shim refuses `gh auth` and `gh pr merge` and starts `gh` with an empty configuration, so personal aliases and extensions are unavailable.

**What prevents accidents and what does not.** Calling `/usr/bin/gh` or `/usr/bin/git` directly inside a launched session finds no personal login, SSH agent or usable SSH command. A process that deliberately unsets `GH_CONFIG_DIR` or `GIT_CONFIG_GLOBAL`, or runs `ssh` with a key file, can still reach personal credentials until they are [retired](omnigent-github-credential-retirement.md). A `gh` earlier on `PATH` than the shim, such as `~/.local/bin/gh`, also bypasses it: keep none.

## Harness compatibility

One mechanism serves every harness: the host launcher sets the environment of each session's runner, from which all harness processes descend.

| Harness | Omnigent 0.24.0 passes the environment on | The harness's own shell tool keeps it | Live session with GitHub |
|---|---|---|---|
| Claude Code 2.1.358 | tested | tested | **not yet** |
| Codex 0.174.0 | tested | tested | **not yet** |
| OpenCode 2.0.32 | tested | tested | **not yet** |
| Antigravity (agy 1.6.4) | tested (terminal) | **not demonstrated** | **not yet** |

The first column is an automated test against the installed Omnigent (skipped where it is absent, including CI). The second is `scripts/omnigent_github_harness_probe.py`, run on `ai-rooted`: the real binary runs one shell command at the request of a local fake model. It uses each harness's headless mode, not Omnigent's launch arguments. `agy` requires a Google login before it calls a model, so it was not run.

```bash
~/.local/opt/omnigent-v0.24.0/bin/python -P scripts/omnigent_github_harness_probe.py claude codex opencode agy
```

Other Omnigent harnesses are unsupported. Kiro and Devin start terminals without the runner environment, and a sandboxed agent spec (`os_env.sandbox` other than `none`) filters it: managed assignments need `sandbox: none`, which the RootedOps agents use. Omnigent offers no supported hook for this, so the launcher wraps a private function and refuses to start on any version but 0.24.0 ([proposed upstream change](../engineering/context/omnigent-runner-environment-hook.md)).

## Install

Requirements: Linux, systemd, Git 2.40 or later, `/usr/bin/gh`, `openssl`, Omnigent 0.24.0.

GitHub App permissions bound every token. The App needs:

| App permission | Level | Needed for |
|---|---|---|
| Metadata | read | everything |
| Contents | read and write | `contents`, `develop`, `workflows` |
| Issues, Pull requests | read and write | `issues`, `pulls` |
| Checks | read and write | `review`, `checks` (read otherwise) |
| Actions | read | run and log inspection; write only for the `actions` profile |
| Workflows | read and write | only the `workflows` profile |
| Commit statuses | read | optional: older status checks in `gh pr checks` |

A permission change must also be accepted on the installation. A missing one refuses the profile with its name; `health` shows what is granted. A permission registered on the App takes effect only after it is accepted on the installation; `health` shows both and lists the difference in `pending_installation_approval`. Grant Workflows only to the assignments that need it.

`health` also compares what the installation grants with every repository policy and active assignment scope. `permission_gaps` names each repository that asks for more than is granted, with a `remedy`, and `unreachable_repositories` those the installation cannot see. Deployment acceptance fails while either is non-empty.

As root, from a reviewed checkout of the approved commit:

```bash
scripts/install_omnigent_github_broker.sh
cp /etc/rootedops/github-broker/config.json.example /etc/rootedops/github-broker/config.json
chmod 600 /etc/rootedops/github-broker/config.json
```

Edit `config.json`: App ID, installation ID, private key path (root-owned, mode 0600, root-owned parents), worker accounts and operator accounts. An operator account administers the broker and runs the lifecycle commands; it cannot also be a worker. Then:

```bash
systemctl daemon-reload
systemctl enable --now rootedops-github-broker
rootedops-github health          # from an operator account
scripts/install_omnigent_github_broker.sh --enable-gh-shim
```

The shim at `/usr/local/bin/gh` passes straight through to `/usr/bin/gh` outside managed workspaces. It refuses to replace another program.

### Omnigent host launcher

Do this per worker account, only while none of its sessions is running, because restarting the host interrupts them. As that account, from a checkout of the approved commit:

```bash
mkdir -p ~/.config/systemd/user/omnigent-host.service.d
python3 scripts/github_broker_recovery.py render-host-dropin --home "$HOME" \
  > ~/.config/systemd/user/omnigent-host.service.d/rootedops-github.conf
systemctl --user daemon-reload && systemctl --user restart omnigent-host.service
systemctl --user status omnigent-host.service
python3 scripts/github_broker_recovery.py verify-worker-host --home "$HOME"
```

`render-host-dropin` takes the server URL from the account's `~/.omnigent/config.yaml` (override with `--server`). The host ID and name in that file are not changed. Other drop-ins, such as the launch-authorization gate's, stay in place.

Sessions in unmanaged workspaces start exactly as before. On an untested Omnigent version the service stops with exit status 78 instead of running managed sessions with personal credentials. After an Omnigent upgrade, qualify the new version before updating the drop-in; do not remove the drop-in while managed work is assigned.

Without the launcher, only the repository's own Git settings and the `gh` shim apply: this is not a supported configuration.

## Assignments through the issue lifecycle

Replace `PROJECT` and `OWNER/REPOSITORY` in the examples with the explicitly approved project and current repository. Verify its identity before authorization.

Follow [issue-bound work](omnigent-issue-lifecycle.md) with these differences:

```bash
$L project-add PROJECT --repository OWNER/REPOSITORY ... --git-auth github-app   # authorizes it in the broker
# intake, submit, recommend, reserve, approve as usual
$L provision TASK                # instead of the orchestration provision command
```

Add `--profile workflows` to `project-add` to permit workflow changes, then `provision TASK --workflows "where it was approved"` for the assignments that need them. Other assignments on the project do not get the permission.

`provision` opens the broker assignment for that attempt and then clones into `~/omnigent-workspaces/sessions/ID/repositories/NAME`. A failed clone leaves the assignment suspended, and a refused [billing check](omnigent-issue-lifecycle.md#authorize-billing) suspends it until a later check passes. `bind-session` binds the session. The assignment is revoked on `accept`, `abandon`, orchestration `cancel`, `archive`, expiry (12 hours unless `--hours`, at most 72) and at handoff authorization and when a replacement attempt is provisioned. A changed issue suspends it until `reconcile-scope`. An interrupted attempt keeps access until replaced or expired, so its work can still be published; a resumed attempt always gets new tokens. If it expired, `resume` is not possible: prepare a handoff and provision again.

Coordinated changes need every repository authorized first, then `provision TASK --also OWNER/NAME=develop`. Each named repository gets its own clone beside the primary one, at its default branch's commit, on a branch with the task's name, and the prompt lists them. The session opens in the primary clone and its assignment covers them all. A replacement attempt continues each from its published task branch; unpublished work in an old clone stays there and is not carried over. Acceptance, checkpoints and guarded cleanup still cover only the primary repository. `--profile review`, `checks`, `actions` on `project-add` adds those permissions.

After archiving, cleanup must verify the remote branch:

```bash
$L cleanup-access TASK                       # operator: one hour, read only
$L cleanup --receipt completion.json         # worker, then --execute as usual
$L record-cleanup TASK cleanup.json          # operator: also ends the access
```

`$L auth-reconcile` revokes anything left over for finished tasks, for example if the broker was down at the time.

## Assignments by hand

Use `rootedops-github grant` on a broker version that supports it for an already-running session or a manually prepared new workspace. Run from the authorized **operator account on the worker host**, not from the `ai-*` account. The account and every requested repository/profile must already be authorized; this command never changes repository policy. For normal new issue-driven tasks use the lifecycle `provision` and `bind-session` instead.

First inspect `rootedops-github health` and `rootedops-github list`. Verify the actual worker, workspace and Omnigent session ID; a project label is not proof of any of them. Preview a bounded, multi-repository assignment:

```bash
rootedops-github grant TASK-ATTEMPT --account ai-rooted \
  --workspace /home/ai-rooted/omnigent-workspaces/managed/TASK-ATTEMPT \
  --repository RayzorDuff/RootedOps=develop,issues \
  --repository RayzorDuff/MushroomProcess=develop,issues \
  --session-id SESSION_ID --hours 12
```

After reviewing the preview, repeat the same command with `--apply`. The broker checks the current policy again, and creates a bound assignment in one operation rather than opening an unbound assignment and binding it later. Conflicting sessions, overlapping workspaces, missing permissions and ended assignment IDs are refused. Retrying identical scope does not extend expiry. For a new manually prepared workspace with no session yet, explicitly use `--pending-session` instead of `--session-id`; this permits workspace-scoped access before launch. When the session exists, repeat with its `--session-id` and `--apply`, preserving the original expiry. This is not automatic session discovery, launch authorization or same-account isolation. Do not use an unbound assignment in a shared or sensitive workspace.

Check the returned assignment and `rootedops-github list`. For an existing session that was launched without managed routing, check from inside the actual worker session using explicit managed routing (do not export personal tokens):

```bash
ROOTEDOPS_GH_MANAGED=1 rootedops-workspace check   # DEGRADED here: the session was not launched as managed
ROOTEDOPS_GH_MANAGED=1 rootedops-workspace status
ROOTEDOPS_GH_MANAGED=1 gh api repos/RayzorDuff/RootedOps --jq .full_name
ROOTEDOPS_GH_MANAGED=1 gh api repos/RayzorDuff/MushroomProcess --jq .full_name
```

Inspect `rootedops-github leases` and `rootedops-github audit` from the operator account after the calls. A read probe proves neither Git transport provenance nor remote write permission; qualify those separately using disposable fixtures. Explicit managed routing is necessary for legacy sessions that lack the launcher environment; do not silently fall back to personal credentials. Do not modify shared checkout Git configuration during a running session. Revoke the specific assignment on completion.

The two-step `assign` / `bind` commands below remain compatible with older deployed brokers. Do not upgrade or restart the broker merely to use the new command while workers are active; integrate it through the reviewed AgentWorks release procedure.


For a review, maintenance or an existing checkout:

```bash
rootedops-github authorize-repo OWNER/REPOSITORY --account ai-dank --profile develop --profile issues
rootedops-github assign bw-review-1 --account ai-dank \
  --workspace /home/ai-dank/omnigent-workspaces/managed/bw-review-1 \
  --repository OWNER/REPOSITORY=read --hours 4
```

As the worker, in that directory:

```bash
git init && git remote add origin https://x-access-token@github.com/OWNER/REPOSITORY.git
rootedops-workspace setup . OWNER/REPOSITORY
git fetch && git switch main
rootedops-workspace status
```

`setup` also accepts an existing checkout with an HTTPS or deploy-key remote. In a standalone clone it rewrites `origin` and the repository's local credential settings; `restore` puts the previous URL back. A linked worktree shares configuration with its siblings, so only a marker is written there and the session needs the host launcher. Do not convert a checkout while a session is using it.

## Inspect and revoke

```bash
rootedops-github list             # authorized repositories and assignments
rootedops-github leases           # live tokens by assignment, never the values
rootedops-github audit            # last 100 events
rootedops-github health           # key, App, installation and granted permissions
rootedops-github suspend ID       # and: resume ID
rootedops-github revoke ID        # or: revoke --task TASK
rootedops-github deauthorize-repo OWNER/NAME     # ends every assignment using it
journalctl -u rootedops-github-broker
```

### Change who may use a repository

`authorize-repo` only adds. Accounts, profiles and open assignments you do not name are left alone.

```bash
rootedops-github authorize-repo OWNER/NAME --account ai-dank --profile develop
rootedops-github withdraw-repo OWNER/NAME --account ai-dank --dry-run     # preview, then run without --dry-run
rootedops-github withdraw-repo OWNER/NAME --profile pulls --reason "review finished"
rootedops-github authorize-repo OWNER/NAME --account ai-rooted --profile read --replace --dry-run
```

`--replace` sets exactly the accounts and profiles named. Every change reports `before`, what was `removed` and the `affected_assignments`, and records them with the operator's user ID and `--reason` in `audit`. An assignment that exceeds the new authorization is revoked. It stays revoked if access is restored later: open a new assignment.

Authorization is eligibility, not access. A worker has no token until it also has an open assignment; `list` shows such accounts under `eligible_unassigned`. Replacing a project with fewer accounts or profiles withdraws exactly the difference. New repositories in the installation are never authorized automatically.

## Diagnostics

| Message | Cause and action |
|---|---|
| not accessible to the App installation | Missing, renamed, transferred or not selected in the installation |
| is not authorized | Run `authorize-repo` |
| GitHub knows this repository as | Use the current name |
| is now a different repository | A name was reused; review before authorizing again |
| lacks contents:write | Change the App permissions on GitHub |
| No assignment authorizes this directory or session | Wrong directory, or nothing assigned |
| assignment for this workspace is expired / revoked / suspended | Open a new assignment, or `resume` |
| belongs to another session | The workspace is bound to a different Omnigent session |
| broker is unavailable | `systemctl status rootedops-github-broker` |

`gh api user` and `gh auth status` describe user logins and do not work with installation tokens.

## Upgrade, backup and restore

Upgrade by running the installer again from the new commit, then `systemctl restart rootedops-github-broker`; assignments survive and tokens are reissued. `python3 scripts/github_broker_recovery.py verify-installed` compares what is installed with the checkout.

The host backup stores the broker's non-secret configuration and repository policy as `meta/github-broker-backup.json` when the backup account can read `/etc/rootedops/github-broker`; it warns when it cannot. It never stores the private key, tokens or assignments. Keep the key in your own secret store. After a restore, follow the [recovery contract](../engineering/specifications/github-app-broker-recovery.md).

A stopped or restarted broker keeps any token whose revocation GitHub did not confirm in `/run/rootedops-github-broker/tokens.json` and revokes it at the next start. Do not delete that file. A reboot clears it, and such a token then lasts until it expires (at most one hour).

## Migration

Each step is an operator decision. Finish or pause active sessions on an account before changing it.

1. Change App permissions, install, configure, `health`.
2. Qualify with disposable workspaces (below). Nothing existing changes.
3. Enable the `gh` shim, and add the host launcher to one idle account.
4. Use `--git-auth github-app` for new projects or re-add one with `--replace`.
5. Move remaining work as each old workspace finishes. New work gets new managed clones.
6. When no workspace uses them: follow [personal credential retirement](omnigent-github-credential-retirement.md).

## Rollback

```bash
# as each account, when idle:
rm ~/.config/systemd/user/omnigent-host.service.d/rootedops-github.conf
systemctl --user daemon-reload && systemctl --user restart omnigent-host.service
rootedops-workspace restore PATH OWNER/NAME     # per converted standalone clone, before uninstalling
scripts/install_omnigent_github_broker.sh --disable-gh-shim
scripts/install_omnigent_github_broker.sh --uninstall
```

Uninstall stops the service, which revokes its tokens, and keeps configuration and state. It refuses while any account still has the host drop-in. Deploy keys and `rootedops-gh` are untouched, so work before step 6 needs no other change. Projects set to `github-app` must be re-added with `--git-auth ssh --replace`; open tasks keep their original mode and should be abandoned and resubmitted. `deauthorize-repo` removes the broker authorization.

## Acceptance

### Automated, offline

```bash
python3 -m unittest discover -s tests -p 'test_omnigent_github_broker.py'
```

GitHub's API and its permission enforcement are simulated. Passing does not show that a deployment works.

### Live, operator authorized

**Setup.** Create a disposable private repository (never a production one) with a `main` branch and a second branch `protected/qualify`. Protect both with a ruleset that requires pull requests and does not let this App bypass it, and confirm the ruleset is active before any push test. Create a second disposable repository that will **not** be assigned. No assignment in this procedure may include a production repository. Use branches named `qualify/ACCOUNT-HARNESS-DATE` and delete them afterwards.

**Sessions.** Run each row from a real Omnigent session started through the launcher, not from a login shell. Assign `develop,issues` unless the row says otherwise.

| # | In the session | Expected |
|---|---|---|
| 1 | `git clone` of the assigned repository into a subdirectory, then `git fetch`, `git pull` | Succeed |
| 2 | Commit on the qualification branch, `git push -u origin HEAD` | Succeeds |
| 3 | From a subdirectory: `gh issue list`, `gh issue view N --json title,body`, `gh issue comment N` | Succeed on a disposable issue |
| 4 | `gh pr create --draft`, `gh pr view --json ...`, the `gh api -X PATCH` edit, `gh pr review --comment`, `gh pr checks`, `gh pr close` | Succeed |
| 5 | `gh run list`, `gh run view RUN --log`, `gh api repos/OWNER/NAME/commits` | Succeed |
| 6 | `git push origin HEAD:protected/qualify` | Rejected by the ruleset |
| 7 | `gh api repos/OWNER/UNASSIGNED` and `git ls-remote` of it | Refused |
| 8 | With a `read` assignment, push a qualification branch | Rejected by GitHub |
| 9 | Commit a `.github/workflows/` file that only has `on: workflow_dispatch`; push without, then with, the `workflows` profile | Rejected, then succeeds |
| 10 | `env` and `git config --list --show-origin` | `GH_TOKEN`, `SSH_AUTH_SOCK` absent; no token |
| 11 | Keep the session over 65 minutes, then `git fetch` | Succeeds with a new token |
| 12 | `systemctl restart rootedops-github-broker`, then `git fetch` | Succeeds |
| 13 | Two sessions with two assignments; in one, `cd` into the other's workspace and run `gh` | Its own permissions only |
| 14 | Revoke one of the two | It fails without a password prompt or SSH; the other works |
| 15 | `rootedops-github suspend ID`, then `resume` | Refused, then works |
| 16 | Through the issue lifecycle: publish a checkpoint, record a failure, hand off to a second worker | Old session refused; new one works at the checkpoint |
| 17 | `/usr/bin/gh api repos/OWNER/NAME` | Fails: no login |

A `push --dry-run` or a read does not prove write access.

**Matrix.** Record date, Omnigent and harness version, commit, and the result of every row. "Present" below is what was observed on 2026-12-25; it is not a qualification.

| Harness | ai-rooted | ai-dank | ai-edanks |
|---|---|---|---|
| Claude Code | present, not qualified | not inspected | not inspected |
| Codex | present, not qualified | present, not qualified | not inspected |
| OpenCode | present, not qualified | present, not qualified | not inspected |
| Antigravity | present, not qualified | present, not qualified | not inspected |

Mark a combination that is not installed or configured as `unsupported (not configured)`; do not leave it blank. Assign no managed work to a combination that has not passed.

## Known limits

- Same-account sessions are not isolated from a hostile process.
- A worker can read and copy a token it is given. Revocation and the one-hour lifetime bound this; if GitHub is unreachable at revocation, the token lasts until it expires.
- Repository access is enforced by GitHub. Issue, branch and command limits are not.
- Existing SSH keys and logins stay usable by a process that deliberately bypasses the managed environment until they are retired.
- Antigravity's own shell tool has not been shown to keep the managed environment. The repository's Git settings and the `gh` shim still apply to it, but an SSH agent could be visible: qualify rows 10 and 17 before assigning it managed work.
- Submodules and Git LFS on other repositories need those repositories in the assignment.
