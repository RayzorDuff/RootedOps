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
  file-byte/key/platform audit and application/security acceptance remain separate.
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

The extended read-only audit reported an ERPNext MariaDB table-count mismatch.
This is unresolved: it may be a dump-parser discrepancy or a restore discrepancy.
Do not claim ERPNext data acceptance or complete application recovery until the
specific table/source/target counts are reconciled. No repair, deletion or replay
was attempted against that discrepancy.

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
