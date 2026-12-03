# Native acceptance package and execution handoff

Issue #175 / draft PR #176. **Repository preparation only. Do not run these
commands on active Test3.** Native Codex still owns B/C. No Test3 access, guest
creation, systemd execution or recovery operation was performed by this work.

## Recommended workload and cost

Run the **small orchestration workload**, not another full-stack restore, to
accept PR #176's coordination guarantees. It runs the real controller, QGA
transport and production worker ownership/locking/receipt implementation on two
new offline guests. The dedicated fixture worker performs a real SQLite restore
of two synthetic rows and independent readback. It deliberately holds each
restore for 30 seconds, allowing observed controller interruption while its
worker remains alive. Readiness fails once safely, then passes.

The sealed candidate workload is `orchestration-fixture`. All reports and fixture
phase receipts identify that scope and `full_stack_certified:false` /
`full_restore_invoked:false`. Phase names are shared for orchestration sequencing;
fixture `images`/`startup` phases do **not** load images or start applications.
Fixture plans cannot supply arbitrary application/startup hooks or use the normal
full-stack worker. Full-stack behavior remains the default for existing plans.

| Property | Small native workload | Full-stack workload still needed? |
| --- | --- | --- |
| Controller/target locks, duplicate dispatch, process birth identity | Real controller/workers and locks; automated duplicate and interruption observations | No |
| Worker completion after controller death and receipt reconciliation | Real persisted SQLite data, detached QGA worker, fresh resume | No |
| Safe boundary stop, controlled readiness failure/retry, candidate sequencing | Automated trial; immutable receipts and observed first shutdown before second launch | No |
| QGA launch/identity/isolation and graceful shutdown | Two actual isolated guest kernels/disks/IDs and pinned containers | No |
| Host resource reservation and no concurrent guests | Same host-wide durable slot and memory guard; sequential trial; regression tests exercise competing claims | No full-stack workload; an additional native competing-plan trial would require extra clean fixture guests |
| Missing/corrupt receipt, PID reuse/reboot, failed mutating stage | Regression fault injection; never auto-replayed | No full stack needed; actual host reboot/negative mutation trials require separately released disposable fixtures and are not claimed by the positive trial |
| Registry/custom image preparation, restoration, MariaDB initialization, ERP volumes | Not exercised | Yes; preserve current native B/C evidence; repeat only after a material restorer/image change |
| Exact application archives, keys, DB inventories and full restore audit | Not exercised | Yes |
| Authentik/MailFlow/ERP/WP/browser/NocoDB/n8n functionality | Producer wrappers available, not run by the small fixture | Native application-specific fixtures required; no generic HTTP substitute |

The small source bundle is under 2 KiB; no GB image cache load, database dump
import, Compose application stack or package installation occurs in the guest.
Each QEMU guest has 512 MiB guest RAM, two emulated vCPUs, and a sparse overlay
over one frozen bootstrap. The container limit is 2 GiB without extra swap.
The first Test3 fixture reached its 1 GiB container cap and exited 137 with
Docker OOM true before QGA readiness, even with 512 MiB guest RAM. The higher
limit accommodates TCG overhead and cold boot without increasing guest RAM.
Execution remains sequential. Host launch requires the container limit plus
512 MiB available headroom. The fixture bounds the QEMU TCG translation
block cache at 128 MiB and sets the root Git configuration home explicitly
for cloud-init. The disposable offline fixture masks unattended package
update units during its initial boot to avoid unrelated shutdown delays. A guest that exits while starting is preserved
and reported immediately, including a distinct classification for observed OOM. Cost is dominated
by **two Linux boots and 60 seconds of deliberate restore holding**, not a second
full-stack disaster-recovery rehearsal. No native elapsed-time benchmark is
claimed. Startup is bounded at 1800 seconds per guest; the automatic driver has a
3600-second observation deadline and preserves running workers on timeout.

## 1. Integrate exact predecessors in a new clone

Use `recovery_acceptance_package.py integrate` with a private 0600 manifest:

