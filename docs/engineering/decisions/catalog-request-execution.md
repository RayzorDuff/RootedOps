# Catalog request execution

**Status** Accepted for review with the MushroomProcess `099` change. Production enablement is a separate operator-authorized deployment step.

## Context

Inventory & Commerce Mapping (MushroomProcess, Appsmith) records operator-authorized catalog requests: product creation, existing-product link verification, reviewed publication, editorial checks, visibility changes and Item Group refreshes. The domain logic that executes them is tested Python in RootedOps (`integrations/commerce/catalog_mapping.py`, `scripts/commerce_catalog_requests.py`). It needs ERPNext and WooCommerce credentials and the restricted `mp_catalog_worker` login. Until now an administrator ran it from a terminal, so ordinary product management depended on a server command.

The [integration architecture](../specifications/integration-architecture.md) makes n8n the default orchestration plane. Domain code stays behind narrow authenticated interfaces, and no standalone polling loop, timer or unrestricted shell access from n8n is allowed. MushroomProcess remains the durable ledger; n8n execution history is diagnostic only.

## Alternatives

| Option | Assessment |
| --- | --- |
| A. Reimplement the executors as n8n workflows | Duplicates revision, identity, publication and reconciliation rules in expressions. It also moves tested code out of its test harness. Rejected. |
| B. n8n *Execute Command* or SSH into the host | Gives n8n unrestricted host execution. Rejected by the architecture contract. |
| C. A persistent Python HTTP service or systemd polling timer | Adds a long-running daemon or a second scheduler outside n8n. Rejected. |
| D. n8n schedules; a socket-activated host endpoint runs one bounded execution per call | No resident process and no host timer. n8n owns scheduling, retries and visibility. The tested executors run unchanged with their existing credentials and fences. Chosen. |
| E. Put the endpoint inside the n8n container | Would place ERPNext and WooCommerce write credentials and the MushroomProcess worker login in n8n's environment. Rejected. |

## Decision

Two n8n Schedule workflows call two systemd socket-activated endpoints (`Accept=yes`). The first is **RootedOps - Catalog Requests**, every minute, calling the `catalog-requests` endpoint on port 8104. The second is **RootedOps - Catalog Item Groups**, every five minutes, calling the `catalog-metadata` endpoint on port 8105. A shared sub-workflow, **RootedOps - Catalog Run Outcomes**, lists settled requests and fails visibly when one needs attention. Each connection starts one short-lived Python process (`scripts/commerce_catalog_endpoint.py`) that answers one HTTP request and exits.

- **Interface.** `POST /v1/run` takes optional bounded integers only (`interval_seconds`, `limit` 1–25, `max_age_hours` 1–24). `GET /v1/health` reports whether the endpoint is authorized and configured, without values. Request IDs, commands, URLs and other remote targets are never accepted; each run claims work from MushroomProcess.
- **Authentication.** Each endpoint has its own bearer token of at least 43 characters, compared in constant time. n8n reads the token and URL from its environment (`$env`); neither is stored in workflow JSON or Appsmith.
- **Authorization.** The token alone is not enough. systemd passes each run two credentials: the role projection (`commerce_order_worker_env.py catalog-requests|catalog-metadata`) and the volatile marker `/run/rootedops/catalog-<service>-authorized`. That marker is written only by `deploy_commerce_release_b.py activate` and names the SHA-256 of the reviewed projection. Without a matching marker the endpoint makes no call and answers `503 disabled`. Reboot, restore and credential rotation therefore require a fresh administrator authorization.
- **Least privilege.** `catalog-metadata` holds only the MushroomProcess worker login and a read-only ERPNext key, with no WooCommerce credential. `catalog-requests` holds the catalog write credentials it already required. Both run as the commerce service user with the same hardening as the catalog tax unit, and with no Docker socket or shell access exposed to n8n.
- **Network boundary.** The sockets listen on loopback by default. `install --catalog-bind` moves them to the private Docker bridge address n8n reaches; the helper refuses unspecified and public addresses. A host firewall restricts the ports to the n8n network. If ERPNext, WooCommerce and n8n are later hosted separately, the endpoint must sit behind TLS ingress with the same token; nothing here couples the WordPress and ERPNext deployments.
- **Concurrency and recovery.** Each endpoint takes an exclusive lock, so an overlapping call answers `409 busy`. MushroomProcess claims rows with `FOR UPDATE SKIP LOCKED` and claim tokens, recovers stale claims, and reconciles uncertain outcomes at most five times, at most once per run (a reconcile claim waits 45 seconds after the previous one), so the attempts span five scheduled runs. After that the operator reviews the request and cancels it from the page. `RuntimeMaxSec` bounds a run, and the n8n timeout is shorter.
- **Visibility.** Every run records its start, outcome, sanitized error and n8n correlation ID (`n8n-<execution id>`) in `mp_catalog_automation_status`. The page derives *processing*, *retry scheduled*, *not running* and *failing* from it. n8n keeps failed executions only and saves none of the idle minute-by-minute runs.
- **Exactly one executor per request.** Creation, link, publication, editorial check and visibility belong to `catalog-requests`. Item Groups belong to `catalog-metadata`. Remote shutdown stays with stock publication readback, and tax readiness with the catalog tax reconciler. The command-line executors remain for diagnosis; MushroomProcess claims make concurrent use safe.

## Consequences

- Product management needs no terminal step. Installation, authorization and rollback remain administrator deployment actions, documented in [Commerce operations](../../operations/commerce.md#automatic-catalog-request-processing-mushroomprocess-099).
- The endpoints and units have no `[Install]` section and are never enabled at boot. A restored or rebuilt host makes no remote write until authorized. The backup writer fence stops the sockets and drains running instances.
- Changing credentials changes the projection digest, which disables processing until it is re-authorized. This is intended: a credential change is a reviewed event.
- A new request type adds an executor to `catalog-requests` or a new component with its own projection, token and marker. It does not add an n8n expression copy of the rules.
