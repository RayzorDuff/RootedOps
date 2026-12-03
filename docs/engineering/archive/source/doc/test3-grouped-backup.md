# Generated Test3 backup rehearsal

Use the existing `backup/backup-stack.sh` from this development branch. It supports
both global and grouped capture of the existing marked Test3 deployment; no
production installation, recurring cron or original backup is changed.

## Source and destination guards

`BACKUP_TEST_DEPLOYMENT` must name the generated directory with TEST_ENVIRONMENT
and an isolated-full-test receipt for -test3. All five generated project names
must match the established clone. Actual managed containers are selected by exact
Compose project/service labels, including stopped services; unrelated synthetic
E2E containers are excluded. Generated networks and actual attachments must remain
internal and project-owned, and published ports must be loopback-only.
Every actual bind source must exist before capture. After restoration, generated
YAML may have corrected mappings while an older stopped container still records
the original host paths. Reconcile that stopped container with the verified recovered
payloads and retain its data volumes before rerunning; do not create empty fallback
directories at old production paths.

Tests require explicit SKIP_BACKUP_PRUNE=true, a test3-global/test3-grouped prefix
and a canonical :local: destination under a dedicated test3-backups directory.
No remote configuration is required for this local rclone backend. Explicit
command-line destination/prefix/staging controls take priority over the private
source environment. Existing production capture defaults remain unchanged.

## Operator execution

Run from the reviewed development checkout. Preserve private logs and original
container states before execution. Confirm host identity, capacity and absence of
host-side recurring/external writers. Server network isolation does not suppress
host-side jobs. Keep Appsmith E2E and its separate database outside the backup.

```sh
umask 077
BACKUP_TEST_DEPLOYMENT=/home/rootedops/RootedOps/.test-deployment \
BACKUP_SOURCE_ROOT=/home/rootedops/RootedOps \
BACKUP_QUIESCE_MODE=grouped \
SKIP_BACKUP_PRUNE=true \
BACKUP_PREFIX_OVERRIDE=test3-grouped \
BACKUP_REMOTE_ROOT_OVERRIDE=:local:/home/rootedops/test3-backups \
LOCAL_STAGING_PARENT=/home/rootedops/test3-backup-stage \
bash backup/backup-stack.sh
```

Capture a global comparison with identical source/state and `global` mode plus
`test3-global` prefix. Neither capture starts previously stopped applications.
Optional Authentik and MailFlow groups retain the existing full format-2 contract.
The derived ERP image must be recorded as derived and exported if unpublished.

The checksummed manifest records capture mode and whether the source is test-only;
meta/backup-mode.txt and meta/quiescence.tsv retain independent mode/timing data.
Timing spans stop_begin to start_end and measures container interruption, not
application readiness. Sample native HTTP health and SQL availability separately.
Compare only equivalent sources and running states; report missing observations.

For the two successful local captures, run `scripts/compare_test3_sql.py` with
their directories and `--report` pointing to private evidence. It refuses differing
source container/image/running identities and requires one marked grouped and one
marked global format-2 capture. It compares unordered SHA-256 row multisets from
PostgreSQL COPY and complete MariaDB INSERT tuples, including multiline quoted
strings. Row contents are never printed. Changed table names/counts remain explicit
in the private report and require classification. MariaDB tables without INSERT
rows are outside this comparison; it does not validate schema equivalence, volume
contents or independent restoration. Preserve those separate acceptance gates.

`BACKUP_TEST_FAIL_GROUP=operations` injects a failure immediately after that
isolated group is stopped, before SQL/file capture. The existing EXIT trap must
resume only previously running containers and no successful copy/pruning may run.
Keep the private command log and external state monitor because failed staging
is removed by the normal cleanup trap. Failure injection is refused without the
explicit marked test deployment. Other fixture tests retain archive/restart/drift
failure coverage; these are distinct from native runtime evidence.

## Independent restoration

Candidate B remains the original input. Its source Git revision alone does not
independently prove grouped mode: inspect its original capture log/provenance.
New Candidate C must come from a successful new grouped capture, with checksums,
image identities, full inventory and a passing independent restore.

The current full restorer refuses any Docker host with existing containers. Do
not bypass that prerequisite on Candidate A's host. An additional clean target
is required for B/C recovery unless separately reviewed tooling establishes an
equally strong independent boundary. Leave B/C acceptance explicitly pending
when no such target is available; never overwrite Candidate A to obtain it.

For a separately booted clean guest with its own Docker daemon and no network,
preload the verified image archive, then use `full_restore.py --prepare-images
--offline-image-cache`. This optional path requires each cached image's exact
manifest config ID and OS/architecture/variant. It never pulls a registry image.
The existing empty-host, checksum, marked test environment and internal-network
guards still apply. Preloading images does not create application containers.
Guest bootstrap must finish before attaching recovered inputs; mount those inputs
read-only and remove guest networking before restoration. A prepared guest is
not a passing independent restore: record actual import and functionality results.

## Adoption and rollback

Keep PRs unmerged. Review #168 recovery prerequisites, #167 WordPress and #169
private upstreams independently. PR #171 includes all of #162 and supersedes it;
#162 was closed unmerged with its branch preserved and #171 now targets main.
PR #172 adds the isolated WordPress cron guard on top of #168. Reconcile phase
VERSION/CI entries when branches are combined, preserving all tests. Do not enable
grouped production cron until native capture/failure and independent restore plus
cross-application consistency acceptance pass. Existing global production mode
is the rollback. Retain original inputs and Test3 until operator review; no prune,
volume deletion, credential rotation or test-host destruction is part of this run.
