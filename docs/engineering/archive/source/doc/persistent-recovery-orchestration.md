# Persistent isolated recovery orchestration

Issue #175. This is an additive controller, not another backup producer, restorer,
bootstrap or AI agent. Native Codex owns current Test3 execution. Do not install
or exercise this controller on that active rehearsal. All tests in this PR are
synthetic repository tests; real Linux/QEMU recovery acceptance remains pending.

## Reused components and review order

- `host_recovery.py`: generated marked internal/loopback test configuration.
- `recovery_bundle.py`: format-2 inventory, source validation, exact runtime image
  ID/platform preparation and verification. Full checksums remain mandatory.
- `full_restore.py`: archive/source-site preflight, restore marker, database and
  volume restoration, quarantine and original key handling. Its command failures
  do not become automatic retries or a Test2 resume bypass.
- `recovery_acceptance.py`: independent database counts, keys, images and exact
  recovered file/link comparisons. Run before application writers.
- Existing reviewed application probes can be wrapped in the receipt adapter
  contract below; an HTTP 200 is explicitly limited evidence.

The new branch is based on main and changes no existing recovery implementation.
Runtime deployment requires the recovered audit/optional-group/source-site fixes
from PR168 and exact offline image support from PR171. Reconcile those first,
then include this additive PR in a **new clean committed integration checkout**.
PR172's cron isolation and PR169's routing are prerequisites for application
acceptance using those behaviors. Review PR174 separately: Node/npm/Codex/tmux
are optional operator tools and are not runtime dependencies of this controller.
No version tags or PR merges are created. Main is 1.5.37; preserve the separate
1.5.38/39/40/41 phase entries from the predecessor PRs when reconciling versions.
This work retains its 1.5.42 entry and adds the 1.5.43 review phase without rewriting prior entries.

The supplied December 2 checkpoint link transposed digits in its SHA. The actual
`work/test3-clean-guest` head inspected was
`759193734122fe6c5160cb54ffc6849be7d21ea3`. It reports an active bounded ERP
continuation and watcher. No competing ERP/MariaDB correction is included here.

## Explicit plan and target contract

Copy `doc/examples/recovery-plan.json` to a private file and replace every example
value after independent review. The example deliberately fails validation.

Every candidate needs a distinct isolated target machine ID, exact read-only
backup manifest/inventory digests, generated environment and archived ERP source
hostname. Derive the source hostname from the archived site configuration, not
from a remembered production name. The existing restorer remains authoritative.
Machine IDs must be unique when preparing independent cloned guest overlays.
Do not change an existing accepted guest's identity to make a plan pass.

The target must have no IPv4 **or IPv6** default route, a read-only backup mount,
marked generated test configuration, internal configured AND actual container
networks, and loopback-only publications. The clean phase refuses every existing
container/volume or RESTORE_STARTED marker. Exact preloaded images are permitted:
a separately prepared **clean image-only** checkpoint or verified offline cache
can be reused in a new target. Never erase data or markers to manufacture one.

Both the controller and target must see the identical committed Git revision and
tracked file hashes, including acceptance adapters and imported helpers. A dirty
tracked checkout or missing predecessor fails plan preparation/execution. Do not
pull or edit that checkout during a run. Untracked private deployment files are
permitted; application migrations or source edits are not silently accepted.

Two transports are supported:

- `local`: controller and worker run on the selected offline clean target, using
  its Docker daemon. It cannot shut down the host. No SSH or listening server.
- `qga`: the controller uses an explicitly named local Unix QEMU Guest Agent
  socket. The guest's source checkout/worker must already be present, including
  `.git`. The associated host Docker container is precreated but never started;
  its exact 64-character ID and read-only source/assets/base mount destinations
  are pinned. Every writable guest-disk/socket-directory bind must also be listed
with its exact source and destination; unexpected mounts or a host root bind are
rejected. Host networking must be `none`, with no host Docker socket mounted.
  The controller starts that exact container only when its candidate is reached.
  It waits up to thirty minutes by default for guest-ping, then checks actual guest identity
  before image preparation or data mutation. It does not build/bootstrap guests.

QGA uses stream synchronization, guest-exec and guest-exec-status. Status queries
reap only their own short-lived inspection children, never a PID found in an
unrelated controller file. Long worker completion is determined from its durable
receipt. Missing/ambiguous responses never authorize duplicate phase dispatch.
Protocol: https://www.qemu.org/docs/master/interop/qemu-ga-ref.html

## Commands

On a future isolated recovery controller, after clean guest provisioning and
explicit review of the plan/source, use its existing authorized privileges:

