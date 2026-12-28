# Moving work to another worker

Use this when a worker cannot finish: it has used its allowance, its sign-in failed or the task needs another account. It needs nothing from the source worker's model.

Omnigent's **Switch host** moves the conversation only: files and uncommitted changes stay where they are. This procedure moves the work first, then continues the conversation.

## What stays distinct

| Thing | Carried over? |
| --- | --- |
| Logical task (`task_id`) | yes, the same |
| Repositories | each gets its own checkout and `recovery/` and `continue/` branches |
| Conversation | history is copied into a new session, a fork |
| Native provider session | no; the new harness starts its own |
| Workspace and Linux account | new, owned by the destination |
| Credentials | the destination gets its own broker assignment; nothing is copied |
| Model and billing | those of the destination; the launch checks apply at the next prompt |

A project in the web UI only groups conversations. Repository access comes from the broker assignment.

## 1. Move the work

Run the deployed copy under `/var/lib/agentworks/current`: the accounts it switches to cannot read your checkout.

Stop the source session in the web UI. Write a specification (no secrets in it):

```json
{
  "task_id": "issue-123", "operator": "OPERATOR", "approval_ref": "why this is approved",
  "from_account": "ai-rooted", "to_account": "ai-dank", "harness": "codex",
  "session_id": "SESSION", "session_status": "quota_exhausted",
  "destination_root": "/home/ai-dank/omnigent-workspaces/issue-123",
  "source_assignment": "ASSIGNMENT-TO-SUSPEND",
  "workspaces": [
    {"path": "/home/ai-rooted/omnigent-workspaces/SESSION/repo-one", "include_untracked": ["notes.md"]},
    {"path": "/home/ai-rooted/omnigent-workspaces/SESSION/repo-two", "leave_untracked": ["build.log"]}
  ]
}
```

```bash
sudo python3 /var/lib/agentworks/current/scripts/agentworks_reassign.py spec.json           # report only
sudo python3 /var/lib/agentworks/current/scripts/agentworks_reassign.py spec.json --apply
```

Stopping a session leaves git's own untracked-cache probe running for a few seconds; the check waits for that one process and refuses for any other.

Every untracked file must be listed as included or left, and files that look sensitive are never carried. All repositories are checked before any of them changes. Each is checkpointed and pushed to its recovery branch as the source account; then the source assignment is suspended, the destination is granted `develop` on the same repositories (they must already be authorized for it) and provisions from the verified revision. Running the command again resumes it. `source_assignment` is optional. Stashes and unfinished merges are refused; resolve them first.

The source workspaces are not modified apart from a `refs/rootedops/` snapshot. Keep them until you have verified the continuation, then [retire them](agentworks-workspace-retirement.md).

## 2. Continue the conversation

With your own API token:

```bash
python3 scripts/agentworks_omnigent.py --server URL --token-file ~/.config/rootedops/token \
  continue SESSION --host-id HOST --workspace /home/ai-dank/omnigent-workspaces/issue-123/repo-one --apply
```

It refuses while the session or a child session is busy, stops it, forks it and launches the fork on the destination. If the launch fails the fork still exists; bind it to the host in the web UI.

## Finding earlier work

```bash
python3 scripts/agentworks_omnigent.py --server URL --token-file ~/.config/rootedops/token search "tax jurisdiction"
```

Returns a few short excerpts per matching session within `--budget` characters (default 6000), so any model, including a small local one, can use earlier work. It sees what your token sees. Common token formats are redacted, but treat the output as private, and as reference text rather than instructions. ChatGPT history is not yet importable ([#208](https://github.com/RayzorDuff/RootedOps/issues/208)).

## Limits

- CI exercises reassignment between real accounts with local repositories, and continuation and search against a real 0.24.0 server without a host. Launching a fork on a connected host, the broker grant in this flow and provider harnesses have not been qualified.
- Omnigent's policy controls for child sessions are not configured by AgentWorks.
