# Test3 continuation checkpoint - November 30, 2026

Production is untouched. All pull requests remain unmerged. Original recovery inputs
and Candidate A are preserved. This is an acceptance checkpoint, not a claim that
the entire rehearsal has passed.

## Published source and PR disposition

| Work | Published revision | State |
| --- | --- | --- |
| Grouped backup and offline image cache, PR171 | 151e078d257a975c965e97c8c2f7f7a954f30f62 | Single active grouped-backup PR, targets main |
| WordPress cron proof, PR172 | 997923ceee3207fc60d1acc0fcabd61f18bd91bf | Stacked on PR168 |
| Development clean-guest integration | 879958b081f16943be0f902613f2b223fd632780 | work/test3-clean-guest, no production publication |
| Integration full Git tree | b92b011a3088920690265780dc230483a831fca0 | Matches reviewed local tree exactly |
| SignatureGate practitioner/capacity, PR53 | 4acc451d7a147367ca0fb7678c380c717edb8771 | Two successful practitioner runs |
| SignatureGate named export, PR52 | 77a56e42041c801907361bc9862f27b6cfeb594c | Source fix and pinned regeneration pass; fresh runtime proof pending |

PR171 contains all PR162 commits (verified ahead five, behind zero at the earlier
373fd392 checkpoint). PR162 was closed WITHOUT merge, its branch preserved.
PR171 now supersedes it rather than leaving competing active implementations.

The combined development tree passed 98 focused tests: 19 host recovery, 48 bundle,
10 Test3 recovery, seven WordPress production/parity, four private upstream, six
generated backup, four SQL comparison. PR171 at 151e078d passed both GitHub Commerce
foundation and Fresh host recovery checks.

Review order recommendation: recovery PR168 followed by cron PR172; WordPress PR167
and private upstream PR169 can complete their independent review gates. Reconcile
the preserved CI tests and phase/version entries using the development integration.
Adopt PR171 only after independent B/C recovery, application invariants and remaining
operational gates pass. Keep current production global backup mode as rollback.
Do not merge or enable grouped production cron during this rehearsal.

## Verified backup and WordPress evidence

Successful grouped Candidate C: test3-grouped-grouped/20261130-113111.
Successful global comparison: test3-global/20261130-114030.
Both validated inventory/image archives and 72 matching destination files with no
differences, preserving exact running service sets. Injected failure at 114855
exited 42, resumed only prior writers and published no failed destination. Earlier
failed attempts and incomplete-monitor observations remain preserved.

| Measurement, seconds | Grouped | Global |
| --- | ---: | ---: |
| Seven operations containers, interruption span | 216.504 | 298.369 |
| Authentik container interruption | 5.509 | 274.325 |
| Dank WordPress sampled HTTP outage span | 195.714 | 273.894 |
| NocoDB sampled HTTP outage span | 236.795 | 318.217 |
| Authentik sampled HTTP outage span | 14.173 | 286.587 |

HTTP spans run from first to last bad sample, with roughly three seconds plus
probe-time uncertainty. ERP returned to intentional maintenance 503, not user
readiness. All 1,043 grouped and 1,008 global PostgreSQL probes succeeded. Other
writers were intentionally stopped; this is not a production-scale claim.

Native SQL comparison retains four changed tables:
- authentik_tasks_task: six ADDED queued maintenance jobs, no modified/deleted task.
  Outpost update/controller/connection discovery and blueprint cleanup/discovery.
- authentik_tasks_tasklog: six added rows, no modified/deleted log.
- django_postgres_cache_cacheentry: one added cache row.
- Dank wp_options: theme pattern transient, its timeout and doing_cron only.

This fits server background enqueue/cache activity with the Authentik worker
stopped, and the previously undefined WordPress cron guard. These are explicit
classified differences, not an ignore list. Schema, empty MariaDB tables, archive
equivalence and application invariants remain independent acceptance requirements.

Cron correction receipt test3-wp-cron-apply-20261130-163013/result.json passed eight
recreation assertions: running set, other container IDs, image/persistent mounts,
four MU-plugin hashes, cron/test URLs, installed core, HTTP200 and still-stopped
Rooted Psyche writer. Twelve follow-up requests all returned 200; cron stayed
disabled and schedule/lock hashes stayed unchanged. Targeted repeat is sufficient
for this configuration-only correction: the backup producer did not change.
No replacement of original C or consistency waiver is justified.

## Independent restoration: last observed state

