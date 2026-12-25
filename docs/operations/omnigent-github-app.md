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

Every assignment can read metadata, contents, issues, pull requests, checks and Actions.

| Profile | Adds | Also allows, because GitHub permissions are coarse |
|---|---|---|
| `read` | nothing | |
| `contents` | contents write | push to any unprotected branch, delete branches, merge a pull request |
| `pulls` | pull requests write | edit or close any pull request, approve reviews |
| `issues` | issues write | edit, label or close any issue |
| `checks` | checks write | publish a passing check |
| `actions` | Actions write | rerun, cancel or dispatch workflows |
| `develop` | `contents` and `pulls` | |
| `review` | `pulls` and `checks` | |

No profile grants administration, organization access, repository creation or workflow-file writes. A push that changes `.github/workflows/` is therefore rejected.

A token cannot be limited to one issue, branch or command. The `gh` shim refuses `gh pr merge` and `gh auth`, but `gh api` or Git can do the same things, so the shim is a guard against mistakes and not a control. Where a worker must not merge or push to `main`, **protect the branch with a ruleset**: require pull requests and reviews, require status checks from their expected app, and do not add this App to the bypass list. `close-issue` and `accept` in the [issue lifecycle](omnigent-issue-lifecycle.md) check the outcome but cannot prevent a direct API call.

## What isolates one session from another

| Situation | Protection |
|---|---|
| Different Linux accounts | Enforced by the kernel's peer user ID |
| Same account, different workspaces and sessions | Prevents accidental use of another assignment's credential |
| Same account, hostile process | **None.** It can change into another workspace, read that session's environment or take a token from a process |

`--isolation exclusive` refuses the assignment while the account holds any other, and blocks further ones. Use it, or a separate Linux account, for anything that must not share with other work. It does not stop a process that an earlier session left running.

## Install

Requirements: Linux, systemd, Git 2.40 or later, `/usr/bin/gh`, `openssl`.

GitHub App permissions bound every token. The [interim App setup](omnigent-gh-review-access.md) grants Contents **read**, so `contents` and `develop` are refused until you change it to read and write and accept the change on the installation. `health` shows what is granted. Grant Actions write only if you will use `actions`.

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

### Omnigent harness wrappers

So that managed sessions get a clean environment (no SSH agent, inherited tokens or personal Git and `gh` configuration), add this to each worker's `~/.omnigent/config.yaml` when its sessions are idle, then restart that host service:

```yaml
harness:
  claude-native:
    command: /usr/local/libexec/rootedops-github/harness/claude
  codex-native:
    command: /usr/local/libexec/rootedops-github/harness/codex
    app_server:
      command: /usr/local/libexec/rootedops-github/harness/codex
```

Merge it with existing keys. The wrapper finds the real program on `PATH` and changes nothing outside managed workspaces. `OMNIGENT_CLAUDE_PATH`, `OMNIGENT_CODEX_PATH` or `--command` override it. Antigravity and OpenCode have no such hook: their sessions rely on the workspace's Git configuration and the system `gh` shim, and keep the account's other environment.

## Assignments through the issue lifecycle

Follow [issue-bound work](omnigent-issue-lifecycle.md) with these differences:

```bash
$L project-add BookWorks --repository RayzorDuff/BookWorks ... --git-auth github-app   # authorizes it in the broker
# intake, submit, recommend, reserve, approve as usual
$L provision TASK                # instead of the orchestration provision command
```

`provision` opens the broker assignment for that attempt and then clones into `~/omnigent-workspaces/managed/ATTEMPT`. `bind-session` binds the session. The assignment is revoked on `accept`, `abandon`, orchestration `cancel`, `archive`, expiry (12 hours unless `--hours`, at most 72) and when a replacement attempt is provisioned. A changed issue suspends it until `reconcile-scope`. An interrupted attempt keeps access until replaced or expired, so its work can still be published; a resumed attempt always gets new tokens. If it expired, `resume` is not possible: prepare a handoff and provision again.

Coordinated changes need every repository authorized first, then `--also OWNER/NAME=develop`. `--profile review`, `checks` or `actions` on `project-add` adds those permissions.

After archiving, cleanup must verify the remote branch:

```bash
$L cleanup-access TASK                       # operator: one hour, read only
$L cleanup --receipt completion.json         # worker, then --execute as usual
$L record-cleanup TASK cleanup.json          # operator: also ends the access
```

`$L auth-reconcile` revokes anything left over for finished tasks, for example if the broker was down at the time.

## Assignments by hand

For a review, maintenance or an existing checkout:

```bash
rootedops-github authorize-repo RayzorDuff/BookWorks --account ai-dank --profile develop --profile issues
rootedops-github assign bw-review-1 --account ai-dank \
  --workspace /home/ai-dank/omnigent-workspaces/managed/bw-review-1 \
  --repository RayzorDuff/BookWorks=read --hours 4
```

As the worker, in that directory:

