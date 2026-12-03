# Optional full-stack native acceptance

For PR176 orchestration guarantees, use the [small native package](recovery-native-package.md).
This older full-stack procedure is retained for data/application certification,
not required merely to prove locks, interruption and sequencing.

**Do not run this procedure on active Test3.** Native Codex must finish its existing
B/C rehearsal and release the host first. No commands in this document were run
against Test3 during PR #176 development. Use a disposable acceptance host or a
separately released host, with two new guest overlays; never reuse Candidate A,
B, C, C-retry, their volumes or their controller directories.

## One preparation handoff

The remaining native prerequisites are explicit: a reviewed **synthetic full
recovery bundle**, a clean integration revision, two precreated offline guests,
startup hooks and native application fixture/producers. The repository's image CI
fixture contains dummy payload bytes, not valid full databases; it must not be
passed off as a native full-restore fixture. No reviewed generic guest provisioner
or complete synthetic full-stack donor currently exists in PR #176. Provisioning
those is a native acceptance prerequisite, not a hidden operator command or an
invitation to rerun Linode bootstrap. Reuse the existing reviewed clean-overlay
procedure after native ownership handoff; review any private procedure before use.

Required preparation deliverables, reviewed once before execution:

1. New integration commit including current reviewed recovery/image/WordPress
   predecessors and PR #176. Python 3, PyYAML, Git, Docker Compose, systemd, QEMU,
   QGA, `ip`, working guest kernel/firmware and required exact images must exist.
   Node, browser binaries and PHP are application-probe dependencies inside their
   reviewed containers/fixtures; Codex/npm/tmux are optional operator tooling.
2. Synthetic donor fixture exported using the existing reviewed producer, with
   valid DB dumps, original synthetic encryption/signing keys, file archives,
   inventory, SHA256SUMS and exact offline image cache. No real private records or
   provider credentials. Independently verify checksums and expected data counts.
3. Two independently identified, never-started final QEMU containers with unique
   machine IDs on new disks, `--network none`, restart `no`, positive bounded memory,
   exact RO source/assets/base mounts and reviewed writable disk/socket binds.
   Guest images already contain identical committed source and QGA, no default
   route and a fresh marked `host_recovery.py` environment. This requires a
   previously prepared guest image, not bootstrap of an existing restored host.
4. A reviewed two-candidate JSON plan copied from `doc/examples/recovery-plan.json`.
   Both candidates require shutdown; replace every placeholder, pin both input
   hashes, container IDs/mounts/guest IDs/source hostname, startup hooks and adapter
   spec hashes. Budget host RAM for one full container limit + 512 MiB headroom
   and sufficient separate disk space. For software emulation, start with 1800s
   guest wait and 1800s read-only HTTP readiness wait, then review measured needs.
5. Private native adapter specs/runners and synthetic accounts as listed in
   [the coverage matrix](recovery-application-adapters.md). Do not enable missing
   adapters using contract fixtures: those cannot pass a native application gate.

Prepare a separate checkout, not the runtime checkout currently used by Codex:

```bash
export RECOVERY_REPOSITORY=/opt/rootedops-orchestration-acceptance
# Set this to a separately reviewed, committed integration revision containing
# PR168/171 and the chosen application predecessors plus the current PR176 head.
export RECOVERY_INTEGRATION_REVISION=REPLACE_WITH_REVIEWED_40_CHARACTER_SHA
sudo git clone --no-checkout https://github.com/RayzorDuff/RootedOps.git "$RECOVERY_REPOSITORY"
sudo git -C "$RECOVERY_REPOSITORY" fetch origin "$RECOVERY_INTEGRATION_REVISION"
sudo git -C "$RECOVERY_REPOSITORY" checkout --detach "$RECOVERY_INTEGRATION_REVISION"
sudo git -C "$RECOVERY_REPOSITORY" status --short
sudo python3 -m py_compile "$RECOVERY_REPOSITORY"/scripts/recovery_*.py
```

Construct/review the integration commit in a development checkout first. Do not
merge PRs on GitHub or resolve integration conflicts in a running guest. Review
newer predecessor revisions and preserve all phase version entries.

Store plan/specs/credentials privately (0700 directories / 0600 files). Record a
private reviewed attestation:

```json
{
  "scope": "synthetic-only",
  "private_records_present": false,
  "reviewed_plan_sha256": "SHA256_OF_THE_REVIEWED_TWO_CANDIDATE_PLAN"
}
```

The attestation records human/source-fixture review, not automatic proof that all
records are synthetic. Each candidate's sealed backup inventory/checksum hashes
are still independently verified by the worker.

## Executable run and interruption checks

Set these once in an operator shell on the **released disposable host**:

```bash
export RECOVERY_STATE_ROOT=/var/lib/rootedops-orchestration-acceptance
export RECOVERY_PLAN=/root/orchestration-fixture/two-candidate-plan.json
export RECOVERY_SYNTHETIC_ATTESTATION=/root/orchestration-fixture/review.json
# Set yes ONLY after native Codex has completed/released current B/C work.
export RECOVERY_EXISTING_REHEARSAL_FINISHED=yes
ACCEPT="$RECOVERY_REPOSITORY/scripts/recovery_native_acceptance.sh"
# Synthetic interruption/failure contracts on this Linux host; no recovery work.
bash "$ACCEPT" contracts
bash "$ACCEPT" prepare
# Copy the single private run directory printed by prepare:
export RECOVERY_RUN=/var/lib/rootedops-orchestration-acceptance/REPLACE_RUN_ID
bash "$ACCEPT" start
bash "$ACCEPT" status
```