```json
{
  "repository_url": "https://github.com/RayzorDuff/RootedOps.git",
  "base_revision": "0010d40eb99f82b0bf6da71fa3587540ee6d10ea",
  "predecessors": [
    {"pr":168,"revision":"0ccf8d0b130dd7eae687e33df6d0385707ce163c"},
    {"pr":171,"revision":"a02a08e06a7a825681565be2b365b8ae7fd81e92"},
    {"pr":167,"revision":"ae6ce388e3d58e948991090f2e63dadd0da9c79e"},
    {"pr":172,"revision":"89781c5049bf23706c6b063cfc0e3b1f9c854017"},
    {"pr":169,"revision":"d76db0ec66ab8451dfe1199bd9cfd5560d8af2f6"},
    {"pr":176,"revision":"REPLACE_WITH_FINAL_REVIEWED_PR176_SHA"}
  ]
}
```

Replace the base with the reviewed 40-character main revision and the PR176
placeholder with the exact published head in the PR. Review newer predecessors
before using them. The example deliberately refuses unresolved placeholders.
For the small trial, #168 supplies the required audit source and #171 supplies
its image predecessor; #167/#172/#169 are needed only for their application
scopes and may be omitted from a small-only integration. #174 is optional native
operator tooling and is not included. No GitHub PR merges are performed.

```bash
# Run in an existing development checkout containing this PR's package script.
python3 scripts/recovery_acceptance_package.py integrate \
  --manifest /private/integration.json \
  --destination /opt/rootedops-orchestration-acceptance
```

This makes a **new full clone**, fetches exact commits and uses normal Git merges.
A conflict stops immediately with the checkout preserved. Resolve/review it once
in development, preserve all phase version entries, commit the integration, then
run tests and release checks. Do not use a linked Git worktree: its `.git` pointer
would refer outside the guest's read-only source share. Do not modify/pull that
checkout after plan sealing. A Git identity and read access are prerequisites;
no GitHub write credential or AI process is needed for execution.

## 2. Prepare two small offline guests and source

One reviewed private preparation config (0600):

```json
{
  "existing_native_rehearsal_released": true,
  "bootstrap_contract": "offline-linux-cloudinit-qga-git-python-9p-v1",
  "base": "/private/frozen-bootstrap/disk.qcow2",
  "base_sha256": "REPLACE_WITH_REVIEWED_FROZEN_BASE_HASH",
  "qemu_image": "sha256:REPLACE_WITH_REVIEWED_EXISTING_QEMU_IMAGE_ID"
}
```

Set `existing_native_rehearsal_released:true` **only after native Codex releases
the host**. The immutable standalone qcow2 base must be a clean, virtio Linux bootstrap with cloud-init/NoCloud, Python 3, Git, iproute2, QGA and
kernel 9p/virtio support already installed, with no running recovery controller.
It must not be an accepted/failed restored environment. The pinned existing QEMU
container image must include `/bin/sh`, `/usr/bin/qemu-system-x86_64` and matching firmware. Host prerequisites: Docker, `qemu-img`, `cloud-localds`, Python, Git,
PyYAML and systemd; `pidfd_open`/`pidfd_send_signal` require modern Linux/Python.

Reuse the **clean frozen bootstrap asset**, not C/B disks, where compatible. The
native checkpoints used guarded private launchers and a larger UEFI/disk setup;
those private scripts are not tracked in RootedOps and were not copied or run.
For a UEFI bootstrap, add `firmware:{code:ABS_PATH,code_sha256:SHA256,vars:ABS_PATH,vars_sha256:SHA256}`
to the private config. The helper pins the code read-only and creates a private
per-guest vars copy, preserving the originals. With no firmware object, the pinned
QEMU image's BIOS is used. A base lacking 9p/cloud-init/Git remains an exact
prerequisite: native Codex must select/prepare a compatible clean base before execution. Never
silently change firmware or rerun host Linode bootstrap. No new cloud resource,
networked guest, registry pull or financial commitment is made by the helper.

```bash
REPO=/opt/rootedops-orchestration-acceptance
sudo python3 "$REPO/scripts/recovery_acceptance_package.py" prepare-small \
  --config /root/orchestration/preparation.json --repository "$REPO" \
  --output /var/lib/rootedops-small-acceptance-UNIQUE \
  --authorize-disposable-host
```

