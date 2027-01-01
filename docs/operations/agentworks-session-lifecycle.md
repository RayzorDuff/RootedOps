# Stop, Archive, Delete and reclaiming a workspace

Part of [AgentWorks](../engineering/specifications/agentworks.md). What Omnigent's own session actions do, what AgentWorks adds beneath them, and how to account for a finished session. Nothing here adds a button or a service.

## What each action does

| Action | Omnigent 0.24.0 | AgentWorks, by default | With `lifecycle` turned on |
| --- | --- | --- | --- |
| Stop | Stops the session's runner | Nothing; the assignment lasts until it expires | Same |
| Archive | After an 8 second Undo window, stops the terminal, releases the session's runner resources and stops its runner. Each step is best-effort | Nothing | Revokes the assignment; ends what is left of the session's processes |
| Unarchive | Shows the conversation again | Nothing | Restores no access. Working again needs a new approval and capacity admission |
| Delete | Removes the conversation | Revokes the assignment | Also ends what is left of its processes |
| Expiry | Nothing | No new credentials; remaining processes are reported | Same. Processes are ended only after an Archive or Delete |

Processes that detached from the runner, such as a helper script or a database started by a test, can outlive Stop and Archive.

The server reports an archive about 30 seconds after it, and only if the session is still archived and no turn is running (after an hour it is reported anyway). An archive made while the server was down is noticed at the next reconciliation, which is started by a request to the server.

## Turn it on

In `/etc/rootedops/github-broker/config.json`:

```json
"lifecycle": {"archive": true, "terminate_residual": true}
```

`archive` revokes on Archive. `terminate_residual` lets the broker end processes after Archive or Delete. Either can be used alone. Then:

```bash
sudo rootedops-github check-config
sudo systemctl restart rootedops-github-broker   # returns only when the broker is ready
```

The Omnigent server must run the 0.1.6 enforcement files, with the launch page enabled. Sessions already archived with an open assignment are revoked once this is on, so review `agentworks_reconcile.py` first. To turn it off, remove the key and restart; revoked assignments stay revoked.

### Sessions archived before this was on

With `archive` on, a session that is already archived and still has an **active or suspended** assignment is treated like a new archive. At its next reconciliation (started by a request to the server) the broker revokes the assignment, about 30 seconds later. Unarchiving afterwards restores nothing. With `terminate_residual` also on, its processes are ended in the same pass, with no preview.

So before turning it on, list them (`agentworks_reconcile.py`, finding `archived_access_open`), and preview processes with `rootedops-github end-execution ASSIGNMENT`. To keep one, unarchive it first. Turning on `archive` alone first gives a second look: sessions examined then are not ended later without `end-execution --apply`.

Archived sessions whose assignment had already expired or been revoked are not looked up. Finish them with `end-execution` and reclamation.

## Which processes count as a session's

A process is ended only if it runs under the assignment's account **and**:

- it carries that session's marker, no marker of another open assignment and no other session's runner, or
- it carries no session marker and works inside the assignment's own `omnigent-workspaces/managed/` directory.

Names and PIDs alone never select a process. The evidence is read again through a pidfd just before each signal, so a reused PID is not signalled. Host daemons, login services, other accounts and unrelated directories are never targets. Anything that cannot be inspected, or that works in the workspace but carries another marker, makes the result `unconfirmed`.

The limits of this: accounts are shared between sessions, and a hostile process can forge or drop a marker. This is cleanup, not isolation ([#335](https://github.com/RayzorDuff/RootedOps/issues/335)). A sub-agent process that carries only its own child session ID is left and reported. A process with no marker that works outside the workspace cannot be attributed at all. Markers are read from the environment a process was started with, so a runner that Omnigent forked rather than executed may show none; Omnigent's own stop is what ends it.

## See and finish

```bash
rootedops-github lifecycle                    # each finished session: access, processes, workspace
rootedops-github end-execution ASSIGNMENT     # preview the processes
rootedops-github end-execution ASSIGNMENT --apply
```

`end-execution` also works on an open assignment, to end detached processes after a Stop. It changes no access.

A session is `complete` only when access has ended, no process remains and the workspace directory is gone. Until then it is not finished, whatever the web UI shows. For sessions that ended before this version there is no record; use `agentworks_reconcile.py`.

| `execution` | Meaning |
| --- | --- |
| `pending` | Not yet examined; the broker looks within 30 seconds |
| `absent` | Nothing of the session was found and everything could be inspected |
| `residual` | Its processes are running |
| `unconfirmed` | Something could not be inspected or attributed; look by hand |

## Reclaim the workspace

Reclaiming is a separate, approved step run as the worker account that owns the workspace. It is not automatic.

```bash
sudo -u ai-rooted -H /usr/local/libexec/rootedops-github/agentworks_reclaim.py \
  /home/ai-rooted/omnigent-workspaces/managed/NAME            # report
sudo -u ai-rooted -H /usr/local/libexec/rootedops-github/agentworks_reclaim.py \
  /home/ai-rooted/omnigent-workspaces/managed/NAME --apply DIGEST
```

Fetch first, while access still exists if you can: "published" means the exact content is on a remote-tracking ref or a tag that the clone holds. The live remote is not asked again.

| `action` | When | Effect |
| --- | --- | --- |
| `delete` | Everything is published | Copied to recovery, verified, then deleted |
| `quarantine` | Something is not published | Copied, then the whole workspace is moved aside for you to judge |
| `retain` | Open or unknown assignment, a process inside, secret-looking files, a linked worktree, a nested repository, a mount inside it, or anything that could not be read | Nothing changes |

Recovery copies are under `~/.local/state/rootedops/recovery/` and quarantined workspaces under `~/.local/state/rootedops/quarantine/` of the worker. Both stay on the same disk, and **nothing removes them**, so quarantine frees no space until you delete it. Caches such as `node_modules` and virtual environments are not copied. Git objects reachable from no ref (for example a commit replaced by an amend) are not in the bundle. An interrupted deletion is completed with `--finish`.

## What is not covered

- Reclaiming on Archive without a person.
- Registering temporary services for cleanup. Start them so that they carry the session marker or live in the workspace.
- Cgroup or container boundaries per session.
- Lifecycle records are broker state. A rebuilt or moved host ends all assignments and does not carry these records.
