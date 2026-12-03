# Optional native Codex tooling — repository and native acceptance

PR #174 is a separate optional host tool, not a recovery/production dependency.
It incorporates main `ab8faff516b95bde8c3dc67daf35d0a96e0d1777` without rerunning
bootstrap, installing anything on Test3, changing recovery guests or #178 work.
The PR remains draft until its remaining interactive gate is reviewed.

## Reviewed runtime and package

Select **Node 24.23.0 / npm 11.21.3**, the latest published Node24 release inspected
on December 3, 2026. Node24 is supported Maintenance LTS through April 30, 2028;
Node18 and Node20 are upstream EOL. This replaces reliance on Ubuntu Noble's
Node18 package without changing the system Node installation or adding a
third-party apt repository. Runtime hashes for official Linux x64/arm64 archives
are fixed in `tools/native-codex/runtime.json`, checked against Node's published
signed SHASUMS. Keep the pin maintained through reviewed security updates; the
installer refuses execution after the recorded support end.

Retain **Codex 0.172.0**, already verified by native Test3 execution. The published
package declares Node >=16, so Node24 satisfies its engine requirement. Inspecting
the official npm entrypoint confirms it forwards CLI arguments to the native
binary; the installer adds no agent/sandbox/approval flags. Pin the complete npm
lockfile, including platform-package SHA512 integrity. `npm ci --ignore-scripts`
uses that lock as the non-root operator; the native CLI's exact version and
normal help/options are exercised by fresh-user CI. A newer published Codex
version is not automatically adopted. No unreviewed config migration is performed.

Primary sources reviewed:

