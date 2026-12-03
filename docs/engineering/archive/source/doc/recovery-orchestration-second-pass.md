# Interruption and failure review — December 2, 2026

Issue #175 / draft PR #176. Repository work only. Production and active native
Test3 recovery were not accessed. No recovery implementation from a predecessor
was copied or modified. PR #174 remains optional operator tooling.

## Findings and disposition

| Area | Second-pass result |
| --- | --- |
| Controller locks / stale in-memory state | Fixed: reread and validate persisted state **inside** controller lock; a preconstructed controller cannot replay phases completed by another controller |
| Target locks / receipt visibility | Fixed: inspect cannot announce completion while target mutation flock remains held, even after atomic receipt publication |
| Atomic state and receipts | Existing fsync + replace for state, exclusive linked receipts + directory fsync retained; existing evidence never overwritten |
| PID reuse and reboot | Existing PID/start ticks/boot ID and zombie rejection retained; stale birth identity cannot prove a live worker; missing receipts block replay |
| Dispatch / lost replies | Attempt saved before dispatch, then receipt reconciliation; uncertainty blocks, with no mutating retry |
| QGA reconciliation | Existing sync-delimited RPC and reaping only each status query's own PID retained; long worker PID never reaped by controller |
| Worker after controller death | Existing detached local/QGA work continues; real-process interruption regression retained; completion now includes release of target mutation lock |
| Sequential guests across runs | Fixed: host-wide flock plus **durable** reservation independent of state-root path; controller death/reboot does not allow another run to start a guest; release requires saved shutdown receipt and observed stopped pinned container |
| Guest reboot lifecycle | Fixed: reject Docker restart policies other than `no`; no systemd restart or boot enablement; explicit reconciliation required |
| Host resource pressure | Fixed: before first guest start require positive Docker memory limit and MemAvailable >= that limit + 512 MiB; guest resource checks remain separate; refused launch preserves prepared guest |
| Startup time | Guest-ping default increased from 300 to 1800 seconds, configurable 1–86400; shutdown default 300 seconds. HTTP readiness can wait 1800 seconds within each of at most three read-only attempts |
| Source and target identity | Existing exact source tree, input digest/stat checks, unique machine IDs, pinned container/mounts, actual routes/networks and marked environment retained; duplicate QGA endpoints rejected and actual Docker port bindings checked independently of generated YAML |
| Partial restoration / prepared images | Existing failed restore/RESTORE_STARTED guards retained; failed DB initialization is `restore_failed_preserve_partial_target`, never a readiness retry. Image success remains independently visible |
| Safe boundary stop | Existing between-phase STOP semantics retained; startup becomes an explicit once-only phase after stopped-writer audit. Boundary stop never means worker rollback or guest shutdown |
| Systemd | Finite Type=exec, Restart=no, KillMode=process retained; helper interruption targets only a verified main controller PID while its worker is observed running |
| Private diagnostics | Private directories 0700/files 0600 retained; new adapter logs remain private; only assertion counts/scopes exported |
| Truthful acceptance | Contract-only receipts cannot pass application gate; HTTP-only application hooks are rejected by plan validation. Nine named application scopes, three executable native probe paths; missing fixtures remain prerequisites |

A reservation remaining after failure is deliberately conservative. Do not delete
it merely to launch another guest. First inspect its exact run/container, the
private worker receipts and actual stopped state. Failed restored environments,
disks, prepared images and original inputs remain preserved. This review adds no
automatic recovery-operation retry or destructive reclamation path.

## Integration dependencies observed

| PR | Head inspected | Dependency |
| --- | --- | --- |
| #168 | `0ccf8d0b130dd7eae687e33df6d0385707ce163c` | Independent audit, recovery prerequisites and ERP archive/source-site corrections; required |
| #171 | `a02a08e06a7a825681565be2b365b8ae7fd81e92` | Exact offline images and generated/grouped backup work; required |
| #169 | `d76db0ec66ab8451dfe1199bd9cfd5560d8af2f6` | Private routing when those acceptance paths are used |
| #172 | `89781c5049bf23706c6b063cfc0e3b1f9c854017` | WordPress cron isolation; required for that application scope |
| #174 | `c2bd69017e4486915bd24ab8366a73a638eec174` | Optional native operator tools; no controller dependency |

WordPress runtime/commerce also needs #167's existing scripts. SignatureGate,
SignatureGate-Appsmith and MushroomProcess fixtures need separately pinned repo
revisions. The main-based PR #176 does not include those runtime dependencies.
Native Codex's current integration may contain newer unmerged ERP initialization
corrections: review that final checkpoint after B/C finish, and land restorer
corrections in #168 or the appropriate predecessor. Do not copy them into #176.
The MariaDB temporary-start/credential setup timeout is a restore failure, not a
reason to repeat full restoration. Failed ERP volumes must remain preserved.

Keep phase version entries from all predecessors when constructing the clean
integration branch. No merges/tags/deployments are performed by this review.

## Validation and adoption

The Linux workflow runs both original interruption tests and second-pass/adapter
contracts, compiles the Python scripts, checks the native helper's shell syntax
and checks whitespace. The separate Fresh host workflow continues existing
recovery regression/fixture checks. Local socket restrictions skip one original
QGA Unix-socket test; Linux CI is authoritative for that case.

See [adapter coverage and contracts](recovery-application-adapters.md) and
[future native procedure](recovery-orchestration-native-acceptance.md). Passing
repository tests permits review of the branch; it does not establish integrated
native readiness. The native procedure remains blocked on completion of active
B/C work, a reviewed synthetic full recovery bundle, two independently identified
clean guests, explicit isolated startup hooks and the application fixtures listed
in the matrix. No native success is inferred from existing Test3 evidence or mocks.
