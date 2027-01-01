# Temporary GitHub CLI access for worker issue review

Part of [AgentWorks](../engineering/specifications/agentworks.md), the RootedOps AI worker subsystem.

This is an operator-run, bounded interim mechanism for #317. It does not replace
the existing SSH deploy-key helper. The task-bound
[GitHub App broker](omnigent-github-app.md) is its replacement once deployed and qualified.
No live credentials or app installation are supplied by this repository.

## One-time setup

Create or reuse a dedicated private GitHub App owned by RayzorDuff, with no
webhook and repository permissions Metadata (read), Contents (read), Pull
requests (read/write), Checks (read/write), Actions (read or read/write),
Issues (read/write). Give it no other unnecessary permissions. The operator
may select individual repositories or all repositories under RayzorDuff.
The grant defaults to read-only even when the App has write grants.
Record its numeric App ID and installation ID. Transfer its
private key to the operator securely and install it root-owned, mode 0600,
under a root-controlled directory, for example
`/etc/rootedops/github-app/private-key.pem`. Do not store it in Git, a worker
home or chat. Never substitute a personal access token.

Install the GitHub CLI at /usr/bin/gh using the operator's package manager.
Review the source, pin the approved commit, and install a root-owned copy of
scripts/omnigent_gh_access.py at /usr/local/libexec/rootedops-gh-access.py,
mode 0755. Create /usr/local/bin/rootedops-gh as a symlink to that file;
do not overwrite an existing unrelated executable.

## Review lease

Run the following Bash as the operator, replacing the two numeric IDs with
the actual App and installation IDs. Use repeated --repo flags for a fixed
repository scope or --all-repositories for an explicitly authorized all-repo
installation (including future repositories owned by RayzorDuff). Never mix
these modes. Fixed scopes are permitted on both installation types.

```bash
sudo systemd-run --unit=rootedops-gh-review --collect \
  /usr/local/libexec/rootedops-gh-access.py grant \
  --app-id APP_ID --installation-id INSTALLATION_ID \
  --private-key /etc/rootedops/github-app/private-key.pem --hours 8 \
  --repo RayzorDuff/RootedOps=1181681700 \
  --repo RayzorDuff/MushroomProcess=1071669197 \
  --repo RayzorDuff/SignatureGate=1125355028 \
  --repo RayzorDuff/SignatureGate-Appsmith=1392706555 \
  --repo RayzorDuff/tymeslot=1466958922 \
  --repo RayzorDuff/mailflow=1478115242
sudo journalctl -u rootedops-gh-review -n 30 --no-pager
```

The historical BookWorks repository (ID 1290343559) is now BookWorks-Legacy. Do not grant access to it merely because its former name appears in an example. Add only explicitly authorized repositories, using their verified current IDs.

For an all-repository review, replace the entire list of --repo flags above
with `--all-repositories`. The service validates the installation owner and
App ID, then verifies the returned token permissions and paginated repository
inventory before releasing any leases. The service grants read-only access to
ai-rooted, ai-dank and ai-edanks.
It validates actual repository IDs and permissions before releasing tokens,
refreshes them every 40 minutes and stops at the stated deadline. Test:

```bash
for account in ai-rooted ai-dank ai-edanks; do
  sudo -iu "$account" /usr/local/bin/rootedops-gh api \
    repos/RayzorDuff/RootedOps --jq .full_name || break
  sudo -iu "$account" /usr/local/bin/rootedops-gh issue list \
    -R RayzorDuff/RootedOps --limit 3 || break
done
```

Also verify the command from the actual Omnigent session before assigning work.
Use rootedops-gh, not bare gh; the latter retains its old authentication.
For REST use rootedops-gh api, with pagination where needed.

After Claude produces an evidence-based proposed closure list and the
operator approves it, stop the service and repeat the grant command with
`--issues-write-account ai-rooted` and a short lease duration, for example
`--hours 2` instead of 8. For other authorized development tasks use
`--pr-checks-write-account ACCOUNT` or `--actions-write-account ACCOUNT`
to grant pull-request/check writes or Actions writes, respectively. Each
flag can be repeated for multiple workers. These are GitHub permission
categories, not per-command or per-issue allowlists: PR write may permit
merges depending on repository protections, check write can publish checks,
and Actions write can affect workflow runs. No contents write or repository
administration is granted by this script. Never fabricate test results or
merge/deploy without explicit operator authorization.

Stop access as soon as the review is finished:

```bash
sudo systemctl stop rootedops-gh-review
```

The service removes local leases and attempts to revoke all issued tokens.
If killed abruptly or GitHub is unreachable, previously copied tokens can
remain valid until GitHub's expiry (at most about an hour from issuance).
Workers can read their own bearer token, and sessions on the same Linux
account share access. This is not session isolation or a credential
exfiltration barrier. Existing SSH write access is independent. The app
private key stays root-only. This mechanism has offline tests; exercise
selected-repo access, denied writes, cross-account isolation and revocation
on a real installation before treating it as accepted.

Do not commit private issue exports, secrets or unsanitized logs.
