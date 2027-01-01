# Retiring personal GitHub credentials from worker accounts

Do this only after the [GitHub App broker](omnigent-github-app.md) has passed live qualification for that account, and with operator approval for each step that removes something. Never print, copy or paste a token value.

## 1. Inventory

As the worker account. These show where credentials are, not their values.

```bash
gh auth status                                        # account and scopes; token is masked
ls -l ~/.config/gh/hosts.yml ~/.git-credentials ~/.netrc 2>&1
git config --global --show-origin --get-regexp 'credential|insteadof|sshcommand'
env | cut -d= -f1 | grep -E '^(GH_|GITHUB_|GIT_)'
systemctl --user show-environment | cut -d= -f1 | grep -E 'GH_|GITHUB_|GIT_|SSH_'
grep -lE 'GH_TOKEN|GITHUB_TOKEN|GH_CONFIG_DIR' ~/.profile ~/.bashrc ~/.bash_profile 2>/dev/null
ssh-add -l
ls ~/.ssh/*.pub; grep -E '^(Host|[[:space:]]*IdentityFile)' ~/.ssh/config 2>/dev/null
ls ~/.local/bin/gh 2>&1
```

Also review, without copying values: GitHub entries in MCP server or connector settings of each harness (`~/.claude.json`, `~/.codex/config.toml`, the OpenCode and Antigravity settings), connectors linked to the model account, `~/.omnigent/config.yaml`, desktop keyrings, and copies of `hosts.yml` under other `GH_CONFIG_DIR` paths.

## 2. Confirm nothing depends on them

- In Omnigent, no session for this account is running or waiting.
- Every unfinished workspace of this account is migrated, finished or explicitly abandoned. Work on a deploy-key remote or relying on the personal `gh` login is a dependency.
- Scheduled jobs and services of the account do not call `gh` or `git` against GitHub: `crontab -l`, `systemctl --user list-timers`.
- Session web features that show pull requests use the host's `gh`; unmanaged sessions lose them after logout.

Stop here if anything still depends on a credential. A session active on 2026-12-25 (BookWorks on `ai-rooted`) used both the deploy key and the personal login.

## 3. Invalidate and remove the GitHub CLI login

Check first whether the same `hosts.yml` was copied to another account or machine: revoking its token signs those out too. Choose one:

**Revoke this token only.** GitHub's [credential revocation API](https://docs.github.com/en/rest/credentials/revoke) accepts OAuth tokens without authentication and notifies the owner. GitHub describes it as meant for exposed credentials, and it cannot be undone. The token goes from `gh` straight into the request:

```bash
gh auth token --hostname github.com | python3 -I -c 'import json,sys,urllib.request
body=json.dumps({"credentials":[sys.stdin.read().strip()]}).encode()
req=urllib.request.Request("https://api.github.com/credentials/revoke",data=body,method="POST",
    headers={"Accept":"application/vnd.github+json","User-Agent":"credential-retirement"})
print(urllib.request.urlopen(req,timeout=30).status)'
```

`202` means accepted, not proven revoked: check the account's security log on GitHub.

**Revoke the whole GitHub CLI authorization.** On GitHub: Settings, Applications, Authorized OAuth Apps, GitHub CLI, Revoke. Expect this to end every `gh` login of that GitHub user on all machines, including the operator's own, which must then log in again.

Then, as the worker account:

```bash
gh auth logout --hostname github.com
```

Logging out alone only deletes the local copy.

## 4. Remove other sources

Delete or unset each further source found in step 1. Revoke any personal access token it held at GitHub under Settings, Developer settings.

## 5. Verify

```bash
gh auth status                                  # not logged in
git ls-remote https://github.com/OWNER/PRIVATE_REPOSITORY    # from an unmanaged directory: fails
```

Then, in a new managed Omnigent session, repeat qualification rows 2, 3, 10 and 17. Operator accounts keep their own logins and are not changed by this procedure, unless you revoked the whole authorization.

## 6. Retire deploy keys last

Only when no workspace on any account uses them: delete the account's keys under each repository's Settings, Deploy keys; remove their `insteadOf` rules and `~/.ssh/config` aliases; delete the key files; then run `git ls-remote git@github.com:OWNER/NAME` to confirm it fails. Stop issuing `rootedops-gh` leases.
