# Coordinated integration closeout

RootedOps merged production compatibility baseline: `e79850870ebe93206a89c22272eaca6cbcdb6527`, version **1.5.45**. #167 merged at e751455004c4d1b61c661858b98943ffa4849b24; #174 merged at e79850870ebe93206a89c22272eaca6cbcdb6527. Operator verified all four final main CI workflows and installer tests. #175 and #98 are closed with evidence. Operational production checkout remains deliberately unchanged.

## Remaining repository reviews and merge order

| PR | Exact reviewed head | Dependency / status at preparation |
|---|---|---|
| SignatureGate #52 | 2bc35513074909f5e44a39d01b67fb2e3c7446be | Merged main incorporated; current-head preparation CI 47136854871 passed |
| SignatureGate #53 | a041324c3d915b8bd9efb60553502e78c4846999 | Incorporates that #52 head; preparation CI 47138953551 and manifest CI 47138953586 passed |
| MushroomProcess #132 | bc856327201cd74ddc6b3cef3807c4ab7e86ab92 | Documentation-only, independent; application baseline remains a914b993861b073e5f39e88c9dc6d92ea31af90e |
| RootedOps #179 | Record final reviewed PR head before merge | Coordination docs and fixture-only portability fix; independent, does not block production deployment |

The operator may merge the documentation PRs independently; **SignatureGate #52 must precede #53**, both using merge commits. No PR has been merged by this session. Before each merge, require successful checks and compare the current head to the exact reviewed hash. If it moved, stop and review. After #52 merges, #53 may acquire new merge-base checks; wait for GitHub to confirm mergeability and current-head checks again.

```bash
gh pr checks 52 --repo RayzorDuff/SignatureGate --watch
gh pr merge 52 --repo RayzorDuff/SignatureGate --merge --match-head-commit 2bc35513074909f5e44a39d01b67fb2e3c7446be
gh pr checks 53 --repo RayzorDuff/SignatureGate --watch
gh pr merge 53 --repo RayzorDuff/SignatureGate --merge --match-head-commit a041324c3d915b8bd9efb60553502e78c4846999
gh pr checks 132 --repo RayzorDuff/MushroomProcess --watch
gh pr merge 132 --repo RayzorDuff/MushroomProcess --merge --match-head-commit bc856327201cd74ddc6b3cef3807c4ab7e86ab92
# For #179 use the final reviewed head supplied in its closeout, not a dynamic unreviewed head.
gh pr checks 179 --repo RayzorDuff/RootedOps --watch
```

## Pinned deployment package

- RootedOps: `doc/deployment/README.md`, `manifest.json`, and this closeout at the reviewed #179 head. Common exact discovery, backups, SQL invocation, service prerequisites, approval/stop conditions, ordered activation and rollback commands.
- SignatureGate: `docs/deployment/README.md`, `manifest.json`, `readonly.sql` at **a041324c3d915b8bd9efb60553502e78c4846999**. Thirteen candidate migration hashes (historical twelve plus Givebutter address), two workflow identities, source-equivalence and existing Git-connected application procedure.
- MushroomProcess: `doc/deployment/README.md`, `manifest.json`, `readonly.sql` at **bc856327201cd74ddc6b3cef3807c4ab7e86ab92**. Fourteen candidate migration hashes, three workflow inventories, canonical Appsmith artifact and production ledger/064 reconciliation.

Use the immutable commit links when reviewing; record eventual merge SHAs separately. The inventory is not an executable apply-all manifest and makes no production-discovered claim. Initial production read-only commands are Gate A of README.md; all mutations are Gate C and require the operator's explicit deployment approval.

## Validation and native evidence disposition

SignatureGate export remains byte-identical SHA256 `ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370`; reviewed source 9892be1b1b5615dde94efe011ce570ed73509618 equals merged Appsmith master a4550b04b955b74a993334a8ccd0456d59a3be1f across the whole tree. Only current provenance changes; historical evidence/checksums remain intact. #53 e2e and SQL sources are unchanged from accepted afdd36126d07eceae9a07921bc5e734fb06e6166. Existing browser, audit-actor, authorization and private failure proofs remain valid; no native rerun is justified by this reconciliation. Protected collector PostgreSQL CI runs all three preparation jobs. Local export/rebind/inventory/paper/historical/evidence/permission regressions, five e2e safety/private-app/execution tests and release validation pass. This does not claim new native application or production acceptance.

MushroomProcess canonical `appsmith/MushroomProcess.json` remains SHA256 `53036e3bbe61ddbb3c93f00d30427ef75ec87630f108996933d324815c36493d` at a914b993861b073e5f39e88c9dc6d92ea31af90e. Ten selected existing fulfillment Appsmith/n8n smoke scripts pass. No runtime change or repeated full browser integration trial is part of the docs PR.

RootedOps installer runtime/security code is unchanged. Three explicit fixture chmods remove inherited-umask dependence; the 13 existing regressions plus a new group-writable-path rejection test pass under both 0002 and 0077. CI runs both umasks. Release validation, nine Authentik release checks, all three manifests' source hashes (16 + 18 + 4), workflow YAML and documented Bash syntax pass. This test correction requires no new native installation, authentication or Linode bootstrap and is not a deployment gate.

## Precisely what remains for the operator

1. Review/merge the remaining PRs in the order above; no automatic production update follows.
2. Run private read-only production discovery. Resolve actual migration trackers, effective function/schema/ACL state, application/workflow identities and active versions, production credential destinations, ERP installed source fingerprints/site, exact WordPress runtime/configuration and editor access. Unknowns stop mutation.
3. Approve a maintenance window and verify private backups by isolated restore before selecting missing-only migrations. Preserve all existing receipts and take no synthetic fixture actions on production.
4. Approve any necessary schema/grant changes, then existing-identity n8n updates with production bindings. Verify MP inventory contracts/location scopes before SG consumers. Keep paper payload retention disabled and NocoDB selected for new uploads; preserve Drive links and shared credentials.
5. Approve MP's supported identity-preserving canonical-JSON update and SG's existing Git application master pull, preview and Deploy. Stop if MP import would change identity or SG editor access remains broken. No SG JSON replacement.
6. Accept production with read-only metadata/navigation/role checks and observe existing receipts, without real transactions, inventory movements, signatures or messages. New end-to-end mutation acceptance needs an isolated fixture or separate explicit approval.

#27's representative SignatureGate harness proof is already closed; do not reopen it for promotion. Keep separate release/runtime acceptance gates open. Keep RootedOps #160 open through supervised global→grouped adoption and #166 open for historical effective configuration and end-to-end commerce requirements. MP browser→n8n→PostgreSQL full mutation acceptance remains separate; USPS/Clover activation and OrgWorks #178 are excluded.