```bash
sudo python3 /opt/rootedops-source/scripts/recovery_orchestrator.py prepare \
  /private/recovery-plan.json --repository /opt/rootedops-source \
  --state-root /var/lib/rootedops-recovery-runs --authorize-isolated
```

This writes a new run directory and sealed plan; it does not contact or mutate a
recovery target. Record the printed directory as RUN in subsequent commands:

```bash
sudo python3 /opt/rootedops-source/scripts/recovery_orchestrator.py start "$RUN"
sudo python3 /opt/rootedops-source/scripts/recovery_orchestrator.py status "$RUN"
sudo python3 /opt/rootedops-source/scripts/recovery_orchestrator.py stop "$RUN"
sudo python3 /opt/rootedops-source/scripts/recovery_orchestrator.py resume "$RUN"
sudo python3 /opt/rootedops-source/scripts/recovery_orchestrator.py report "$RUN"
```

Start/resume run in the foreground unless a supervisor is used. Stop requests a
boundary stop: it does **not** send a signal to a worker, roll back data or stop
an application. Resume clears the stop request only under the controller lock.
Status/report output uses fixed safe fields and distinct incomplete gates; resource
values are the last observation, labelled with its timestamp, not a live host
monitor. Controller liveness compares PID, Linux process start ticks and boot ID.
A stored PID alone is never considered live.

## Native acceptance package

The [small native package](recovery-native-package.md) supplies a reproducible
integration/provision/plan/systemd/interruption/report procedure without another
full-stack restore. The [six producer integrations](recovery-application-producers.md)
retain explicit missing browser/credential/version prerequisites. The fixture
workload is sealed and clearly distinct from full-stack/application certification.

## Second-pass review and adapters

Read the [interruption review](recovery-orchestration-second-pass.md),
[application adapter coverage/contracts](recovery-application-adapters.md) and
[operator-executable native procedure](recovery-orchestration-native-acceptance.md).
The latter supersedes the outline below. Native prerequisites remain explicit.
A new once-only `startup` phase follows stopped-writer audit and precedes
readiness; only explicit startup hooks start services. Guest startup/shutdown
waits are configurable; read-only HTTP readiness supports bounded waiting.
A host-wide durable guest reservation prevents another orchestration run from
starting a guest after a controller dies. A positive QEMU container memory limit,
available host RAM and restart policy `no` are required before initial launch.

## Persistent native execution

Prefer a finite transient systemd service, explicitly started by the operator:

```bash
sudo systemd-run --unit=rootedops-recovery-UNIQUE-RUN \
  --property=Type=exec --property=Restart=no --property=UMask=0077 \
  --property=KillMode=process --property=StandardOutput=null \
  --property=StandardError=null \
  /usr/bin/python3 /opt/rootedops-source/scripts/recovery_orchestrator.py resume "$RUN"
```

The system manager survives terminal logout. This is one explicitly authorized
job, not a permanent privileged command agent; no broad sudoers rule, network
listener, cron or AI dependency is installed. Use an unprivileged service account
where its existing access suffices; do not grant Docker/sudo access automatically.
Run private status/report commands as the same effective owner as the state files.

`Restart=no` is deliberate. On controller failure, an already-dispatched local or
QGA worker may continue and write its receipt. `KillMode=process` avoids killing a
local restore just because the controller is stopped. Use the controller's stop
command for a phase boundary; do not use systemctl stop as a safe-worker-stop claim.
After a host reboot there is no automatic replay or guest restart. Inspect status
and explicitly resume only after target isolation and durable receipts reconcile.
Missing worker receipts after a reboot block mutating replay.

A tmux terminal is an alternative for supervised work, but is not a durable
scheduler or a substitute for locks/receipts. No tmux installation is required.

## State, receipts, retries and failure policy

Controller files: plan.json (immutable), state.json (atomic/fsynced), per-candidate
phase receipts (immutable), preserved retry receipts and a STOP request. State
pins run UUID, Git revision/full tracked-source digest set, candidate/target/input
identity, phase, process birth identity, dispatch attempts, timestamps, receipt
seals, private diagnostic references, acceptance and next action. All are owner
only (0700 directories, 0600 files); raw command output/tracebacks stay in the
worker's diagnostic.log and are never printed in public status.

Worker state is durable on the target. `/var/lib/rootedops-recovery-owners`
retains an exclusive machine/run claim independent of the caller's run directory.
Locks serialize controllers and target workers. Interrupted or accepted targets
retain ownership/evidence. There is deliberately no automatic reclaim command.
A failed data target must remain preserved; provision a new clean target and a
new reviewed plan, reusing verified image-only inputs where possible.

Phases are strictly ordered:

1. launch (precreated QGA container only), identity/isolation/resources, complete
   source checksums/inventory, clean target, offline images, archive/site preflight;
