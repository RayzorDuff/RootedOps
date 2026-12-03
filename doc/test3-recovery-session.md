# Test3 recovery and integration session

Session began November 28, 2026 (America/Denver); host logs use UTC.
This record distinguishes repository tests from runtime acceptance. Production
services, DNS, credentials, integrations and main branches remain unchanged.
Original candidate-A and candidate-B directories/checksums are preserved separately.

## Completed gates

| Gate | Evidence |
| --- | --- |
| Test host identity and capacity | Console confirms designated Test3 address; 15 GiB RAM, approximately 285 GiB disk free at start. No containers, volumes or restore markers initially. |
| Candidate A and B integrity | Both original complete SHA256SUMS checks return 0 on Test3. |
| Candidate B provenance | Source commit 75291a1 matches PR #162 staged source; #160 records six grouped captures and 70 verified remote files at 2026-11-28 05:26:04 UTC. Manifest does not independently encode capture mode. |
| Configuration regeneration | Supported operation returns 0 on Test3, preserves prior private configuration and original owner. No bootstrap rerun. |
| Test DNS | All 15 generated service names and the separate SignatureGate/MushroomProcess names resolve to the designated Test3 IPv4; no new legacy-domain records. No TLS/publication performed. |
| Exact candidate-A images | 20 registry images and two archived images recover to all 22 source identities. Private image receipt created; no floating runtime rebuild. |
| Full restore preflight | Generated Compose validation and complete candidate-A --check-only both return 0. |
| Candidate-A archive recovery | Restore returns 0 with 58 payloads recovered and 610 PostgreSQL COPY-table counts matched, including Authentik 230 and MailFlow 41. Restored application writers remain stopped. |
| Synthetic E2E runtime | Separate internal Appsmith/PostgreSQL project starts; guarded systemd loopback relays return HTTP 200 and PostgreSQL accepts connections. Native fixture reset, role denial, durable cash/audit and marker fencing pass. |
| Host repository tests | 18 host recovery, 9 initial Test3 recovery, 4 initial verifier and 40 recovery-bundle tests pass on the Linode. |
| Broader commerce compatibility | 289 tests pass locally, one existing skip; older receipts preserve legacy destinations, new exact Test3 pairs accepted. Latest Test3 recovery suite: 10 pass locally. |
| Isolated WordPress verifier | Six tests pass on standalone PR #167 source. Production hostname check remains strict by default. |
| Grouped branch compatibility | Current main combines into PR #162 development branch without conflicts; 45 bundle tests, shell syntax and diff checks pass locally. |
| SignatureGate source readiness | E2E safety guards: 3 pass. Appsmith source/controller checks, including storage suggestions, pass; this is not browser acceptance. |

## Repository work and adoption order

1. PR #168: guarded regeneration, operator-owned Rallly checkout, new test
   hostname defaults, all-network isolation, optional Authentik/MailFlow logical
   database restoration and original-key validation. Phase version 1.5.38; no tag.
2. PR #167: reproducible Dank WordPress runtime and managed plugins, now with
   explicit isolated verification. Test3 uses #168 first. Combining the two
   initially conflicts only in CI test steps; preserve both test invocations.
3. PR #169: optional guarded test-only private upstream relays and HTTP preflight,
   phase 1.5.39. Depends on #168; native recreation/reboot checks pending.
4. PR #162: grouped producer remains opt-in/draft. Updated against current main;
   do not enable the production recurring mode before independent restore and
   cross-application consistency acceptance.

The test Linode uses an isolated `work/test3-integration` branch combining the
reviewed development sources. No pending PR has been merged into main.

## In progress / remaining gates

- Candidate-A archive restoration has completed. Extended MariaDB counts,
  original-key and image/platform checks passed on the November 29 resumption.
  Forty-one archive trees/bind payloads also pass exact byte/symlink checks.
  Application/security acceptance remains separate.
- Authentik administrative recovery, issuer/callback isolation, board security
  lifecycle and Appsmith CE authorization/individual audit identity are pending.
- WordPress image/runtime/plugin/constant parity, synthetic shipping and
  fulfillment acceptance and Open Order browser behavior remain pending.
