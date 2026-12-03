# Application producer integrations and exact native requirements

Issue #175 / draft PR #176. All six previously missing producer **wrappers and
receipt translations are implemented** in `recovery_application_producer.py`.
They are repository/contract-tested, not newly native-accepted. They reuse native
checks/harnesses where available. No browser framework was created. No credentials,
private records, recovered keys, browser artifacts or native logs were inspected.

Every producer runs through the existing hash-pinned application adapter, receives
a fresh challenge/context and emits only literal assertions after successful
checks. Its fixture is a private 0600 JSON file pinned by `--fixture-sha256`.
Common fixture fields: `synthetic_fixture:true`, exact `machine_id`, and absolute
marked `environment`. Actual machine/default-route guards run before checks.
Container producers additionally require the full 64-character `container_id`,
actual internal networks and loopback publications. Application source wrappers
require `repository`, exact `revision`, and `tracked_files_seal` over **all tracked
file SHA256 values** using the controller's canonical `seal` function.

| Producer | Concrete implemented behavior | Exact remaining native prerequisite |
| --- | --- | --- |
| Authentik | Native PostgreSQL read-only transaction verifies database, User/Group counts and exact original certificate/private-key SHA256 pairs. Raw PEM stays in process memory; no extension or key regeneration. Reference capture emits fingerprints, never raw key material | Authentik PG container/user/database; original **synthetic donor** reference; original DB schema with `authentik_crypto_certificatekeypair.certificate_data/key_data`; source/reference guard review. Not issuer, OAuth or live signature-flow certification |
| WordPress runtime | Invokes existing #167 `dank-wordpress-production.py --test-deployment … --direct-docker`, requires complete native verifier proof, then separately reads the actual effective DISABLE_WP_CRON constant | #167/#172 integrated, matched test Compose/environment/images/plugins and running isolated WordPress. No synthetic commerce pass is inferred; use existing separate Woo adapter |
| SignatureGate | Preflights named tests via the existing Playwright listing before any DB/reset operation, runs existing `e2e/database.mjs check`, then the existing runner/config unchanged; translates named successful tests, refuses skips/flaky/retried/failed/missing assertions; stores private fresh JSON/artifacts | Existing clone/DB/accounts/selectors, installed pinned Node/browser dependencies, private E2E env and exact test-title map. **Current tracked #53 suite has two positive journeys but no named reviewer-denial browser test.** Supply the reviewed native denial test in that harness/its predecessor; do not map a positive test to `reviewer_denied`; that title must be a distinct named reviewer denial and duplicate positive-title mapping is rejected |
| MushroomProcess | Uses the same report translator against a separately pinned **existing MP** `e2e` harness; no new harness, fixtures, exports or production mutations | **MP currently has no installed `e2e` browser harness** (its extension plan explicitly says so). MP #109 must provide the dedicated `mushroomprocess_e2e` DB/marker, clone, invariant assertions and actual journey in its existing acceptance infrastructure. Wrapper fails before execution when absent; readiness smoke/export presence cannot satisfy it |
| NocoDB | Authenticated records API reads and matches a known synthetic row; the same request with invalid token must return 401/403 | Private native token, synthetic table ID and expected marker/row on reviewed literal loopback v2 records API; pinned deployed version/response shape. HTTP 200 without content and negative auth proof fails |
| n8n | Exports native workflows, requires all inactive, validates exact synthetic manual-trigger/literal Set/noOp graph and no credentials/expressions/error workflows/pinned data, invokes native CLI once, checks actual resulting synthetic output | Quiescent native-image container, supported CLI JSON output, existing **inactive** synthetic workflow, exact graph seal/result-node/output. No server/scheduler/webhook/provider launch. Native deployed-version validation remains required |

For SignatureGate/MushroomProcess, a private `required_titles` maps each contract
assertion to its actual reviewed test title. The report translator proves named
successful execution; review the pinned test implementation to establish its
meaning. A title is not an attestation by itself. Tests must independently assert
database identity, authorization/journey and denial/inventory effects. Missing
tracked tests remain real blockers, not successful contract evidence.

