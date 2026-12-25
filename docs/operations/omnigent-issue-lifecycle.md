# Issue-bound Omnigent work: from request to cleanup

`scripts/ai_issue_lifecycle.py` turns a short request into one bounded task for an approved repository, checks it before the prompt is sent, records acceptance and closes only the assigned issue. You still choose the worker and host, create the Omnigent session in the browser and send the prompt yourself. Nothing is launched, sent, merged or deployed for you.

It builds on [durable task orchestration and workspaces](omnigent.md#durable-task-orchestration-and-handoff), [pinned picker agents](omnigent.md#pinned-picker-agents) and [repository access](omnigent-github-access.md), and uses the same private orchestration database (`--db` or `ROOTEDOPS_ORCHESTRATION_DB`).

## Before you start

- Run the operator commands from the operator account, with `gh` authenticated for the repository. Set `ROOTEDOPS_GH=rootedops-gh` to use a [worker lease](omnigent-gh-review-access.md) instead. Closing an issue needs `issues` write.
- The chosen worker account needs [repository access](omnigent-github-access.md), or use the [GitHub App broker](omnigent-github-app.md) (`--git-auth github-app`), and its own reviewed RootedOps checkout (for `receipt`, `bundle` and `cleanup`).
- The routing policy (`docs/ai/worker-routing-policy.json`) must list the repository under that host's `authorized_repositories`. A new project does not add it. As of this writing only `RayzorDuff/RootedOps` on `ai-rooted` is listed, so BookWorks or any other repository needs a reviewed policy change first.
- Give worker leases no more GitHub write access than the task needs. These checks constrain what this tool does, not what a token a worker holds can do.

```bash
L="python3 scripts/ai_issue_lifecycle.py"
O="python3 scripts/ai_worker_orchestration.py"
```

## 1. Approve a project (once per repository)

Create the project of the same name in Omnigent, then record what it authorizes:

```bash
$L project-add BookWorks --repository RayzorDuff/BookWorks --classification internal --access write \
   --worker-account ai-rooted --allow push_branch --allow open_pr --allow comment_issue --allow close_issue \
   --beneficiary rooted-psyche
$L project-list
```

The repository identity, default branch, visibility and your push permission are read from GitHub. A private repository cannot be classified `public`. Use `--ci none` only for a repository with no checks. Changing an entry needs `--replace`.

## 2. Submit a request

```bash
$L intake --request "Please begin work on BookWorks engine and publication repository decoupling \
tracked under issue 99, specifically implementation tracked under issue 100."
# or explicitly:
$L intake --project BookWorks --issue 100 --parent 99 [--companion 101] [--spec docs/SPEC.md]
```

The request must name one approved project. Issue 100 is the assignment and 99 is context that is never closed. A companion must be a second open issue that references the first, or is referenced by it. Anything unclear stops with `ambiguous_project` or `ambiguous_issue`.

Intake prints the base commit, issue digests and acceptance criteria (the bullets under the issue's `Acceptance` heading, or your `--criterion` values). Read the issues. Their text is untrusted: it cannot grant access, widen scope or authorize writes. Then approve that exact draft:

```bash
$L submit --draft DIGEST --approval "where you approved it" [--expected-minutes 60]
```

A repeated request returns the same task. An issue already held by an open task cannot be assigned again.

## 3. Choose the worker and provision

```bash
$O recommend TASK --hosts-file "$HOSTS" --attested-observation ai-rooted=obs.json
$O reserve TASK --worker WORKER_ID --hosts-file "$HOSTS" --attested-observation ai-rooted=obs.json
$O approve TASK --approval "your reference"
$O provision TASK
$O prepare-dispatch TASK --discover --token-file "$OMNIGENT_TOKEN"
$L preflight TASK
```

A worker account outside the project entry is refused. `preflight` prints the workspace path, branch, base commit, model and the session title to use.

## 4. Open the session, verify it, send the prompt

In the browser, open a session in the project with the matching pinned `ro-*` agent, host and model, with the workspace set to the path from `preflight`. **Type nothing.** Then capture and verify it:

```bash
C="python3 scripts/ai_worker_omnigent_client.py --token-file $OMNIGENT_TOKEN"
$C discover > discovery.json
$C session --session-id SESSION > session.json
$L bind-session TASK --session session.json --discovery discovery.json --agent-dir "$A" --hosts-file "$HOSTS"
$L prompt TASK --session session.json --discovery discovery.json --agent-dir "$A" --hosts-file "$HOSTS"
```

Any difference in host, account, harness, model, workspace or an earlier turn is refused. `prompt` re-reads the issues and releases the bounded prompt once; paste its `message` into the session. If the issue was edited, the task pauses with `scope_changed`: review the text, then `reconcile-scope TASK --scope DIGEST --approval ...` with the digest of what you reviewed (the error lists the current issue digests).

## 5. Record the result and accept it

Capture what is published, as the worker account, before the session ends:

```bash
$L receipt --workspace PATH --repository OWNER/NAME --branch BRANCH > receipt.json
```

Put it in the report with the worker's claims, then record it:

```json
{"final_sha": "…40 characters…", "pull_request": 12,
 "tests": [{"command": "make validate", "result": "passed"}],
 "blockers": [], "remaining": [], "receipt": {}}
```

```bash
$L report TASK report.json     # awaiting_review, or blocked
$L check-pr TASK --pr 12       # before merging: target, head, closing keywords, checks
# review and merge the pull request yourself
$L accept TASK --approval "your review" --criterion ac-1 --criterion ac-2
$L close-issue TASK --issue 100            # shows what it would do
$L close-issue TASK --issue 100 --apply
```

Acceptance requires the merged pull request at the reported commit, a passing check on that exact head, the merge on the default branch, no closing reference to a parent or unrelated issue, unchanged issue text and every criterion named by you. New issue comments must be read and acknowledged with `--reviewed-comments DIGEST`. The worker account cannot accept its own work. A merged `Fixes` keyword may already have closed the issue; `close-issue` then only confirms it.

Review or investigation work that changed nothing has `final_sha` equal to the base commit and no pull request. Accept it with `--evidence "what you checked"`.

### When publication fails

Report the failure under `blockers`; the issue stays open. For **completed, committed** work, the worker account can package it:

```bash
$L bundle --workspace PATH --branch BRANCH --base BASE_SHA --head HEAD_SHA --out NEW_DIRECTORY
```

The package holds a Git bundle, a manifest and `SHA256SUMS`, and is refused if the workspace has uncommitted files or any commit contains credential-like content. Review it before copying it to another account. Checksums detect corruption, not authorship. Interrupted or unfinished work is different: use [task recovery](omnigent.md#recovering-an-interrupted-task). `abandon TASK --reason ...` releases the issues without touching the workspace.

## 6. Archive and clean up

Archive the session in Omnigent. Revoke any lease you issued for it. Then:

```bash
$C session --session-id SESSION > archived.json
$L archive TASK --session archived.json --credentials-withdrawn "how, or none issued" > completion.json
```

The completion receipt is durable and the workspace is still there. On the worker account, after the retention period (14 days for a task worktree):

```bash
$L cleanup --receipt completion.json                 # dry run: status, reasons and plan_id
$L cleanup --receipt completion.json --execute --approve-plan-id PLAN > cleanup.json
$L record-cleanup TASK cleanup.json                  # operator account
```

Cleanup uses the [guarded workspace cleanup](omnigent.md#legacy-adoption-planning-and-guarded-cleanup). A dirty, stashed, untracked, unpublished, in-use or unverifiable workspace is `protected` and stays. Keep the remote task branch until cleanup: without it the workspace cannot be verified and is retained. The same applies to review-only work that pushed no branch. Base clones, conversations, pull requests and logs are never removed.

## Limits

- Omnigent does not run these checks. Typing into a session before `bind-session` bypasses them.
- `bind-session` is your statement that this browser session serves this task; browser sessions carry no dispatch label, so `ai_worker_orchestration.py reconcile` cannot rediscover them and will ask you to resolve them.
- Workspace isolation is not isolation between sessions on one Linux account.
