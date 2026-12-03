# Scoped recovery application acceptance

Issue #175 / draft PR #176. Repository implementation and synthetic contracts
only: **no new Test3 or native application acceptance is claimed**. Existing
native Codex B/C recovery owns that environment. Do not install these adapters
there while it is active. An adapter pass is restricted to its listed assertions;
it is never complete application or external-provider recovery certification.

The six producer wrappers and translations are now implemented. See the
[producer integration matrix](recovery-application-producers.md) for exact fixture
schemas, source revisions and genuine missing browser tests. See the
[small native package](recovery-native-package.md) for the recommended scoped
orchestration trial; it does not require a new full-stack restore.

## Coverage and native prerequisites

| Adapter (`--app`) | Category and required assertions | Reuse / repository implementation | Remaining native prerequisite |
| --- | --- | --- | --- |
| `authentik` | Read-only: database identity, recovered models, signing material matches | Native read-only snapshot/fingerprint producer; predecessor audit remains separate | Reviewed producer reading original and restored signing material privately; isolated DB identities and reference digests; no raw keys in receipts |
| `mailflow` | Read-only: encrypted credential decryption, tamper rejection, read-only transaction | Direct output bridge to existing `mailflow_recovery_probe.mjs`; original SQL, native encryption imports and negative control unchanged | Native backend image/module working directory, original encryption key and DB env, matching restored DB; stopped mailbox workers and internal networks |
| `erpnext` | Synthetic mutation (sessions): authenticated login, Desk, Sales Order metadata, logout revocation | New loopback `recovery_erpnext_probe.py` reuses documented native journey, checks returned identity and metadata, cleans up login sessions | Synthetic ERP account with metadata access; private 0600 credential file; reviewed loopback site routing and healthy initialized DB/site; no Sales Order creation claim |
| `wordpress-runtime` | Read-only: runtime identity, plugins match, cron disabled | Concrete producer wrapping existing `dank-wordpress-production.py --test-deployment … --direct-docker` plus existing cron/runtime inventory checks | Integrated WordPress predecessor #167 and cron #172, marked deployment, pinned images/MU-plugin parity; normalized producer must verify all three assertions |
| `wordpress-commerce` | Synthetic mutation: rate order, authorization/replay, verified rollback | Direct output bridge to unchanged `dank_wordpress_runtime_acceptance.php`; requires all three complete PASS lines and successful exit | Isolated restored Woo runtime with exact test canonical options, plugins, transactional tables; `www-data` runtime and process-only flags; retain private diagnostics |
| `signaturegate` | Synthetic mutation: synthetic DB identity, authorized journey, reviewer denied | Concrete wrapper/report translator for existing SignatureGate `e2e` Playwright/safety/database harness; no duplicated browser tests | Pinned SignatureGate/Appsmith revisions, private clone bound to dedicated synthetic DB, seeded accounts, browser assets/selectors; translate actual test assertions, never merely Playwright exit 0 |
| `mushroomprocess` | Synthetic mutation: synthetic DB identity, application journey, inventory invariants | Existing-harness wrapper/report translator; blocks absent MP harness | Pinned MushroomProcess revision, dedicated synthetic PG database and Appsmith fixture, correct provider adapters; browser and inventory evidence must refer to the same run |
| `nocodb` | Read-only: authenticated access, representative table read | Authenticated records/content and invalid-token denial producer | Reviewed authenticated producer with private token, synthetic base/table identity and expected schema/rows |
| `n8n` | Synthetic mutation: synthetic workflow identity, local execution, external nodes disabled | Native CLI local-only workflow/export/result producer; not yet native accepted | Reviewed local-only workflow producer and synthetic workflow fixture; suppress schedules/webhooks/providers; prove execution result and disabled external nodes |

Startup is a separate `startup` phase **after stopped-writer data audit**. An
explicit pinned `startup_checks` hook may start only the reviewed isolated
services. It executes once, without retry. Missing startup hooks mean no service
startup was requested, not that services started. The HTTP adapter is readiness
only: `--readiness --wait-seconds 1800` waits on read-only loopback probes within
a bounded interval; it cannot repair a database or repeat a restore.