The helper verifies source/base/image identity, creates the deterministic tiny
synthetic bundle, two distinct machine/instance IDs, sparse overlays and
candidate-specific cloud-init seeds, then **precreates but does not start** two
containers. They have network `none`, restart `no`, dropped capabilities,
read-only source/assets/base binds, private disk/socket binds and memory limits.
Guest networking and partition growth are disabled. The controller now waits for
the selected worker source and exact target marker after QGA ping: agent liveness
alone can precede cloud-init source mounting. This read-only bootstrap probe
reaps only its own PID and does not dispatch recovery prematurely. This incorporates B's
`growpart NOCHANGE` lesson: the small fixture neither expands nor repairs a disk.
It renders `plan.json`, hash attestation, private guest identity/preparation
receipts. An existing destination is refused; failures preserve partial output.
The writable sources/destinations and three read-only mounts match the controller
contract exactly. The backing base remains read-only and must stay present.

## 3. Seal the plan and run the automatic trial

```bash
REPO=/opt/rootedops-orchestration-acceptance
ASSETS=/var/lib/rootedops-small-acceptance-UNIQUE
sudo python3 "$REPO/scripts/recovery_orchestrator.py" prepare "$ASSETS/plan.json" \
  --repository "$REPO" --state-root /var/lib/rootedops-small-runs \
  --authorize-isolated
# Use the printed run directory once:
RUN=/var/lib/rootedops-small-runs/REPLACE_RUN_ID
sudo python3 "$REPO/scripts/recovery_acceptance_package.py" exercise \
  --run "$RUN" --existing-rehearsal-released
```

The finite driver launches the real controller under systemd (Restart=no,
KillMode=process, private output). It observes a live QGA restore worker, proves a
second controller is rejected, verifies the systemd main PID and Linux birth
identity, kills **only that controller through a pidfd**, confirms its worker
survives, then starts a fresh named systemd unit to reconcile. It requests a safe
boundary stop, waits for that controller to exit after the completed restore,
resumes and observes both candidates finish sequentially. Each readiness phase
must have exactly two attempts; mutating phases exactly one. No AI agent or
persistent command listener is installed. There are no unsafe mutation retries.

The driver may run in a supervised native Codex/tmux session; the controller
survives disconnection. If the driver itself is interrupted, inspect state and
resume the controller explicitly; the trial is not automatically restarted and
partial observations must not be claimed as a complete trial. Exercise accepts
a freshly prepared plan only, including after a prelaunch reservation block.
Preserve the blocked run and prepare new fixture identities after reviewed release.
A blocked state,
missed interruption window or timeout preserves workers, guests and receipts.

```bash
sudo python3 "$REPO/scripts/recovery_orchestrator.py" status "$RUN"
sudo python3 "$REPO/scripts/recovery_orchestrator.py" report "$RUN"
# Only after reviewing an interrupted controller; never retry a failed restore:
sudo systemd-run --unit=rootedops-reviewed-resume-UNIQUE \
  --property=Type=exec --property=Restart=no --property=KillMode=process \
  --property=UMask=0077 --property=StandardOutput=null --property=StandardError=null \
  /usr/bin/python3 "$REPO/scripts/recovery_orchestrator.py" resume "$RUN"
sudo python3 "$REPO/scripts/recovery_acceptance_package.py" report \
  --run "$RUN" --output "$ASSETS/consolidated-report.json"
```

`native-trial/` contains separate duplicate/interruption/boundary/trial-complete
receipts and a scoped report. Final review checks source/input seals, worker birth
identities, once-only mutation counts, first shutdown before second launch,
readiness failure receipts and retained data. Reports retain pending independent
native signoff and never claim full-stack certification. Publish sanitized
counts/scopes only; keep serial logs, producer logs, keys, browser artifacts and
credentials private. Actual host reboot and a native failed-mutating-stage trial
remain separate optional released-host experiments, already regression-tested at
contract level; do not reboot with live recovery workers.

## 4. Optional full-stack source and application package