- Application endpoint remapping, workflow/mail suppression, health/data counts,
  internal upstream recreation/reboot and disposable FUSE fault tests remain.
- SignatureGate #27 still needs actual repeated Appsmith browser proof and backend
  assertions. MushroomProcess #109 remains gated on that proof.
- SignatureGate-Appsmith #18 is already implemented on master (PR #19); source
  tests pass. Its deployed renderer acceptance remains. #46 is still stabilization,
  not an automatically releasable patch.
- Candidate-B restoration into a separately clean target remains pending.
- New isolated grouped backup is not yet runnable with the producer's hardcoded
  production container names. Add explicit generated-project support before
  execution; use a distinct local/test destination with pruning disabled.

## Private evidence

On Test3, `~/test3-evidence-20261129-041131` contains checksum, DNS, source-test,
regeneration, exact-image, preflight and restoration logs/status. Generated
configuration and recovery receipts remain in the private deployment directory.
No private keys, production records, session artifacts or backup contents belong
in this public record. Any remaining operator-only action will be identified
at the point it is needed; no production deployment or PR merge is authorized.

## Last verified checkpoint and interruption

The earlier extended read-only audit reported an ERPNext MariaDB table-count
mismatch. The November 29 resumption reconciled it: the original count parser
silently skipped native multiline INSERT statements. The corrected streaming
parser and complete target inventory/count audit pass without restoring,
repairing, deleting or replaying application data. Application recovery remains
a separate acceptance gate.

The actual 17-page SignatureGate app imported into the separate synthetic
Appsmith instance and was explicitly made private. Synthetic administrator and
reviewer accounts exist. The initial viewer grant failed because APPSMITH_BASE_URL
was unset. A test-only canonical loopback URL and local Mailpit configuration were
then applied; the viewer grant has not yet been retried. PostgreSQL datasource
configuration remains pending. SignatureGate PR #51 fixes reserved test email
addresses rejected by Appsmith and permits exact Test3 origins. Full browser proof
has not passed, and MushroomProcess browser expansion remains blocked on it.

The guarded relay remained reachable after the synthetic Appsmith container was
recreated (HTTP 200); a deliberate changed-IP test and host reboot are still pending.
At the last host inspection, restored application writers remained stopped;
restored database containers and the separate synthetic E2E stack were running.

Console work was interrupted by automatic approval review reporting a browser
usage limit. The final diagnostic/provisioning command was rejected before
execution. No host operations continued after that rejection. Resume by inspecting
current host state and private evidence before retrying any operation. Production
and both original recovery inputs remain outside the authorized mutation scope.

## November 29 resumed session: count reconciliation

After operator sign-in, LISH confirms Test3 IPv4 `172.234.222.160`, clean
`work/test3-integration` at `8ff4b09`, 239 GiB free and approximately 12 GiB
available RAM. Restored writers remain in Created state; restored SQL servers
and the independent synthetic Appsmith stack are running. No bootstrap or
Candidate-A restoration was repeated. A truncated diagnostic input was rejected
by the shell before Python execution; subsequent commands use clipboard paste.

Source dump line 122 uses a standalone `INSERT INTO ... VALUES` header followed
by tuple lines. Commit `3104c98c05bf6b18843700a73cbba35b3eca1488` fixes the
parser, including quote/escape/nested-expression state and truncated input
rejection. Unsupported row formats fail rather than becoming zero rows.
Commit `cacb06e18b7c5dbe0ad2dfa54eeb113799afde7e` retains all missing/extra
tables and row mismatches privately on failure; failure reports never grant
acceptance. Commit `879f190ff6f3ee18ece86bed3f4d2e342f46bd3b` batches exact
COUNT queries, requiring complete, unique, valid results.

On host integration commit `295f9730a0cfdb68bd689125e1fc394d2df40c7c`, the
corrected read-only Candidate-A audit passes:

| Database service | Source and target tables | Source and target rows |
| --- | ---: | ---: |
| ERPNext | 931 | 52,045 |
| Dank WordPress | 53 | 11,586 |
| Rooted Psyche WordPress | 24 | 1,558 |