Observed source revisions: SignatureGate #53
`afdd36126d07eceae9a07921bc5e734fb06e6166`; MushroomProcess #131
`11cc899735735707c2be4caad1a918e48551dfd5`; RootedOps #167
`ae6ce388e3d58e948991090f2e63dadd0da9c79e`, #172
`89781c5049bf23706c6b063cfc0e3b1f9c854017`. The legacy native admin helper creates
or verifies a synthetic Authentik administrator; it does not prove original
signing material, so the new read-only snapshot comparison does not substitute
that admin result for recovery proof. The Authentik PEM field names were checked
against upstream `authentik/crypto/models.py`; n8n raw-output/export behavior was
reviewed against its official CLI command source. Actual deployed versions still
need native validation.

## Private fixture fields

Use `recovery_acceptance_package.py application-hooks` to render fixture/spec
hashes and candidate hooks from one private config. Its `applications` object
contains any of the six names below, each merged with the common fields.
Credentials remain in those private files, never command arguments or Git.

- `authentik`: `container_id`, `reference:{models:{users:COUNT,groups:COUNT},signing_sha256:[[CERT_SHA256,KEY_SHA256],…]}`. Source and restored snapshots must match; at least one signing pair is required. Compare before creating target-only synthetic admins, which legitimately change the model counts.
- `wordpress-runtime`: `container_id`, `repository`, `revision`, `tracked_files_seal`.
- `signaturegate` / `mushroomprocess`: `repository`, `revision`, `tracked_files_seal`, `private_environment`, `required_titles`. Environment must explicitly contain E2E_DATABASE_URL for dedicated local DB/user, E2E_INSTANCE_TOKEN, E2E_ALLOW_RESET=1, literal loopback E2E_APPSMITH_URL and the harness's dedicated E2E_APP_PATH/selectors/private credential references. The existing harness owns its guarded reset and network isolation. Real recovered operational DBs are forbidden.
- `nocodb`: `base_url` (literal loopback HTTP), `token`, `table_id`, nonempty `expected_row` containing the known synthetic marker. That expected row must be within the first 100 records or use a suitably small dedicated synthetic table.
- `n8n`: `container_id`, `workflow_id`, `workflow_seal`, `result_node`, `expected_output`. Workflow name must be `RootedOps synthetic orchestration acceptance`; all workflows inactive; settings/staticData/pinData empty; nodes only manualTrigger/set/noOp without credentials, expressions or disabled nodes. Hash `{nodes,connections}` with canonical `seal`. The output must match actual execution JSON exactly.

A startup config uses the common machine/environment/synthetic fields and a
`services` list. The allowlist is Authentik server, ERP backend/frontend/websocket,
Dank/Rooted Psyche WordPress and NocoDB. Every selected service must be present
exactly once, use a prepared content-addressed image, internal networks,
loopback ports and WordPress cron disabled where applicable. All selections are
validated **before the first up**. There is no queue, mail worker, scheduler or
n8n-server startup through this hook. Its receipt certifies startup only.

Capture a synthetic Authentik source reference, on the separately reviewed
source fixture host, before restoration:

```bash
# PRIVATE_CONTEXT.json must carry the actual source fixture machine_id; the
# private fixture is marked synthetic and identifies its PG container/environment.
python3 scripts/recovery_application_producer.py --app authentik \
  --fixture /private/authentik-source.json --fixture-sha256 REVIEWED_FIXTURE_HASH \
  --context "$(cat /private/PRIVATE_CONTEXT.json)" \
  --capture-authentik-reference --receipt /private/authentik-reference.json
```

Only non-sensitive identity/challenge context belongs in the CLI argument. Copy
the generated `reference` object into each target's private fixture; its output
status is `reference_captured`, which cannot pass an application gate. Never
capture the restored target as its own original reference. A complete signing
protocol test, live authentication and cross-app issuer/role/session lifecycle
remain separate acceptance scopes.

To compute a checked-out application's tracked-file seal privately:

```bash
python3 - /private/SignatureGate <<'PY'
import sys,subprocess
from pathlib import Path
sys.path.insert(0,'scripts')
from recovery_orchestrator import digest,seal
r=Path(sys.argv[1])
paths=subprocess.check_output(['git','-C',str(r),'ls-files','-z']).decode().split('\0')
print(seal({p:digest(r/p) for p in paths if p}))
PY
```

No producer result certifies real payments, postage, provider mail/OAuth,
production webhooks or complete disaster recovery. Keep #176 draft/unmerged until
the scoped native orchestration trial is reviewed. Full-stack and missing browser
prerequisites remain separately recorded; do not repeat accepted B/C recovery
work merely to get a controller test result.
