# Integration inventory and migration plan

This guide lists every integration between applications, says where each one should run, and gives the order of the changes. The rules are in the [integration architecture](integration-architecture.md). The source is the machine-readable [inventory](../context/integration-inventory.json), which also records authority, durable state, idempotency, diagnostics and credentials for each entry.

**Scope of the evidence.** The entries come from source at the revisions named in the inventory. Systemd unit states, containers and n8n publication states were read on the production host on 2027-01-01 ([#403](https://github.com/RayzorDuff/RootedOps/issues/403)). Findings about inbound authentication went to the operator privately. Nothing here authorizes a deployment or migration.

## Findings

1. **Seven host timers run business schedules:** order admission, stock publication, customer notifications, postage accounting, USPS tracking, catalog tax and the WooCommerce scheduler. An eighth buys postage and should stay a restricted worker. Apart from a status on some pages, failures are visible only in the host journal.
2. **Customer sync is installed by hand.** Its units are now in `config/systemd/`, but no tool installs them, and backup fencing and ERPNext upgrades depend on the timer.
3. **Stock publication needs the WordPress container on the same host.** Source allows a second writer, but only one was active on 2027-01-01.
4. **The replacement pattern already exists.** Catalog requests and Colorado tax metadata use an n8n schedule and a socket-activated endpoint. The ERPNext bank account list shows the pattern for selection lists: read on demand, keep no copy.
5. **SignatureGate writes MushroomProcess tables directly** from its workflows instead of calling an interface that MushroomProcess owns.
6. **Legacy workflows remain** from Airtable, Ecwid and Clover. Some are still marked active in their exports.
7. **Paths that stay outside n8n** now have a recorded [decision](../decisions/integration-placement.md) with review triggers.

## Installed units on 2027-01-01

| State | Units |
| --- | --- |
| Running services | `dank-customer-inbox`, `dank-woo-order-inbox`, `rootedops-checkout-tax`, `rootedops-order-operator` |
| Active timers | customer sync, USPS label, USPS tracking, commerce notifications, order admission, stock publisher |
| Listening endpoints | catalog metadata, catalog requests, tax metadata |
| Installed, not active | `rootedops-order-receiver`, `dank-woo-stock`, postage reconciliation, WooCommerce scheduler, catalog tax and its four participants |

Three differences from the source matter. The older order inbox receiver serves orders while the maintained receiver is off. Postage accounting is installed but does not run, so its migration in #405 has no active timer to replace. The WooCommerce scheduler, which also redelivers missed order webhooks, does not run either. These are states at one moment, not proof of correct operation.

In n8n:

- The RootedOps catalog, tax metadata, cash deposit and bank account workflows are published. The bank CSV import is not.
- Stock has one writer: the n8n Commercial Inventory Sync is unpublished and the older stock timer is disabled, so only the RootedOps publisher runs.
- The Ecwid workflows, the Clover payment poller and the Airtable workflows are not published. The daily reconciliation report is, so check whether its payment data is still current.
- Some published workflows have another ID than the export in Git. Compare IDs before an import, or the import creates or changes a different copy.

## Current structure

```mermaid
flowchart LR
  subgraph Apps[Applications]
    Woo[WooCommerce]
    ERP[ERPNext]
    MP[(MushroomProcess)]
    SG[(SignatureGate)]
  end
  Ext[USPS, Clover, Documenso, Givebutter, Listmonk, Ecwid]
  UI[Appsmith] --> MP
  UI --> SG
  UI --> N8N[n8n workflows]
  N8N --> EP[Socket-activated endpoints]
  EP --> ERP
  EP --> Woo
  EP --> MP
  N8N --> SG
  N8N --> MP
  N8N --> ERP
  N8N --> Ext
  T[Host timers and services] --> Woo
  T --> ERP
  T --> MP
  T --> Ext
  Woo --> T
  UI --> T
```

The migration moves the schedules of **Host timers and services** to n8n and keeps the tested domain code behind endpoints.

## How to read the tables

| Term | Meaning |
| --- | --- |
| business | Orchestration between applications. Belongs in n8n unless a decision says otherwise. |
| reference-data | Data read from its owner to fill a list or a calculation. Read on demand unless durability is needed. |
| app-internal, hardware, infrastructure | Legitimate outside n8n. |
| n8n-endpoint | n8n schedules; a short-lived host process runs the domain code. |
| untracked-host-units | Installed by hand; no maintained unit in Git. |
| retain | Keep the placement. Hardening may still be listed. |
| migrate | Move the work to n8n. |
| hybridize | n8n schedules and shows results; the domain code stays where it is. |
| consolidate | Merge with another path. |
| retire | Remove after its replacement is accepted. |

## Current state and disposition

<!-- generated:current-state -->

### RootedOps

| Integration | Kind | Runs as | Trigger | Disposition | Target |
| --- | --- | --- | --- | --- | --- |
| Signed WooCommerce order webhook receiver | business | systemd-service | Native WooCommerce webhook | retain | Keep. The specification allows a native receiver that verifies and durably accepts events. |
| Routine order admission cycle | business | systemd-timer | Timer, 60 s after the previous run | hybridize | n8n schedules one bounded run of the unchanged domain code through an authenticated socket-activated endpoint. Cash posting moves with it, as the cash decision already requires. ([#408](https://github.com/RayzorDuff/RootedOps/issues/408)) |
| Order operator API used by the Fulfillment page | business | systemd-service | Synchronous Appsmith request | retain | Keep as the synchronous domain API. |
| Checkout tax calculation and verification | business | systemd-service | Synchronous request from WooCommerce checkout, 7 s limit | retain | Keep the synchronous service. Which gates may refuse checkout is decided in #364 and #346. |
| Colorado tax administration metadata | reference-data | n8n-endpoint | n8n schedule, every 6 h | retain | Conforms. Policy evidence needs durability, so the cache stays. |
| Operator-authorized catalog requests | business | n8n-endpoint | n8n schedule, every minute | retain | Conforms. This is the reference pattern for the workers that still use host timers. |
| ERPNext Item Group refresh | reference-data | n8n-endpoint | n8n schedule, every 5 minutes | migrate | Read the list on demand through an authenticated n8n webhook, as the ERPNext bank account list does. Keep the queued refresh as fallback until accepted, then remove the 5-minute schedule. ([MushroomProcess#217](https://github.com/RayzorDuff/MushroomProcess/issues/217)) |
| Catalog tax reconciliation and four participant services | reference-data | systemd-timer | Timer, 60 s after the previous run; four resident services | consolidate | Do not enable this path further before #252 and #364 decide it. Read classifications on demand; keep only versioned policy evidence for calculation and audit. ([#252](https://github.com/RayzorDuff/RootedOps/issues/252)) |
| MushroomProcess stock publication to WooCommerce | business | systemd-timer | Timer, 60 s after the previous run | hybridize | Publish through an authenticated WooCommerce interface instead of docker exec; then let n8n schedule the bounded run. Exactly one stock writer stays active. ([#407](https://github.com/RayzorDuff/RootedOps/issues/407)) |
| WooCommerce background work and missed webhook redelivery | business | systemd-timer | Timer, 60 s after the previous run | hybridize | Keep the native background runner as host maintenance. Move the comparison of orders with the inbox to the order workflow when admission moves. ([#408](https://github.com/RayzorDuff/RootedOps/issues/408)) |
| Customer fulfillment and shipment notifications | business | systemd-timer | Timer, 60 s after the previous run | hybridize | First migration. The endpoint and the inactive n8n workflow exist in source and run the same code, settings and ledger as the timer. Installation, standing record and backup fence follow before activation. ([#405](https://github.com/RayzorDuff/RootedOps/issues/405)) |
| Actual postage accounting to ERPNext | business | systemd-timer | Timer, 2 min after the previous run | hybridize | Same endpoint pattern as notifications, after that migration is accepted. Make the ERPNext origin a reviewed setting. ([#405](https://github.com/RayzorDuff/RootedOps/issues/405)) |
| Customer profile sync between WooCommerce and ERPNext | business | systemd-timer | Webhook receiver dank-customer-inbox, timer dank-customer-sync (15 s), ERPNext scheduler (5 min) | hybridize | The endpoint and the inactive n8n workflow exist in source. Next: managed installation with settings projection and authorization, then activation. After that, ERPNext requests projection to WooCommerce through n8n. ([#406](https://github.com/RayzorDuff/RootedOps/issues/406)) |
| Hand-installed legacy commerce units | business | untracked-host-units | dank-woo-stock, dank-woo-order-inbox and dank-woo-mp-publication units | retire | Replace the running order inbox receiver with the maintained one first: confirm one receiver, the same inbox and no pending work. Then remove both old units in an approved change. ([#403](https://github.com/RayzorDuff/RootedOps/issues/403)) |
| Commerce resume and shutdown observation | infrastructure | systemd-service | Boot and shutdown | retain | Host lifecycle. Approved in docs/engineering/decisions/commerce-standing-authorization.md. Each migration must update its unit map. |
| Google and Meta replacement feeds | business | manual | Operator command; writes local files | migrate | If recurring feeds are approved in #155, schedule and publish them with n8n, not a timer. ([#155](https://github.com/RayzorDuff/RootedOps/issues/155)) |
| SignatureGate cash deposit to ERPNext | business | n8n | Authenticated webhook from Appsmith | retain | Conforms. Bind query values as parameters at the next change. |
| ERPNext bank account list | reference-data | n8n | Authenticated webhook from Appsmith | retain | Conforms. Reference pattern for selection lists: on demand, clear failure, no stored copy. |
| Bank statement CSV import to ERPNext | business | n8n | Webhook upload | retain | Keep as an authenticated fallback until Plaid coverage and reconciliation are verified. |
| Plaid bank transactions | app-internal | app-scheduler | ERPNext scheduler, hourly | retain | Native ERPNext banking integration, hardened in place. Moving it would copy bank credentials to n8n. |
| Salary slip email | app-internal | app-scheduler | ERPNext scheduler, every 10 min | retain | Native application job inside ERPNext. |
| OrgWorks account provisioning | business | n8n | n8n worker over a PostgreSQL ledger (draft PR #181) | retain | Keeps the n8n design of #178. Not on main and not audited further here; its exports must be added to this inventory when it merges. ([#178](https://github.com/RayzorDuff/RootedOps/issues/178)) |
| BookWorks and board publication scripts | infrastructure | manual | Operator command | retain | Reviewed deployment tooling, not business orchestration. |
| Backup, mounts, credential broker and AgentWorks services | infrastructure | systemd-service | Host scheduler and boot | retain | Infrastructure. Must work without n8n. Excluded from this assignment. |
| OrgWorks synthetic provisioning and workforce workflows | business | n8n | manual or called by another of these workflows; exported inactive | retain | Replace synthetic providers only after separate acceptance |

### MushroomProcess

| Integration | Kind | Runs as | Trigger | Disposition | Target |
| --- | --- | --- | --- | --- | --- |
| USPS postage purchase and cancellation | business | systemd-timer | Timer, 30 s after the previous run | retain | Keep the restricted purchasing worker. n8n may request work through narrow authenticated interfaces, without the carrier credentials. |
| USPS tracking poll | business | systemd-timer | Timer, 10 min after the previous run | hybridize | n8n schedules the existing read-only poll through the endpoint pattern. ([#405](https://github.com/RayzorDuff/RootedOps/issues/405)) |
| USPS carrier pickup jobs | business | manual | Operator command | hybridize | Schedule, read and cancel pickups from n8n through an endpoint that cannot buy postage. ([#405](https://github.com/RayzorDuff/RootedOps/issues/405)) |
| WooCommerce order list, links and package steps | business | n8n | Authenticated webhooks from Appsmith | hybridize | Keep the two external routes. Retire routes that only run SQL once no page uses them. Make the WooCommerce origin a setting and return a correlation ID. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |
| Cash receipt webhook | business | n8n | Authenticated webhook | consolidate | Internal database call. Use the guarded function directly from Appsmith, as the Cash Desk does, then retire the route. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |
| Print claim and receipt for label printers | hardware | n8n | Authenticated webhook from the print daemon | retain | Narrow authenticated interface for remote printers. |
| Label print daemon | hardware | other-host-daemon | Polls the print queue on the printer host | retain | Hardware worker. Replace NocoDB or Airtable access with the print interface when it is next changed. |
| QR code resolver | app-internal | n8n | Public webhook | retain | Public by design. Keep the address stable for printed labels. |
| Commercial inventory sync to Ecwid, ERPNext and WooCommerce | business | n8n | n8n schedule, hourly | consolidate | Separate the destinations. The WooCommerce part must stay off while the RootedOps publisher is the writer; remove the Ecwid part when Ecwid is retired. ([#407](https://github.com/RayzorDuff/RootedOps/issues/407)) |
| Ecwid catalog and orders | business | n8n | n8n schedule, hourly; Ecwid webhook | retire | Retire with Ecwid under #155 after the accepted retirement checks. ([#155](https://github.com/RayzorDuff/RootedOps/issues/155)) |
| Clover payment matching and daily report | business | n8n | n8n schedules, every 2 min and daily | retire | Keep while legacy orders need it. Processor work continues in #375; replace the report there. ([#375](https://github.com/RayzorDuff/RootedOps/issues/375)) |
| Legacy Ecwid fulfillment API | app-internal | n8n | Webhooks | retire | Internal database access now goes directly from Appsmith. Retire after confirming no page or device calls it. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |
| Airtable-era workflows and scripts | business | n8n | Webhooks, schedules and a PowerShell loop | retire | Archive. Two exports share their workflow ID with the PostgreSQL version, so importing one replaces the other. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |

### SignatureGate

| Integration | Kind | Runs as | Trigger | Disposition | Target |
| --- | --- | --- | --- | --- | --- |
| Documenso signing | business | n8n | Authenticated Appsmith webhooks; Documenso events | retain | Correct placement. Verify provider events before use and reconcile an uncertain send instead of repeating it. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |
| Givebutter contributions | business | n8n | Givebutter webhook | retain | Correct placement. Provider verification must be mandatory, not conditional on configuration. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |
| Listmonk subscriptions | business | n8n | n8n schedules, every 1 and 5 min | retain | Correct placement. Return rows left in processing after an interrupted run to the queue. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |
| SignatureGate access to MushroomProcess products | business | n8n | Authenticated webhooks from Appsmith | hybridize | Keep n8n. Replace table updates with a versioned MushroomProcess function or API that owns validation, events and idempotency, with a narrow login. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |
| Paper agreement and evidence upload | business | n8n | Authenticated webhooks; two direct Appsmith actions | consolidate | Use only the receipt-based Paper Agreement Upload. Remove the older workflow and the two direct NocoDB actions after confirming no caller. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |
| Airtable product workflows | business | n8n | Webhooks | retire | Replaced by the PGSQL versions, which are the only ones the interface calls. ([#409](https://github.com/RayzorDuff/RootedOps/issues/409)) |

<!-- end:current-state -->

## Remediation order

| Phase | Goal | Starts when |
| --- | --- | --- |
| 1 | Replace the older order receiver; act on the installed evidence | The evidence is collected; each change needs its own approval |
| 2 | Customer notifications, customer sync, on-demand selection lists | Phase 1 evidence for the affected units |
| 3 | Postage accounting, USPS tracking, catalog tax, cross-repository fixes | Notifications accepted in n8n |
| 4 | Stock publication, then order admission | Phase 3 accepted; commerce acceptance work closed |
| 5 | Ecwid, Clover and feed changes | Their own issues |

Risk and remote visibility set the order: notifications change no money or stock and gain the most. Order admission touches accounting and reservations, so it is last.

<!-- generated:remediation -->

| Phase | Integration | Drift | Depends on | Issue |
| --- | --- | --- | --- | --- |
| 1 | Hand-installed legacy commerce units | No unit source in Git. On 2027-01-01 the order inbox receiver was running, the stock timer was disabled, and no publication unit was installed. | none | [#403](https://github.com/RayzorDuff/RootedOps/issues/403) |
| 2 | ERPNext Item Group refresh | A schedule, endpoint and stored copy only to fill a selection list. | none | [MushroomProcess#217](https://github.com/RayzorDuff/MushroomProcess/issues/217) |
| 2 | Customer fulfillment and shipment notifications | Notifications and a business schedule outside n8n; failures are not visible remotely. | none | [#405](https://github.com/RayzorDuff/RootedOps/issues/405) |
| 2 | Customer profile sync between WooCommerce and ERPNext | Business schedule outside n8n. The units are in Git now, but no tool installs them and they use private files and a Python environment outside the checkout. The installed receiver and timer start at boot without an authorization. ERPNext calls WooCommerce from its own scheduler. | none | [#406](https://github.com/RayzorDuff/RootedOps/issues/406) |
| 3 | Catalog tax reconciliation and four participant services | One timer and up to four resident services distribute data that changes rarely. Release 1.8.0 does not enable the four-participant path. | `checkout-tax` | [#252](https://github.com/RayzorDuff/RootedOps/issues/252) |
| 3 | Actual postage accounting to ERPNext | Business schedule outside n8n. The unit and the code pin the ERPNext origin. | `commerce-notifications` | [#405](https://github.com/RayzorDuff/RootedOps/issues/405) |
| 3 | USPS tracking poll | Read-only carrier polling needs neither purchase authority nor a host timer. | `commerce-notifications` | [#405](https://github.com/RayzorDuff/RootedOps/issues/405) |
| 3 | USPS carrier pickup jobs | Routine business action that needs shell access. | `usps-label` | [#405](https://github.com/RayzorDuff/RootedOps/issues/405) |
| 3 | WooCommerce order list, links and package steps | One route pins the shop origin. Failures leave no record an operator can find later. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | Cash receipt webhook | None; lifecycle change only. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | Legacy Ecwid fulfillment API | Internal actions through webhooks. Confirm the installed state and inbound authentication. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | Airtable-era workflows and scripts | Some exports are still marked active. The loop is an unmanaged poller. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | Documenso signing | Event handling and recovery are weaker than the specification requires. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | Givebutter contributions | None; lifecycle change only. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | Listmonk subscriptions | A claimed row whose run stops is not claimed again by the exported query. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | SignatureGate access to MushroomProcess products | Writes another application's tables directly, without a request key. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | Paper agreement and evidence upload | Two Appsmith actions reach NocoDB storage without n8n. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 3 | Airtable product workflows | Exports are still marked active. | none | [#409](https://github.com/RayzorDuff/RootedOps/issues/409) |
| 4 | Routine order admission cycle | Cross-application business schedule outside n8n. The code pins https://erp.danks.store and connects directly to MushroomProcess PostgreSQL. | `order-receiver`, `order-operator` | [#408](https://github.com/RayzorDuff/RootedOps/issues/408) |
| 4 | MushroomProcess stock publication to WooCommerce | Business schedule outside n8n. Runs as root and needs the WordPress container on the same host, so WooCommerce cannot be hosted separately. | `legacy-host-units`, `mp-commercial-inventory-sync` | [#407](https://github.com/RayzorDuff/RootedOps/issues/407) |
| 4 | WooCommerce background work and missed webhook redelivery | The redelivery half is cross-application reconciliation. Uses docker exec as root. | `order-receiver` | [#408](https://github.com/RayzorDuff/RootedOps/issues/408) |
| 4 | Commercial inventory sync to Ecwid, ERPNext and WooCommerce | A second possible WooCommerce stock writer. Not published on 2027-01-01. | none | [#407](https://github.com/RayzorDuff/RootedOps/issues/407) |
| 5 | Google and Meta replacement feeds | None; lifecycle change only. | none | [#155](https://github.com/RayzorDuff/RootedOps/issues/155) |
| 5 | Ecwid catalog and orders | None; lifecycle change only. | none | [#155](https://github.com/RayzorDuff/RootedOps/issues/155) |
| 5 | Clover payment matching and daily report | None; lifecycle change only. | none | [#375](https://github.com/RayzorDuff/RootedOps/issues/375) |

<!-- end:remediation -->

### Shared dependencies

- A timer is also named in the standing record (`scripts/commerce_standing.py`), component deployment (`scripts/commerce_component_deploy.py`, `scripts/deploy_commerce_release_b.py`), the backup fence (`backup/commerce-timer-fence.sh`) and the ERPNext upgrade (`scripts/erpnext_lifecycle.py`). Change them together. The fence is also being changed for #394.
- Workflow installation is owned by [#303](https://github.com/RayzorDuff/RootedOps/issues/303). Workflows with credentials need that work first.
- Several workers accept only the production ERPNext and shop addresses. These checks prevent writes to a wrong system. Replace them with a reviewed setting, never with an open one.
- The n8n image follows `latest`. Record and pin the accepted version before n8n runs more business schedules.

### Worker endpoints

`scripts/commerce_worker_endpoint.py` runs one worker once for an n8n schedule: customer notifications (#405) and customer sync (#406).

| Topic | Contract |
| --- | --- |
| Result | The same command, settings and durable state as the host timer, so nothing is replayed at the change |
| One scheduler | The socket and the timer have a systemd conflict: starting one stops the other. A lock refuses an overlapping run |
| Access | Its own token, a current authorization for the exact policy, loopback by default. A run takes no options |
| Interrupted run | Notifications: the ledger keeps the unfinished delivery, and the next run asks WooCommerce before it sends. Customer sync: the inbox lease expires after five minutes and ERPNext compares the profile again |
| Visibility | n8n ends on Done, Attention, Busy or Off; a failed or unauthorized run is an error. Answers hold order numbers, states and counts, no customer data |
| Rollback | Unpublish the workflow, then start the timer. The ledger and the inbox stay in place |

**Not ready for installation.** The deployment tool, standing record and backup fence do not know the new sockets yet. Until they do, a backup would not stop them and a reboot would not resume them. No tool writes the customer sync authorization either, so that endpoint always answers `disabled`. Add all three in one change after the fence changes of #394 are merged.

### Customer sync units

`dank-customer-inbox.service`, `dank-customer-sync.service` and `dank-customer-sync.timer` in `config/systemd/` are the units installed on 2027-01-01 without their `[Install]` sections. They need the private files and the Python environment in `/home/dankmushrooms/commerce-migration/customer-pilot`, which are not in Git. Compare a host with them, without a change:

```bash
for unit in dank-customer-inbox.service dank-customer-sync.service dank-customer-sync.timer; do
  diff "config/systemd/$unit" "/etc/systemd/system/$unit" && echo "$unit matches"
done
```

The only expected difference is `[Install]`. The installed receiver and timer are enabled, so they start at boot without an authorization, also on a restored host. Other commerce units never do that. Keep the installed units until the managed installation adds customer sync to the [standing authorization](../decisions/commerce-standing-authorization.md); removing `[Install]` alone would leave customer sync off after a reboot.

The timer names the site `shop-test.danks.store`. Confirm that this is the site key for live customer changes before the migration.

## Acceptance of each migration

1. Old and new paths give the same results for the same synthetic events on isolated services.
2. Duplicate, out-of-order, concurrent, interrupted and uncertain cases cause no second email, purchase, posting or stock change.
3. The old and new writer cannot both be active. The old one is drained, and pending work and receipts are kept.
4. An operator finds the failed step, a safe error, the correlation ID and the permitted retry without shell access.
5. Missing tokens, denied permissions and an n8n outage stop safely and lose no accepted event.
6. The path works when the applications run on different hosts.
7. Backup, reboot and restore are tested for the changed units. A restored host sends nothing.
8. Rollback to the old path is rehearsed without replay.
9. The operator approves activation. The old unit is removed only after production acceptance, and the inventory is updated in the same change.

Issue #293 is complete when every entry has an accepted disposition, each exception has a decision record, and the installed state matches the inventory.

## Keep the inventory current

`make validate` runs `python3 scripts/check_integration_inventory.py`, and so do the CI jobs that use it. The check fails when a change adds a systemd unit, n8n workflow, ERPNext scheduler event or outbound WordPress call that is not listed, when an n8n webhook in this repository has no authentication, or when business orchestration outside n8n has neither a planned change nor a decision. It does not read scripts for new network calls; reviewers check those.

To add an integration, add its entry to the inventory and run the command with `--write` to update these tables. A new path outside n8n needs operator approval first. To compare another repository, add `--repository MushroomProcess=PATH`.