All three inventories match with no missing/extra tables or row-count mismatches.
Original local recovery keys, original ERP encryption/database identity and all
22 exact image identities/platforms pass. The existing restore receipt records
610 PostgreSQL COPY table checks; this resumption does not claim a new PostgreSQL
row audit. Private evidence: `~/test3-count-audit-20261129.json` (mode 0600).

Local validation: seven acceptance tests, ten Test3 tests, forty recovery-bundle
tests and release-check pass (the latter suites preceded the streaming/batching
refinements). PR #169's CI conflict was resolved by merging only the development
base, preserving both private-upstream and recovery-acceptance test steps;
merge commit `a5f9cc439d16d17bc536e4e62cd4cc407fa284d3`. No PR merged into main.

The subsequent `recovery_acceptance.py` run with `--volumes` passed, using the same
Candidate-A source, source site `erp.danks.store` and the updated development
branch. Private `~/test3-file-audit-20261129.{json,log,status}` captures its
result (status 0; 41 archive trees verified). Dank WordPress was started only
after this audit passed. Its managed-plugin preflight correctly rejects two
restored PHP bind payloads that retain mode 0600. All four source plugin hashes
match the repository, including the original shipping-default plugin.
`dank_wordpress_test_bindings.py` provides a guarded, repeatable post-restore
adoption step: require marked private test configuration and byte-identical
public code, retain prior private Compose and original quarantine unchanged,
then bind web/CLI to the four repository files with missing-source creation
disabled. It does not start/recreate containers or grant application acceptance.
Two regression tests cover rollback retention, idempotence, code drift and
network drift. The rebind was applied and only isolated Dank WordPress recreated.
All four www-data plugin reads/hashes pass; original quarantine is unchanged.
The runtime verifier then passes exact image, health, environment, commerce
constants, canonical test options and REST routes. Test-only home/siteurl were
remapped without rewriting GUIDs or historical order/customer identifiers.
PR #167 commit `e9abcef1d5b9f655ba133235bff2f32d041d35e7` corrects a verifier
false mismatch from Compose JSON re-escaping PHP dollars; seven verifier tests
retain strict credentials, other config drift and default production URL checks.

PR #167 commit `dbfd7d1b8cc44b6661cec2343e899831f02327f3` adds native synthetic
shipping/dispatch acceptance. PHP lint and execution return 0 on Test3: actual
Woo filters order delivery/shipping/pickup by tax-inclusive totals; real REST
handlers deny anonymous/changed/over-quantity requests, retain partial dispatch,
handle duplicates idempotently and complete only after final dispatch proof.
Exactly two durable synthetic movement proofs, restock/publication guards and
successful SQL rollback are asserted. Test mail/HTTP are blocked, no real stock
or order is operated, and enabled flags are scoped to the child PHP process.
Private evidence: `~/test3-wordpress-runtime-20261129.{log,status}`. External
provider checkout, Appsmith Open Order and WP-CLI runtime acceptance remain open.

All three GitHub workflows pass for recovery branch commit `39550f8` (Fresh host
recovery, Commerce foundation, Commerce integration contracts). No PR merged.

The independent synthetic Appsmith administrator session now reaches the real
private application listing in Chromium (SignatureGate E2E visible). Datasource
and reviewer provisioning, operational navigation and durable cash assertions
remain pending; this listing check is not the SignatureGate browser proof.

Authentik server was then started alone after verifying all configured core
networks are internal. Native model reads pass: 11 users, 5 groups, 2 applications,
2 OAuth providers, 2 certificates and 16 flows. Both original private signing
keys parse and their public keys match their respective recovered certificates
using cryptography; no key bytes/hashes were printed. Private logs:
`~/test3-auth-models-20261129.log`, `~/test3-auth-keys-20261129.log`.
The guarded private-upstream check also reaches server port 9000 and the
test-only `rootedops-test3-authentik-relay` transient unit provides loopback
19088. No issuer/provider/callback/production identity has been changed.
Independent local administrator browser/MFA, board authorization and revocation
remain separate pending gates. `authentik_test_admin.py` prepares/checks only a
marked synthetic local admin fixture after exact live project/service/network/
port checks, retaining exclusive private credentials and refusing existing
identity/password drift. It does not reset restored users' passwords.

