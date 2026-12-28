# Retiring legacy workspaces and Mac-AI

`scripts/agentworks_retirement.py` finds what exists only in a directory, keeps a verified copy, and moves approved directories aside. It never deletes. It runs on Linux and on macOS (Python 3.9 or newer, Git 2.32 or newer). For routine cleanup of workspaces AgentWorks created, use [the workspace cleanup tool](omnigent.md).

Run it as the account that owns the directories. Its reports name your files: keep them private.

## 1. Collect evidence

Fetch first (`git fetch --all --prune`) in each repository, then, for example:

```bash
python3 scripts/agentworks_retirement.py evidence \
  --reference ~/RootedOps ~/RootedOps-mac-ai-* ~/.local/bin/mac-ai-handoff ~/.local/share/rootedops-mac-ai
```

`--reference` is a clone with a current copy of the published history; use it for anything without a remote. Content counts as published when a commit on a remote holds exactly that file version, so squash-merged and deleted branches are recognised. A resolved merge conflict can still be reported as unpublished; that errs towards keeping it.

For each directory the report gives unpublished files and commits, stashes, dependent worktrees, files that look like secrets (never copied) and whether a process is working there. Include the repository that owns linked worktrees: its local branches, including archive refs, are only judged there.

### Every repository in one account, without changing it

For an account or a Mac with no current checkout. It writes only to a new temporary directory and a private report. Judging against fresh reference clones means nothing has to be fetched inside a workspace. `SHA` is a commit that has the tool.

```bash
umask 077; d=$(mktemp -d)
curl -fsSL "https://raw.githubusercontent.com/RayzorDuff/RootedOps/SHA/scripts/agentworks_retirement.py" -o "$d/retirement.py"
git clone -q https://github.com/RayzorDuff/RootedOps.git "$d/ref"
paths=(); while IFS= read -r -d '' g; do paths+=("${g%/.git}"); done < <(find "$HOME" \( -name node_modules -o -name .cache -o -name Library -o -name .Trash \) -prune -o -name .git -print0 2>/dev/null)
python3 -I "$d/retirement.py" evidence --reference "$d/ref" "${paths[@]}" > "$HOME/agentworks-evidence-$(id -un).json"
```

Add directories that are not repositories to the last command. Add a `--reference` for another project's fresh clone if you have access; without one, its content is judged against that workspace's own remote refs, which errs towards keeping it.

## 2. Preserve

```bash
python3 scripts/agentworks_retirement.py preserve --reference ~/RootedOps --out ~/agentworks-preserved PATH...
```

Each directory with unique content gets a Git bundle of all refs, patches of staged, unstaged and stashed changes, an archive of unpublished files and a checksum manifest. Copy the output to a second disk before going further.

## 3. Plan and retire

```bash
python3 scripts/agentworks_retirement.py plan --github --preservation ~/agentworks-preserved PATH... > plan.json
python3 scripts/agentworks_retirement.py retire --plan plan.json --approve APPROVAL --into ~/agentworks-retired
```

| State | Meaning |
| --- | --- |
| active | a process is working in it |
| retained | holds content neither published nor preserved |
| archived | unique content is preserved and verified |
| published | holds nothing unique |
| completed | published or preserved, and its pull request is merged |

Only the last three can be eligible, and never while a pull request is open, worktrees depend on the directory, secret-like files remain or processes cannot be listed. Read the plan, then give its `approval` value to `retire`. It checks every directory again, skips anything that changed, moves the rest and writes a receipt naming where each went. Moving a directory back undoes it. Issue acceptance is your judgement: check the issue before approving. Delete the retired directory only when you no longer want to go back.

## Decommissioning Mac-AI (#332)

1. Confirm no assignment is running and stop anything started by `mac-ai-handoff`.
2. Collect evidence for every `RootedOps-mac-ai-*` checkout, the base repository that holds the archive refs, `AI-Assignments/mac-ai-gemini`, `~/.local/bin/mac-ai-handoff` and `~/.local/share/rootedops-mac-ai`.
3. Preserve them. `~/.local/share/rootedops-mac-ai` holds gateway configuration and performance evidence that AgentWorks may still use; keep the copy, and move secret-like files to your password manager by hand.
4. Plan, review and retire worktrees first, then the base repository, then the installed executable and data.
5. API keys created for Mac-AI are not touched by any of this. Revoking them is a separate decision.
