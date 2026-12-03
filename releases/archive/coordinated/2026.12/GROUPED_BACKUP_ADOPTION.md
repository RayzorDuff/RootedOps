# Recurring grouped backup adoption — review required

Implementation and independent Test3 A/B/C restore acceptance are complete. Supervised production bundle 20261203-185614 passed remote verification (74 files, zero differences). Operator-supplied timer evidence records stops at 18:56:14 UTC, last writer completion at 18:56:16, operations capture beginning 18:58:21, remote verification at 19:23:41 and restart at 19:23:43. This is accepted handoff evidence; private raw host logs were not accessed here.

Recurring adoption is pending. The source script loads private .env and preserves an explicitly supplied BACKUP_QUIESCE_MODE override. It does not install the host scheduler. Historical host evidence says operator-owned cron; later staging docs identify 07:30 UTC. Neither is proof of today's exact crontab/timezone. Inspect rather than install a guessed schedule.

The release adds BACKUP_FENCE_COMMERCE_TIMERS=true, default false. With this enabled backup-stack holds its existing host lock, stops only active dank-customer-sync.timer and dank-woo-stock.timer, waits up to BACKUP_COMMERCE_DRAIN_SECONDS (default 300) for both corresponding oneshot services to become inactive with successful Result, and fails before SQL/files if writers fail or do not drain. It never kills in-flight writers. EXIT/INT/TERM cleanup resumes paused containers before restoring only previously active timers, including after publication failures. Existing image-plan-only mode does not fence timers. Isolated test profiles reject host timer fencing.

It preserves drift detection, remote verification, retention and global backup mode. Fencing does not prove absence of all external writers. Operator must exclude manual sync invocations and review remaining external writers/cross-group dependencies. Inspect service units to confirm they are oneshot tasks, not persistent workers. There is no globally atomic snapshot across groups. SIGKILL, host power loss and systemd auto-restart policy require manual state reconciliation; traps cannot run after a hard kill.

## Read-only host preflight

Run as the existing backup owner in the existing operational checkout. Keep all private output local:

```bash
cd "$HOME/RootedOps"
git status --short
git rev-parse HEAD
crontab -l
sudo systemctl list-timers --all
sudo systemctl cat dank-customer-sync.timer dank-customer-sync.service dank-woo-stock.timer dank-woo-stock.service
sudo systemctl show dank-customer-sync.timer dank-woo-stock.timer -p ActiveState -p Unit -p NextElapseUSecRealtime
sudo systemctl show dank-customer-sync.service dank-woo-stock.service -p ActiveState -p Result -p Type -p Restart
```

Confirm the real scheduler user, command, working directory, time/timezone, sudo privileges, systemd oneshot behavior and natural service exit. A reviewer must confirm the fixed timer/service names match. Do not disclose raw unit environment/configuration.

## Reviewed activation after merge approval

Do not run until the release backup change has operator approval and unit review passes. Update the operational checkout through the existing deployment workflow to the reviewed release commit; retain d917417c4cc2c79a88a79efe2ce55e62cfa12e93 and the private .env rollback copy. With the checkout clean and no backup active, run:

```bash
cd "$HOME/RootedOps"
python3 - <<'CONFIG'
from pathlib import Path
import os, re, shutil, tempfile
p = Path('.env')
if p.is_symlink() or not p.is_file():
    raise SystemExit('Expected private regular .env')
backup = Path('.env.before-2026.12-grouped')
if backup.exists():
    raise SystemExit('Preserve existing rollback copy; review before retry')
shutil.copy2(p, backup)
os.chmod(backup, 0o600)
s = p.read_text()
for key, value in [('BACKUP_QUIESCE_MODE', 'grouped'), ('BACKUP_FENCE_COMMERCE_TIMERS', 'true')]:
    pattern = rf'^(?:export\s+)?{key}=.*$'
    if len(re.findall(pattern, s, re.M)) > 1:
        raise SystemExit(f'Duplicate {key}; reconcile privately')
    s, count = re.subn(pattern, f'{key}={value}', s, flags=re.M)
    if not count:
        s = s.rstrip() + f'\n{key}={value}\n'
fd, name = tempfile.mkstemp(prefix='.env.grouped-', dir='.')
try:
    with os.fdopen(fd, 'w') as f:
        f.write(s)
    os.chmod(name, 0o600)
    os.replace(name, p)
finally:
    if os.path.exists(name):
        os.unlink(name)
CONFIG
```

Keep the existing schedule and backup destination. If the scheduler explicitly overrides BACKUP_QUIESCE_MODE, review and replace that override with grouped while retaining its exact timing, owner, logging and other options; .env cannot override the script's preserved command-line mode. Do not install a second cron entry. The two new settings are read from private .env; no secret values belong in the command or public report.

Observe the first scheduled run. Capture before/after timer states privately; verify both services drained before operations snapshot, all groups restarted, original inactive timers stayed inactive, remote zero-difference verification and final completion. Confirm successful next timer executions and WordPress production verifier. Record backup ID and sanitized evidence in #160, then close it only if all recurring requirements passed. No additional full restore is required solely for formal release preparation.

## Rollback

Disable grouped scheduling by restoring the exact private .env backup (after privately reconciling any intervening edits), or set BACKUP_QUIESCE_MODE=global while retaining timer fencing if approved. Reconcile an explicit scheduler override separately. Leave drift checks and remote verification enabled. On interrupted backup, inspect container/timer state and restart only the timers known active beforehand. Do not overwrite newer databases or recreate healthy containers for version metadata.