### Subsequent native acceptance and approved synthetic provisioning

The independent synthetic local administrator now passes a fresh real Chromium
login and authenticated current-user/superuser check at the admin interface.
The harness must wait for `ak-stage-password` before selecting the password
input and its Continue button; the identification stage has a separate autofill
field that caused the initial form-validation failures. No authentication/MFA
policy was disabled. Browser session evidence is private on Test3 and must never
be committed. The local fixture affects only the isolated clone.

Native relay changed-IP/fail-closed acceptance passes with a private fixture
correction: cached Alpine lacks an httpd executable, so the corrected fixture
uses only the verified WordPress image's PHP CLI static server, without loading
WordPress or a database. A blocker forces the replacement probe to get a new IP;
the relay follows it, refuses an unmarked config and resumes after marker repair.
The fixture ends stopped and its empty IP blocker is removed. No restored
service was recreated for this test. Private proof source/evidence:
`~/test3-relay-native-private.py`, `~/test3-relay-native-20261129b/result.json`,
and `~/test3-relay-native-20261129b.{log,status}` (status 0).

Host integration commit `9330102` resolved the development merge's CI conflict
by retaining WordPress, private-upstream, recovery-acceptance and managed-bind
test invocations. There was no PR merge into main. The corrected native fixture source uses the cached PHP CLI image. Publication
was initially blocked by automatic approval review; the operator explicitly
authorized non-sensitive fixes, acceptance scripts, documentation and issue/PR
updates to the four named project repositories on November 29.

Appsmith provisioning command was separately rejected before execution by
automatic approval review pending explicit authorization to bind the private
SignatureGate E2E app to its dedicated `signaturegate_e2e` database and grant
`reviewer@example.com` App Viewer access in Synthetic's apps. Source is prepared
on SignatureGate PR #51 at `1028fd86cd5b4b2870479ba15ec678831a9dc03a`; this is
provisioning code, not a passing browser proof. The operator subsequently explicitly authorized this exact binding and grant.
The native setup now exits 0: private app identity, dedicated database marker,
native datasource connection/configuration and reviewer grant all pass.
The initial unsupported GET application route returned 405 before mutation;
PR #51 now uses the official v2.4.2 `/applications/home` listing and retains
exact app/workspace/private checks. Browser lifecycle acceptance remains pending.

Independent private host checks also continued.
ERP Redis/cache/backend/websocket/frontend and NocoDB were started; ERP scheduler
and both queue workers remain stopped. NocoDB private HTTP health returns 200.
ERP backend and frontend return 500; application recovery remains unresolved
because the recovered image cannot import `rootedops_commerce`; Frappe, ERPNext,
HRMS and rootedops_payroll imports pass. This application/image registration
problem is separate from the reconciled database counts. Evidence: `~/test3-web-readiness-20261129.json`
and `~/test3-erp-startup-20261129.log`. No production calls or migrations ran.

MailFlow native stored-credential recovery passes using a one-off backend-image
Node process that imports only the native encryption utility and PostgreSQL
driver, never index.js, workers, migrations, SMTP, OAuth refresh or IMAP.
All six nonempty encrypted values authenticate/decrypt under the recovered key;
zero failures and zero plaintext legacy values. An in-memory altered ciphertext
is rejected. The SQL transaction is read-only, no mailbox content is selected,
and no provider is contacted. Private source/evidence:
`~/test3-mailflow-probe-20261129.mjs`, `~/test3-mailflow-probe-20261129.{log,status}`
(status 0). `scripts/mailflow_recovery_probe.mjs` is included for reproducible
operator-run acceptance. MailFlow HTTP authentication/full application recovery remains
separate; provider enrollment remains operator-authorized work.
Original source archives/checksums remain untouched. New endpoint policy remains
dankmushrooms.net/rootedpsyche.org; the source site argument preserves history.
