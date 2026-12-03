# OrgWorks continuation

Issue #178. Worktree `/home/rootedops/RootedOps-OrgWorks`, branch
`feature/178-orgworks`, based on main `d917417`. The clean worktree is
separate from the recovery and integration worktrees.

## Test3 inventory

The host reports localhost, runs commands as rootedops, and has the Test3
private relay units and recovery container inventory. Inventory recorded 6 CPUs,
11 GiB available RAM and 76 GiB available on /. Docker inventory is available
through sudo. Candidate B/C offline containers are retained and stopped. The
Candidate A service replicas, WooCommerce fixture and SignatureGate test stack
include running services. Retained backup/evidence directories include
`test3-backups`, `test3-clean-guests`, and `test3-orchestration-dec03-verified`
under /home/rootedops. No qemu/restic/rclone/rsync process was visible at the
inventory point. Treat all existing services, volumes, snapshots and files as
owned by their respective projects. Configuration inspection uses repository
templates and image metadata, without reading restored secret values.

## Coordination

Reviewed #178, #139, #144, #134, #163, #177, #149, #150, #151, #160 and #175.
MailFlow branch `origin/feature/144-mailflow-custom-images` at `61ec826`
contains the current image preservation candidate. Its release notes separate
multi-Google OAuth from upstream managed mailbox PR #2. The director tool is
present on that branch. Keep it in place and integrate through reviewed
interfaces as changes land. No predecessor branch merge is needed for the
ledger. Grouped backup and orchestration work remains on its own branches.
Review the live release API and recovery contracts again before writing shared
deployment integration.

## State

Inventory complete. The architecture and lifecycle implementation follow in
reviewable commits. No application deployment or production mutation performed.