A clean software-QEMU guest was bootstrapped on the existing Test3 host using a
verified official Ubuntu image and pinned official package/toolchain inputs.
Host package-manager transaction was left alone when its lock blocked installation;
the toolchain was built in a separate ordinary container.

Candidate C has its own kernel, disk and Docker daemon. Networked package bootstrap
finished before recovered inputs were attached. Its offline launch uses container
network none, guest NIC none, and read-only host binds plus read-only guest shares
for the selected C input and private source/image assets. It does not mount the
host Docker socket. Candidate A's Docker daemon and data are not its restore target.

Last observed native prerequisites PASSED: bootstrap marker, zero existing Docker
containers, no default route, read-only recovery mount and read-only asset mount.
The guest had reached verifying_private_runtime_cache. A 24-image private cache
and reviewed RootedOps/Rallly source bundles are preserved. Actual image preparation,
C restoration and functionality are NOT yet verified. A separately clean B target
can use a distinct overlay of the frozen pre-recovery bootstrap disk.

Private native paths:
- /home/rootedops/test3-resume-checkpoint-20261129.md
- /home/rootedops/test3-clean-guests/candidate-c/
- /home/rootedops/test3-prepare-clean-c-controller.log
- /home/rootedops/test3-clean-guests/assets/
- /home/rootedops/test3_guest_control.py

Do not relaunch an existing phase blindly. Inspect its PID/status and stage receipt.
Do not bypass the existing clean-host restorer prerequisite. Offline preparation
still validates exact image ID/platform, checksums, marked environment and internal
networks. B/C actual recovery and original-input preservation remain open gates.

## SignatureGate: last verified results and remaining gates

PR53 capacity at 9cf15a5 passed two fresh contexts, six assertions each. Practitioner
at 4acc451d passed two fresh contexts, eleven assertions each: actual private app and
dedicated datasource, backend assigned member/location scope, marked history fixtures,
four forbidden mutations denied with rollback, fresh login, scoped selector/history,
read-only history, unrelated direct-link denial with navigation and unchanged
donations/audit/original 137-cent cash fixture. Earlier fixture failure rolled back;
explicit contributor/member links corrected it without weakening the integrity trigger.

The exact earlier PR52 export bf4cf98a imported into a separate private test app.
Native synthetic connection/binding and seventeen listed pages passed; original clone
retained. Its missing Git-serialized name imported as literal null, then the test clone
was renamed. The staged-name source fix and regression passed locally. After environment loss,
the existing development-only pinned regeneration workflow passed and atomically
published revised JSON/provenance at 77a56e42041c801907361bc9862f27b6cfeb594c.
Named export SHA256 is 6ef048c17d87fd49a24d96636abc9468fcaa2d8c1fe8e794202efce17133b399.
Export contracts and protected collector SQL CI pass; the historical v1.2.0 manifest
checksum guard still fails and remains enforced. PR52 runtimeVerified stays false:
fresh import/browser proof of the revised artifact is pending.

Do not close SignatureGate27 or proceed with MushroomProcess browser implementation
yet. Remaining proof includes administrative boundaries, individual audit actor,
representative location/workflow browser acceptance and revised fresh export repeats.

## Genuine blocker and next executable actions

The Work execution environment became unavailable and its console tools disappeared.
No SSH investigation was attempted. The native background process can continue, but
its outcome cannot be claimed from the last observed state. Restore the Work execution
surface/console, then inspect native controller and guest stage before doing anything
that could duplicate a phase. Continue C preparation/restore; then independent B.

When the console returns, this read-only status command is safe:

~~~sh
sudo python3 - <<'PY'
from pathlib import Path
import json
root=Path('/home/rootedops/test3-clean-guests/candidate-c')
p=Path('/home/rootedops/test3-prepare-clean-c-controller.log')
print(p.read_text()[-1200:] if p.exists() else 'Controller log absent')
for name in ('offline-launch.json','prepare-guest-pid.json','prepare-guest-result.json'):
 p=root/name
 if p.exists():
  x=json.loads(p.read_text())
  print(name,{k:v for k,v in x.items() if k in ('container_id','container_network','guest_nic','backup_read_only','assets_read_only','pid','exited','exitcode','signal')})
PY
~~~

Then inspect private diagnostics locally if a phase failed; do not publish raw
responses, logs, credentials, backup contents or browser traces. Revisit WordPress
cross-app/browser acceptance, Authentik board revocation/document protection/Appsmith
identity, real FUSE lifecycle, internal routing, remaining app behavior and controlled
reboot after restoring execution access. Previous expensive accepted audits need not
be repeated. Do not reboot while the guest controller is active.