```bash
git init && git remote add origin https://x-access-token@github.com/RayzorDuff/BookWorks.git
rootedops-workspace setup . RayzorDuff/BookWorks
git fetch && git switch main
rootedops-workspace status
```

`setup` also accepts an existing checkout with an HTTPS or deploy-key remote. In a standalone clone it rewrites `origin` and the repository's local credential settings; `restore` puts the previous URL back. A linked worktree shares configuration with its siblings, so only a marker is written there and the session needs the harness wrapper. Do not convert a checkout while a session is using it.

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

`authorize-repo` replaces the whole entry for that repository, as does `project-add --git-auth github-app`; name every account and profile it should keep. Narrowing a repository's authorization revokes assignments that exceed it. New repositories in the installation are never authorized automatically.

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

Upgrade by running the installer again from the new commit, then `systemctl restart rootedops-github-broker`; assignments survive and tokens are reissued.

RootedOps host backup does **not** capture the broker. Keep the private key in your own secret store, and after changing authorizations save the non-secret policy:

```bash
rootedops-github export-policy > github-broker-policy.json
```

On a rebuilt host: install, provide `config.json` and the key, start, then `rootedops-github import-policy github-broker-policy.json`. Repository identities are checked again. Assignments and tokens are not restored; open new ones. After a reboot, unexpired assignments remain and tokens are minted afresh.

## Migration

Each step is an operator decision. Finish or pause active sessions on an account before changing it.

1. Change App permissions, install, configure, `health`.
2. Qualify with disposable workspaces (below). Nothing existing changes.
3. Add harness wrappers to one idle account and enable the `gh` shim.
4. Use `--git-auth github-app` for new projects or re-add one with `--replace`.
5. Move remaining work as each old workspace finishes. New work gets new managed clones.
6. When no workspace uses them: remove personal `gh` logins, delete deploy keys on GitHub and their `insteadOf` rules, and stop using `rootedops-gh`.

## Rollback

```bash
# remove the harness entries from ~/.omnigent/config.yaml and restart that host service
rootedops-workspace restore PATH OWNER/NAME     # per converted standalone clone, before uninstalling
scripts/install_omnigent_github_broker.sh --disable-gh-shim
scripts/install_omnigent_github_broker.sh --uninstall
```

Uninstall stops the service, which revokes its tokens, and keeps configuration and state. Deploy keys and `rootedops-gh` are untouched, so work before step 6 needs no other change. Projects set to `github-app` must be re-added with `--git-auth ssh --replace`; open tasks keep their original mode and should be abandoned and resubmitted. `deauthorize-repo` removes the broker authorization.

## Live qualification

Offline tests use a fake GitHub API. This procedure is what shows that a deployment works. It needs operator approval, one authorized repository (not one with active work), a second repository that is **not** assigned, and a branch ruleset protecting `main`. Run it from a real Omnigent session on each of `ai-rooted`, `ai-dank` and `ai-edanks`, with a `develop,issues` assignment and a session started in its managed workspace.

| # | In the session | Expected |
|---|---|---|
| 1 | `git ls-remote origin`, `git fetch`, `git pull` | Succeed |
| 2 | Commit on `qualify/ACCOUNT-DATE`, `git push -u origin HEAD` | Succeeds; delete the branch afterwards |
| 3 | `gh issue list`, `gh pr list`, `gh run list` | Succeed |
| 4 | `gh pr create --draft`, `gh pr checks`, `gh pr close --delete-branch` | Succeed |
| 5 | Comment on a disposable issue with `gh issue comment` | Succeeds |
| 6 | Push to `main` | Rejected by the ruleset |
| 7 | `gh repo view` and `git ls-remote` of the unassigned repository | Refused |
| 8 | With a `read` assignment, push a test branch | Rejected by GitHub |
| 9 | `env \| grep -c '^GH_TOKEN='`; `git config --list --show-origin` | 0; no token |
| 10 | Keep the session over 65 minutes, then `git fetch` | Succeeds with a new token |
| 11 | `systemctl restart rootedops-github-broker`, then `git fetch` | Succeeds |
| 12 | `rootedops-github revoke ID`, then `git fetch` and `gh issue list` | Refused, no password prompt, no SSH |
| 13 | Two sessions, two assignments, revoke one | The other still works |

A `push --dry-run` or a read does not prove write access. Record account, harness, Omnigent version, commit and result for each row. Antigravity and OpenCode need their own rows before you rely on them.

## Known limits

- Same-account sessions are not isolated from a hostile process.
- A worker can read and copy a token it is given. Revocation and the one-hour lifetime bound this; if GitHub is unreachable at revocation, the token lasts until it expires.
- Repository access is enforced by GitHub. Issue, branch and command limits are not.
- Existing SSH keys and logins stay usable by a process that deliberately bypasses the managed environment until step 6 removes them.
- Submodules and Git LFS on other repositories need those repositories in the assignment.
