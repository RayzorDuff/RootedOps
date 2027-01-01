# Commerce reboot acceptance

Scope: the [standing authorization](../decisions/commerce-standing-authorization.md) of commerce components, on a disposable virtual machine with synthetic data. No production host, and no test installation that holds recovered data, takes part.

The workflow `.github/workflows/commerce-reboot.yml` runs `scripts/commerce_reboot_ci.py` on manual dispatch only. The VM suite is retained for deliberate reboot/recovery qualification, not as a prerequisite for ordinary pull requests. Run it for a reviewed revision when scheduling reboot acceptance; ordinary regression checks remain in the existing CI suites. It boots an Ubuntu 24.04 cloud image under KVM with its own systemd, Docker and PostgreSQL container, installs the checkout with the production commands and restarts the machine for each case. The result of the exact commit is the check named `reboot`. To dispatch the workflow after the manual-only change is merged:

```bash
gh workflow run commerce-reboot.yml --repo RayzorDuff/RootedOps --ref main
```

Record the tested revision with the acceptance evidence. Production reboot testing and issue closure remain separate operator acceptance decisions.

| Requirement | How it is shown |
| --- | --- |
| Ordinary reboot | Two orderly reboots and a power loss. All nine production units run again, with identical runtime files and the endpoints answering; the Woo scheduler and postage timers stay inactive. Without an enrollment nothing starts |
| Late dependencies | Docker is delayed and the database container started only after the boot service reported that it waits |
| Pauses | `hold`, plain `systemctl stop` and `rollback` across two reboots, then continued |
| Repeated deployment | `deploy_commerce.sh` twice, then a reboot |
| Interrupted deployment | `deploy_commerce.sh` fails after its first change, then power is lost; its timers wait for a successful upgrade |
| Changed settings during an upgrade | `.env` gets another ERPNext key, carrier secret and pickup setting. The upgrade renews the files of four running components, a held one stays off, a repeat changes nothing, a reboot restores them. Switching pickups on is refused before any change. An upgrade that fails after the renewal, followed by a power loss, is finished by the next one |
| Changed policy, credential, target | Edited policy and `.env` value; database files replaced by an older copy without a fence |
| Backup and restore | Reboot during the backup's writer fence, with a pause made meanwhile; `fence` across reboots, refused activation, release and new activation |
| New and copied host | The disk on another machine serial and network address starts nothing; the original continues |
| No duplicates | Workers append each payment, stock, email, label and tracking operation to a file outside the database. After all cases every operation is present exactly once |

`tests/test_commerce_standing.py` covers the same rules and further failures, such as damaged records, reinstalled systems, missing serials and interrupted writes, with a simulated systemd.

## Limits

- The workers' programs are replaced by synthetic ones through systemd overrides; the units, conditions, projections, markers and timers are the repository's. The idempotency of the real workers is covered by their own suites and is unchanged.
- The WordPress comparison during stock activation is replaced. Waiting for WordPress is covered by the simulated tests only.
- `backup/restore-stack.sh` is not run in full. The case uses its fence command and a replaced database volume.
- The provider's behavior is not tested: that a server keeps its serial number over maintenance, and that a copy gets another one, has to be observed on the provider. If the serial changed, commerce would stay off with a reason. If a copy reported the same serial, it would not be recognized as a copy: check `/sys/class/dmi/id/product_serial` on both before you rely on this.