Real SMTP/IMAP, OAuth refresh, payments, postage, carrier pickup and production
webhooks are **unsupported external operations**. The application adapter rejects
specs/results allowing external operations. This contract is not a sandbox for
untrusted scripts: separately review the pinned runner and fixture, and retain
network isolation. No runner is automatically downloaded or selected.

## Adapter contract and execution

Each application hook runs `scripts/recovery_application_acceptance.py`. The
worker supplies current run, plan seal, candidate, machine ID, source revision
and phase through `--context`. The adapter verifies its actual machine ID and
adds a fresh random challenge before invoking a hash-pinned runner. Old reports
from an earlier run/candidate/challenge cannot substitute for execution.

A runner receives `--context JSON --receipt PATH` and writes a 0600 JSON result:

```json
{
  "status": "passed",
  "category": "read-only",
  "context": {"COPY": "the complete received context including challenge"},
  "assertions": {
    "database_identity": true,
    "recovered_models": true,
    "signing_material_matches": true
  },
  "external_operations": false
}
```

The illustrative context intentionally fails validation; copy the actual received
object, not this placeholder. Assertions must be literal booleans. No tokens,
user records, SQL rows, keys, addresses or browser images belong in this result.
Raw stdout/stderr stays in a private per-check `producer-output.log`. A failed
runner does not get retried, and logs/volumes/images remain preserved. A runner
must emit evidence only after its checks and cleanup succeed. The integration
review must inspect this translation, especially for browser assertions.

Private spec (0600), pinned by `--spec-sha256` in the reviewed plan:

```json
{
  "execution": "native",
  "external_operations": false,
  "runner": "/opt/rootedops-integration/scripts/recovery_erpnext_probe.py",
  "runner_sha256": "REPLACE_WITH_REVIEWED_RUNNER_HASH",
  "args": ["--base-url", "http://127.0.0.1:8080",
           "--credentials", "/private/synthetic-erp-user.json"]
}
```

ERP credential file: `{"synthetic_user":true,"user":"synthetic@example.invalid",
"password":"PRIVATE_FIXTURE_PASSWORD"}`. Never commit the actual fixture.

Plan application hook:

```json
{
  "script": "scripts/recovery_application_acceptance.py",
  "args": ["--app", "erpnext", "--spec", "/private/erp-adapter.json",
           "--spec-sha256", "REPLACE_WITH_SPEC_HASH"]
}
```

For MailFlow/Woo use `recovery_existing_probe.py` as runner, `"bridge":true`,
and args `--app mailflow` (or `wordpress-commerce`), `--container-id EXACT_64_ID`,
`--environment /private/generated-environment`, `--probe /opt/rootedops-integration/scripts/PROBE`,
`--probe-sha256 HASH`. Hash both runner and existing probe. The runner verifies
marked test deployment, actual machine, absence of default routes, actual pinned
running container and internal Docker networks before passing the **unchanged**
probe on stdin. MailFlow injects only its explicit isolated-probe flag and uses
existing native DB/key environment; it never starts the backend service. Woo
adds only the documented child-process acceptance/commerce flags. Those legacy
probes intentionally retain their exact Test3 fixture guards: a differently named
new fixture needs a separately reviewed predecessor correction, not guard
removal here.

`execution: contract-only` uses supplied synthetic assertions, returning
`status: contract_passed`, `evidence_kind: synthetic-contract`. The worker requires
`status: passed` and positive integer checks, so a contract fixture cannot pass a
native application gate. Unit tests exercise all nine contracts, replay/identity
rejection, missing assertions, external-operation rejection, partial legacy
probe output and ERP HTTP semantics. They do not certify native data recovery.

`recovery_http_acceptance.py` remains available for readiness and explicitly
limited availability evidence. Plan validation rejects the HTTP adapter in
application checks; HTTP 200 cannot satisfy that gate. No current adapter covers all identity roles,
issuer/session/document/WebSocket lifecycles, commerce fulfillment stages,
production mail, or live provider operations.