2. existing full restore, independent data audit, explicit once-only startup, bounded read-only readiness;
3. representative application checks, final full source checksum/evidence gate;
4. optional graceful guest shutdown, then the next explicitly listed candidate.

Application writers stay stopped until data audit. Missing application adapters
prevent plan preparation. All adapters are tracked/pinned scripts, invoked as
Python/Bash argv arrays without shell interpolation. They must accept
`--receipt PATH`, create a fresh private JSON receipt with status `passed` and
positive integer `checks`, and return zero. Provide a non-sensitive `scope` string.
Use private config files for secrets, never command arguments or URLs. Existing
probe CLIs with other report flags need small reviewed wrappers. Scripts with
fixed synthetic writes must implement their own fixture guards and must not be
listed as read-only readiness probes.

The shipped HTTP adapter never follows redirects or uses proxies, permits only
literal loopback HTTP URLs without credentials/query strings and requires 200.
It proves HTTP availability only; it does not start services, authenticate users,
verify decryption/security/stock or prove a complete application workflow. Add
reviewed candidate-specific service setup and real application probes before
claiming those gates. Because the stock restorer leaves writers stopped, a plan
using just the example HTTP hook will block until appropriate reviewed application
setup/acceptance adapters are supplied. This is an explicit native acceptance
prerequisite, not a claim of universal application automation.

Only **readiness** can retry automatically: a reviewed read-only hook returns 75
for service-starting, with at most three attempts and preserved results. Other
nonzero exits, memory/disk guards, image mismatch, invalid metadata, database/data
failure or interrupted/ambiguous dispatch stop the chain. A code 137/SIGKILL
command is classified as resource exhaustion; an abruptly killed worker without
a receipt is conservatively interrupted, not diagnosed as OOM without evidence.
Do not retry the full restorer, clear RESTORE_STARTED, rewrite historical receipt
bytes or use the hardcoded Test2 resume exception for a different run.

Shutdown requires accepted data/application/evidence gates, a powerdown request
and observation of the exact container exiting 0 with OOM false. A disappearing
socket is not proof. If the request reply is lost, resume may reconcile the saved
request and actual exit; it does not blindly resend. A launch interruption may
reconcile the same already-started pinned container. A new candidate never runs
after a failed/uncertain predecessor.

## Native acceptance procedure — not yet executed

After native Codex finishes current Test3 controllers, use separately provisioned
synthetic offline guests, separate disks/daemons and read-only synthetic inputs.
Do not repurpose Candidate A/C or any accepted test fixture.

1. Integrate/review predecessor PRs and this PR into a clean committed source,
   stage the same source in two independently identified offline target guests.
   Precreate stopped, memory-limited QEMU containers with no NIC/network or host
   Docker socket. Pin their exact IDs, source mounts and archive identities.
2. Review application wrappers with synthetic accounts/documents; block mail,
   payment, inventory publication and external provider callbacks. Pin their
   source and explicit limited acceptance scopes. Verify wrapper receipts.
3. Prepare a private two-candidate plan. Confirm default/production/unmarked
   targets, mutable recovery shares, wrong identities and modified input hashes
   fail before data mutation. Confirm sufficient guest/host storage and memory.
4. Start under systemd, disconnect the terminal and observe from a second session.
   Attempt a duplicate controller; confirm refusal and one actual phase execution.
5. During a long image phase kill **only the synthetic controller**, not its
   worker or VM. Resume; verify one image execution and reconciled receipt. Repeat
   with a genuinely dead worker; confirm no blind replay and actionable blockage.
6. Inject synthetic source mismatch, low capacity, wrong image, restore failure,
   readiness 75 and audit mismatch. Check exact categories, three-attempt bound,
   no dependent applications/B, and retained private failure evidence.
7. Complete A data audit and actual representative applications. Request a boundary
   stop; resume without repeating accepted writes. Verify graceful A exit before
   B is started, then independently audit/accept/shut down B.
8. Check unchanged original manifests/payloads, 0700/0600 evidence modes, no public
   endpoints, truthful application scopes and final incomplete/blocked gates.
   Preserve failed targets and logs. Publish only a sanitized acceptance summary.
9. Reboot testing is a **separate explicit** acceptance after all recovery workers
   are inactive and evidence is safe. Confirm no automatic restore replay; inspect
   and resume from verified receipts as appropriate. Never reboot to cure access.

Rollback: stop at a phase boundary; retain state, workers, images/disks, original
inputs and receipts. Remove only an inactive transient controller unit if needed.
No data rollback or target deletion is part of controller rollback. Production
backup scheduling stays unchanged; grouped adoption remains PR171's separate gate.
