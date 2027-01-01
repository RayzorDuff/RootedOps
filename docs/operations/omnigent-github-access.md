# Interim repository-specific GitHub SSH access

Part of [AgentWorks](../engineering/specifications/agentworks.md), the RootedOps AI worker subsystem.

Use this standalone operator helper when a new repository is approved for one or more native Omnigent accounts. It prepares local deploy-key access only; it does not change GitHub permissions, create a project/session, start Omnigent, or authenticate the GitHub CLI. It can be used independently of an Omnigent component rollout.

## Repository identity after the BookWorks federation

Historical links and authorization examples that predate the federation refer to the repository now named `RayzorDuff/BookWorks-Legacy`, not the newly named generic engine. Historical files under `docs/engineering/archive/source/` and `releases/archive/` retain their original wording as evidence. Confirm the current repository name, stable ID, visibility and explicit authorization before using a command; no legacy grant is implied. Replace `OWNER/REPOSITORY` in the examples with the approved target.

## Prepare a new repository

From an updated RootedOps checkout, as the trusted operator, select only the authorized workers and repository. Use the actual GitHub owner/repository spelling (without a URL or .git suffix). If a worker needs read-only access, omit `--write`. This flag changes the printed registration instruction only.

```bash
repo=OWNER/REPOSITORY
sudo -v
for worker in ai-edanks ai-dank ai-rooted; do
    sudo -n -H -u "$worker" -- python3 - prepare "$repo" --apply --write \
        < scripts/omnigent_github_access.py || break
done
```

The script travels on stdin, so the operator does not have to grant the workers access to the production RootedOps checkout. No root-owned worker keys are created. Each successful preparation prints the deploy-key title, GitHub settings link, whether write access is requested, and the **public key** only. At that link choose **Add deploy key**, paste the title and public key, and enable write access only for workers approved to publish task branches. Repeat for each authorized worker. Do not paste private keys, credentials or raw SSH configuration anywhere.

The helper generates a separate Ed25519 key per worker and owner/repository, prepends a scoped SSH alias with strict host-key checks and no agent forwarding, and adds canonical SSH, HTTPS and ssh:// Git URL rewrites (with .git suffix). The remote can still be specified using its normal canonical URL. Existing key pairs are checked rather than rotated, existing unrelated aliases/routes remain intact, and repeated preparation does not duplicate settings. A keypair retained after an interrupted preparation is safe to reuse on retry. It does not trust or alter host keys; ensure github.com host keys were independently verified and provisioned before remote verification.

Legacy per-repository aliases such as `github-mailflow` and their routes are not adopted, renamed or replaced. If an exact canonical route already exists, a wildcard SSH identity conflicts, or a Git rewrite is empty, preparation refuses instead of silently taking over another repository's identity. Review the existing configuration as the affected account. In particular, an empty insteadOf value could redirect unrelated repositories; remove only a confirmed unintended entry and never unset all URL rewrites indiscriminately.

## Verify after GitHub registration

```bash
repo=OWNER/REPOSITORY
sudo -v
for worker in ai-edanks ai-dank ai-rooted; do
    sudo -n -H -u "$worker" -- python3 - verify "$repo" --push-dry-run \
        < scripts/omnigent_github_access.py || break
done
```

The verification checks the effective identity and all three canonical URLs, then performs a read of the remote default HEAD. Write verification optionally creates a disposable account-owned clone and uses `git push --dry-run`; it does not create a remote branch and does not prove permission to bypass branch protection. Omit `--push-dry-run` for a read-only worker. A failure is not recorded as successful access; check repository registration, access permissions, actual canonical URLs and verified host keys. An empty Git repository has no HEAD to verify. Do not use another worker's temporary checkout or set a broad Git safe.directory exemption.

For a local-only key presence check, run the helper with `inventory OWNER/REPOSITORY`. Inventory distinguishes prepared keys from unknown remote access.

## Boundaries

This is the interim manual SSH deploy-key route, not the GitHub App broker (#317). Deploy keys do not authenticate `gh` or establish issue/PR write authorization. Verify API access separately before assigning issue operations. No personal token, app key, private SSH key, remote credential, or live configuration is committed by this utility. Longer-term GitHub App authentication, task authorization and session lifecycle remain separate from this procedure. Retire legacy deploy keys only after replacement access is independently qualified and explicitly approved.