A complete synthetic full-stack donor must contain valid DB dumps, original
synthetic key/signing material, exact images and all payloads required by the
existing producer/restorer. This repository does not bootstrap a new donor stack
just to test controller locks. Existing Test3 private recovery inputs are **not**
synthetic. Never relabel them, and never use the dummy payload image-CI fixture
as a full restore source. A missing reviewed synthetic donor remains an exact
full-stack prerequisite, not a blocker for the small orchestration trial.

Select/verify a supplied donor using a private config with `backup`,
`scope:"synthetic-only"`, `private_records_present:false`, `manifest_sha256` and
`inventory_sha256` (hash of `meta/recovery-bundle.json`):

```bash
sudo python3 "$REPO/scripts/recovery_acceptance_package.py" select-full-stack \
  --config /root/orchestration/synthetic-donor-review.json \
  --output /root/orchestration/selected-donor.json
```

Selection verifies the exact reviewed hashes, all original checksums and existing
bundle validation; it does not create or mutate a donor. A source fixture review
is still required to establish that records are synthetic.

For each candidate, supply one private config with `applications` keyed by the
six new producer app names, containing the fixture fields documented in the
[producer matrix](recovery-application-producers.md), plus optional `startup`.
Generate private files and hooks once, rather than hand-assembling spec hashes:

```bash
sudo python3 "$REPO/scripts/recovery_acceptance_package.py" application-hooks \
  --config /root/orchestration/candidate-one-applications.json \
  --output /root/orchestration/candidate-one-adapters \
  --guest-root /private/acceptance --guest-repository /opt/rootedops-source
```

Stage this directory through the candidate's reviewed read-only private share;
include its mount in the plan's transport contract. Merge the generated
`hooks.json` fields into that candidate's existing guarded full-stack plan. The
fixtures include the candidate machine ID/environment, so generate separately
for candidate two. Existing MailFlow/Woo/ERP adapters retain their own specs.
`recovery_service_startup.py` supports only an explicit allowlist of isolated
web/API services with pre-pinned images and WordPress cron disabled, using
`--no-deps --no-build --pull never --no-recreate`. It never starts mail/queue
workers, schedulers or an n8n server. A quiescent native-image container and
inactive synthetic workflow are prerequisites for the n8n CLI check.

Use the existing full-stack two-guest guarded preparation procedure only when
needed for data/application certification, then the prior
[full-stack procedure](recovery-orchestration-native-acceptance.md). Its larger
base/cache/disk/startup requirements still apply. Current B/C recovery evidence
should be retained and reviewed rather than repeated without material changes.

## Integration, merge order and rollback

Latest published native checkpoint inspected:
`18afbe82adf345e6754f719dbeeeb7e2f87ba067` on `work/test3-clean-guest`.
It records C's accepted/shut-down retry disk and B's active image load. It also
records preservation of failed ERP state, sequential guest ownership and the
partition-growth continuation. These are lessons/source observations, not new
native acceptance by PR #176. The native owner controls any later checkpoint.

Review #168 recovery corrections, then #171 images/backup work, #167 WordPress,
#172 cron and #169 routing for the scopes used, then #176. Review final native
MariaDB/startup corrections in their predecessor before a full-stack trial.
#174 stays optional and separate. Coordinate SignatureGate #53
`afdd36126d07eceae9a07921bc5e734fb06e6166` and MushroomProcess #131
`11cc899735735707c2be4caad1a918e48551dfd5` for their fixtures; do not merge them
through this package. All PRs remain unmerged pending their own acceptance.

Rollback is a boundary stop, source pinning and evidence preservation, not target
cleanup. Request `stop`, allow the current worker to finish, inspect the scoped
report, then gracefully stop the exact guest only through reviewed lifecycle
handling. Preserve accepted/failed overlays, original inputs, prepared images,
base backing file, target claims/reservations and private receipts. Never delete
RESTORE_STARTED or owner records to force a rerun. Do not switch source or run an
older binary against a live/new-format plan; keep the sealed checkout until all
workers finish. Reverting development to prior PR176 head `c231842` is source-only
and does not roll back native data or release a guest reservation. Production
backup rollback remains global mode, as documented by the native owner.