- [Node24.23.0 release and signed SHASUMS](https://nodejs.org/en/blog/release/v24.23.0)
- [Node release index](https://nodejs.org/dist/index.json) and [support schedule](https://github.com/nodejs/Release/blob/main/schedule.json)
- [Official Codex0.172.0 package metadata](https://registry.npmjs.org/@openai/codex/0.172.0) and [release source](https://github.com/openai/codex/tree/rust-v0.172.0)

## Installation contract and failure handling

`linode_bootstrap.sh DEPLOYMENT --with-codex` sources the host-only installer
helpers explicitly. Without the flag its base package and configuration flow is
retained. Offline guest seed/recovery procedures do not invoke optional tooling.
Root performs apt prerequisites/tmux, with DPkg lock timeout and bounded retry of
apt index-lock acquisition only. No lock file is deleted; a failed repository,
checksum, package installation or version check is not swallowed.

The operator's own HOME and UID own the Node/npm/Codex prefix. Installation is
serialized by an owner-only flock; downloads/staging/logs stay user-local. Official
Node archives are checksum-verified before extraction, npm package versions and
integrities are locked, and all three versions are checked before switching a
managed current link. Existing installations and failed staging/logs are retained.
Repeated installation validates source pins and versions, without re-downloading
or duplicating PATH blocks. Unmanaged `$HOME/.local/bin/node`, npm or codex are
refused and preserved; review migration separately rather than overwriting them.

Bash `.profile`/`.bashrc` and existing `.bash_profile`/`.bash_login` receive one
managed PATH block. Existing settings are preserved, symlinked profiles refused.
No `~/.codex/auth.json`, config.toml, credentials, sudoers, approval policy or
sandbox settings are created/overwritten. Login and GitHub write authentication
remain separate operator actions. Never publish the private installation log.

## Linux CI coverage and limits

`Native Codex operator tooling` has synthetic regression and actual fresh-user
jobs on Ubuntu24.04. The fresh job copies only public installer/pin files to a
shared fixture (no checkout credentials), creates a disposable non-root account,
installs twice through the real root-to-user path, verifies ownership, exact
versions and fresh-login PATH, checks ordinary sandbox/approval options, and
proves a detached tmux process survives its launching command. It performs no
Codex login or model operation. No full Linode bootstrap, firewall, restored app,
private data or recovery controller is involved.

Synthetic regressions cover root refusal, checksum/version failures, preserved
unmanaged tools, profile/auth preservation, exact lock integrity, installation
idempotence, index-lock retry/timeout/non-lock failure, dpkg lock options and the
actual default-vs-opt-in bootstrap branch. Shell/Python/release checks and existing
Fresh host/orchestration CI preserve recovery behavior. ARM64 artifacts are
pinned/reviewed; the actual fresh-user CI installation is Linux x64 only.

A complete full-host interactive suffix/bootstrap flow is not claimed by the
installer-only CI. Validate it when provisioning a separately approved new host,
not by rerunning bootstrap on an accepted restored machine.

## Actual native evidence retained

The published December1 Test3 checkpoint records Node18.19.1, npm9.2.0, Codex
0.172.0 and tmux3.4. A separate operator-owned prefix was installed twice and
CLI version execution worked in a detached tmux session. The native workflow
subsequently completed independent C/B recovery, scoped applications and the
synthetic two-guest orchestration trial. These establish that native execution
replaced the inaccessible console for that rehearsal; they are not evidence for
this newly maintained runtime installation path.

An earlier resumed Codex conversation repeatedly asked for approvals despite
operator-selected Full Access/never settings. A fresh December1 conversation
executed routine commands, authorized noninteractive sudo and the offline QGA
validator without repeated prompts. A recursive cleanup operation was rejected.
Do not infer its cause, future behavior, or authorization to bypass those controls.
The new installer preserves defaults and existing policy; it does not encode the
historical Full Access/never selections.

Source: [published final Test3 readiness record](https://github.com/RayzorDuff/RootedOps/blob/5465919d5cb3fbbacbe076f83f33cde234880843/doc/test3-merge-readiness-2026-11-30.md)
and the retained native tooling section of `doc/fresh-host-recovery.md`. No private
native log or browser/credential evidence was accessed during this review.

## Small remaining operator procedure

Use an **already approved disposable Ubuntu24.04 host/account**, not production
or Test3. No new paid resource is requested. Do not run full Linode bootstrap.
Use a new account/prefix if existing local tools are unmanaged; preserve them.

```bash
# As the intended non-root operator, in the reviewed checkout:
sudo bash scripts/install-native-codex.sh
# Open a fresh login shell before creating a new, separate tmux socket.
exec bash -l
command -v node npm codex
node --version
npm --version
codex --version
# Repeat to verify the already-installed receipt and unchanged prefix:
sudo bash scripts/install-native-codex.sh
codex login
codex login status
# A separate socket avoids altering any existing terminal/controller session.
tmux -L rootedops-tooling-acceptance new -s operator-proof
codex
```

Authenticate interactively; never copy tokens into a script, repository or
report. Start a **new** Codex conversation with normal sandbox/approval policy.
Use only a temporary synthetic directory and harmless read-only commands to
confirm the fresh session is usable. Detach (Ctrl-b d), disconnect/reconnect and
reattach using `tmux -L rootedops-tooling-acceptance attach -t operator-proof`.
Check process identity/session continuity and command exit status. If a permitted
privileged diagnostic is necessary, use existing authorization/normal approvals;
a missing noninteractive sudo grant is a genuine prerequisite, not permission to
change sudoers or disable controls. Record unexpected repeated approval requests
or denials accurately; do not retry with weaker flags.

Publish only reviewed version/UID/prefix booleans, exact source revision, login
success, session-continuity and approval observations. Native authentication,
actual SSH-disconnect persistence, fresh-session permission behavior on the new
runtime and optional ARM64 execution remain unverified until this procedure is
performed. CI's tmux/background test does not establish them.

## Merge readiness and rollback

#167 implementation may merge first independently; #174 stays draft until the
interactive operator gate is accepted. Main recovery/backup/orchestration tests
and the opt-in flag default are preserved. #175 and #98 closure assessments do
not depend on Codex tooling; #160 stays open through supervised grouped adoption.

For tooling rollback, preserve logs and the prior versioned bundle. Restore a
reviewed prior managed `current` link only after all relevant native sessions are
stopped; never redirect binaries beneath a running controller/agent. Remove only
managed wrappers/profile blocks in a separate reviewed operation. Do not remove
credentials, previous unmanaged tools or recovery evidence. Source rollback does
not downgrade the system Node because that runtime is never changed here.