The helper rejects a non-two-candidate plan, duplicate guest IDs, missing explicit
startup hooks, HTTP-only application hooks, and a missing synthetic attestation.
The orchestrator independently validates the full plan, source and target. Each
stage has immutable target and controller receipts plus private diagnostics.

Disconnect the terminal, reconnect, restore these shell variables, then:

```bash
bash "$ACCEPT" status
# While status shows a live controller and dispatched long-running worker:
bash "$ACCEPT" duplicate
bash "$ACCEPT" interrupt
# status must show controller_interrupted or an explicitly blocked uncertainty.
bash "$ACCEPT" status
bash "$ACCEPT" resume
bash "$ACCEPT" status
```

`duplicate` requires exit 2 / busy rejection. `interrupt` confirms actual unit
main PID against stored Linux birth identity and queries the target worker before
sending SIGKILL **only** to that controller. It never kills QEMU or the worker.
Resume reattaches and must not repeat any already dispatched mutating operation.
If the worker finished during the observation race, inspect receipts: completion
without replay is valid evidence; do not pretend a live-worker interruption was
observed. Repeat the interruption observation at a later long phase if necessary.
A failure before target receipt creation can legitimately block; never delete the
attempt record to force dispatch.

Request/verify a safe boundary stop while a later worker is active:

```bash
bash "$ACCEPT" boundary
bash "$ACCEPT" status
# Once status is stopped, the current worker must have a completed receipt and
# the next phase must have no new attempt. Then explicitly resume:
bash "$ACCEPT" resume
```

The helper refuses resume of an active systemd unit. Resume is not permission to
retry failed restoration. Failed units may require normal transient-unit garbage
collection before reusing their name; preserve receipts and inspect systemd
state, rather than changing recovery state. Systemd uses Restart=no and never
replays jobs on reboot. Do not reboot a host with recovery controllers/workers.
Host-reboot stale PID protection is exercised synthetically in the regression
suite; an actual reboot test requires its own released disposable host after all
workers finish and is not certified by this procedure alone.

## Controlled failure and resource checks

`contracts` executes actual local process/flock interruption plus synthetic
failure injection for lost dispatch replies, absent/stale worker identity,
readiness retry/exhaustion, failed restore preserving data/images, resource
refusal, corrupt receipts, duplicate dispatch and unsafe application acceptance.
These are repository/host-runtime contract evidence, **not QEMU restore proof**.

For a native readiness-failure trial, use a reviewed isolated startup fixture
whose loopback readiness endpoint returns 503 for a bounded interval, then 200.
The probe may wait or return 75; retain each readiness attempt receipt. Application
adapters must still validate the real functionality. A separate negative trial
may use a new disposable overlay with a deliberately failing once-only startup
hook: assert status blocked, retained image/data receipts, no application phase
and no second startup attempt on resume. It needs another independently reviewed
clean target/plan; never inject database corruption or create a failing experiment
in either accepted recovery target. This negative native fixture is not currently
supplied; document it as pending until reviewed/provisioned.

For two concurrent-run rejection, while candidate 1 is running prepare another
independently reviewed plan in a different state root, then start it normally.
It must block on the global guest slot before starting any target. Kill/resume
only the first controller and confirm the second still cannot claim the durable
reservation. Do not manually delete the reservation. A genuine insufficient-RAM
launch must fail before Docker start, preserve the precreated target, and not
turn into an automatic retry. Do not create host memory exhaustion to test this.

## Final report and sequential proof

```bash
umask 077
bash "$ACCEPT" report > "$HOME/orchestration-final-report.json"
sudo python3 - "$RECOVERY_RUN" <<'PY'
import json,sys
from pathlib import Path
r=Path(sys.argv[1]); s=json.loads((r/'state.json').read_text())
p=json.loads((r/'plan.json').read_text()); first,second=p['candidates']
assert s['status']=='passed'
for c in p['candidates']:
    for phase in ('images','restore','audit','startup','readiness','application','evidence','shutdown'):
        receipt=json.loads((r/(c['id']+':'+phase+'.json')).read_text())
        assert receipt['status']=='passed'
stop=json.loads((r/(first['id']+':shutdown.json')).read_text())
start=json.loads((r/(second['id']+':launch.json')).read_text())
assert stop['completed'] <= start['completed']
assert stop['container_exit_code']==0 and stop['oom'] is False
print('Two-candidate phase receipts present; review scoped application evidence and interruption observations separately')
PY
```

Final review must include private target attempt receipts/process identity,
source/input seals, actual start/stop times and unchanged source checksums. Report
which interruption/failure trials were actually observed, which adapter scopes
passed, and which prerequisites remain missing. Never publish private logs or
raw browser evidence. Preserve both successful/failed overlays, prepared images
and all input/evidence. The sanitized controller report deliberately retains
`native_acceptance_claim:false`; native reviewer sign-off is a separate durable
acceptance record, not a flag flipped by successful mocks or HTTP responses.
