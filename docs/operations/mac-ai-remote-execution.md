# Mac AI remote execution qualification

Remote Codex execution requires a dedicated configured Linux profile, strict host key verification, a verified account identity and exact CLI version, explicit disclosure and allowance authorization, scoped workspace export, the agent's own supported sandbox mode, and server side supervision. The supervisor owns a fresh process group, enforces the requested deadline, sends TERM and then KILL to that group, stores bounded NDJSON and stderr logs under the private run state, and never signals a PID read from an agent-writable file. Remote workspaces and logs remain in place for operator reconciliation after success, failure, timeout, cancellation or retrieval errors.

Workspace and log retrieval have fixed binary size and member-count limits. Tar input is completely checked for absolute/traversal paths, duplicate entries, links, special files, incomplete data and size limits before any extraction occurs. Retrieval or validation failure makes the run unsuccessful. Independent validation runs in Bubblewrap with a read-only root, the returned workspace as its only writable project tree, temporary home and temp directories, and no network namespace access. Missing or unusable Bubblewrap fails closed.

Antigravity remote execution is disabled until its CLI documents a supported exact per-run trust and sandbox mechanism. The native CLI can return exit code zero after denying commands and returning no response, so native receipts now fail on denied actions and empty successful responses. Global trust and broad permission switches are not an accepted workaround.

## Linode host prerequisite setup

Fresh Ubuntu 24.04 provisioning calls:

```sh
sudo python3 scripts/linode_ai_sandbox.py reconcile
```

The same command is the idempotent existing-host reconciliation path. It installs the Ubuntu `bubblewrap` and `apparmor-profiles` packages, takes the profile only from `/usr/share/apparmor/extra-profiles/bwrap-userns-restrict`, and installs it at `/etc/apparmor.d/bwrap-userns-restrict` only if absent. Existing differing files, symlinks, or conflicting profile definitions stop the operation without replacement. The host's `kernel.apparmor_restrict_unprivileged_userns` must already be `1`; reconciliation never changes it. Both `bwrap` and `unpriv_bwrap` must be loaded.

Qualification invokes the minimal isolated Bubblewrap probe separately under `ai-edanks`, `ai-dank` and `ai-rooted`. It writes package versions, source/destination and profile SHA-256, loaded profile names, sysctl state and each account result to `/var/lib/rootedops/mac-ai/linux-sandbox-qualification.json` with mode 0600. This qualifies Linux prerequisites only; native Codex and Antigravity sandbox acceptance is separate.

After a host rebuild or disaster recovery, run the same reconciliation before qualifying or restoring native AI execution. Do not disable AppArmor's global unprivileged user-namespace restriction or reboot to make the probe pass. Preserve and resolve profile conflicts explicitly.

The operator's verified production evidence is in [issue #191](https://github.com/RayzorDuff/RootedOps/issues/191#issuecomment-7445834406).

## Native Codex acceptance

Run these from the reviewed development checkout after the operator has selected the intended profile. They use the explicit configured remote identity and do not touch a production checkout. The second command creates a disposable workspace, asks Codex for one text response and one small file edit, then validates the edit in the independent networkless Bubblewrap workspace.

```sh
python3 scripts/mac_ai_handoff.py doctor \
  --provider openai-chatgpt \
  --beneficiary rooted-psyche \
  --auth-profile rooted \
  --json

ACCEPTANCE_ROOT="$(mktemp -d)"
mkdir -m 700 "$ACCEPTANCE_ROOT/RootedOps"
printf 'Write the exact marker into created.txt.\n' > "$ACCEPTANCE_ROOT/RootedOps/probe.txt"
chmod 600 "$ACCEPTANCE_ROOT/RootedOps/probe.txt"
git -C "$ACCEPTANCE_ROOT/RootedOps" init -q
git -C "$ACCEPTANCE_ROOT/RootedOps" add probe.txt
git -C "$ACCEPTANCE_ROOT/RootedOps" -c user.name=RootedOps -c user.email=operator@example.invalid commit -qm 'Create disposable acceptance fixture'
python3 scripts/mac_ai_handoff.py run RootedOps \
  --workspace "$ACCEPTANCE_ROOT" \
  --provider openai-chatgpt \
  --beneficiary rooted-psyche \
  --auth-profile rooted \
  --scope probe.txt \
  --approve-disclosure \
  --allow-unknown-allowance \
  --authorization-mode workspace-write \
  --allow-tools \
  --validate "python3 -c \"from pathlib import Path; assert Path('created.txt').read_text() == 'remote-codex-ok'\"" \
  --timeout 180 \
  --prompt 'Read probe.txt, return the marker as text, and create created.txt containing exactly remote-codex-ok. Make no other changes.' \
  --json
```

Review the receipt for `lifecycle_state: completed`, `exit_code: 0`, one changed file (`created.txt`), a successful independent validation, and recovered remote log paths. A validation, timeout, cancellation or retrieval failure must remain failed and retain the remote run for review. This native execution acceptance is separate from the Linux prerequisite receipt and requires the operator's explicit allowance authorization; no fallback provider is used.
