# Commerce runtime observation, December 11 2026 UTC

Use the [reviewed register, dependency classes and all retirement gates](https://github.com/RayzorDuff/RootedOps/blob/7a1d9ad2e336a12a3a13499e033bff9ddc5ac2b1/docs/engineering/acceptance/ecwid-retirement-readiness.md) as the specification for this supplement. PR #223 remains separate. Keep Ecwid active.

| Installed evidence | Interpretation |
|---|---|
| RootedOps home checkout f361542, 1.7.0, tracked files clean with untracked extras. MP home and shipping REVISION ba1a883. SignatureGate home 6911568 vs main 5e75b91 | Checkout observations only. Verify loaded processes, images, migrations and Appsmith separately. |
| dank-woo-stock.timer enabled, 60 s. Service succeeded 22:06:04–12. Separate opening-code copy of commerce_stock_publish_local.py hashes equal to main | Updating main alone can leave this writer behind. Verify imports and disable competing publication before switching to dynamic mapping. One 8 s run cannot establish overlap safety or population. |
| dank-customer-inbox and dank-woo-order-inbox active. Customer uses checkout runtime, orders use separate pilot launcher. Customer sync runs 15 s after exit | 21:00–22:00 customer journal showed 226 idle responses. No visible stock/order journal entries for that window. No evidence of throughput, delivery, retries, backlog age or destination readback. |
| USPS template installed, 30 s inactive interval | Verify instantiated timers and authorization independently. |
| November customer CSV and opening stock order snapshot | Delivered awaiting payment and paid awaiting processing both present. Snapshot lacks full financial detail. Match holds and cash before admission or posting. |

## Private inspection packet

Run locally as an authorized reader. Docker socket and user cron were denied. Keep all results private. Until measured, every unobserved field in the linked register is unknown, including active legacy workflow bindings.

~~~sh
docker ps --format '{{.Names}} {{.Image}} {{.ID}}'
docker stats --no-stream
systemctl list-timers --all
systemctl list-units --all 'dank-*'
crontab -l
ls -l /etc/cron.d
journalctl --since '24 hours ago' -u dank-woo-stock -u dank-customer-sync -u dank-woo-order-inbox
docker exec "$ERP_BACKEND" bench version
docker exec "$ERP_BACKEND" bench --site "$SITE" list-apps
docker exec "$WP" php -r 'include "wp-includes/version.php"; echo $wp_version;'
docker exec "$WP" grep -riE '^[ *]*Version:' wp-content/plugins wp-content/mu-plugins
psql "$N8N_READER" -X -v ON_ERROR_STOP=1 <<'SQL'
BEGIN READ ONLY;
SELECT id,name,active,"updatedAt" FROM workflow_entity;
SELECT "workflowId",status,count(*),max("stoppedAt"),avg("stoppedAt"-"startedAt"),min("startedAt") FILTER (WHERE "stoppedAt" IS NULL) FROM execution_entity WHERE "startedAt">now()-interval '7 days' GROUP BY 1,2;
ROLLBACK;
SQL
psql "$MP_READER" -X <<'SQL'
BEGIN READ ONLY;
SELECT event_object_table,trigger_name,action_statement FROM information_schema.triggers;
SELECT table_schema,table_name FROM information_schema.tables WHERE table_name ~ 'migrat|fulfill|order|reserv|payment';
ROLLBACK;
SQL
mysql --login-path=erp-reader "$ERP_DB" <<'SQL'
START TRANSACTION READ ONLY;
SELECT name,default_currency FROM tabCompany;
SELECT name,company,account_type,root_type,disabled FROM tabAccount;
SELECT name,company,posting_date,reference_no,paid_to FROM `tabPayment Entry` WHERE docstatus=1 ORDER BY posting_date DESC LIMIT 100;
SELECT name,posting_date,cheque_no,docstatus FROM `tabJournal Entry` WHERE user_remark LIKE '%Clover%';
SELECT status,count(*) FROM `tabBank Transaction` GROUP BY status;
SELECT method,stopped FROM `tabScheduled Job Type`;
ROLLBACK;
SQL
mysql --login-path=woo-reader "$WP_DB" <<'SQL'
START TRANSACTION READ ONLY;
SELECT hook,status,count(*),min(scheduled_date_gmt) FROM wp_actionscheduler_actions GROUP BY hook,status;
SELECT topic,status FROM wp_wc_webhooks;
SELECT status,count(*) FROM wp_wc_orders GROUP BY status;
ROLLBACK;
SQL
~~~

Use configured service names, reader profiles, actual WP prefix and authoritative HPOS or legacy storage. Export published/editor Appsmith actions and n8n nodes privately. Compare IDs, hashes, schedules, pagination, scopes and destinations with source. Check Frappe queues, hooks, WP cron, feeds, embeds and credential usage. Record owner, network limits, retry windows and oldest unacknowledged event per writer. Separate history-key rows from live counts. Join by site and order ID through inbox, MP reservations and dispatch acknowledgments, ERP customer/contact, order, invoice, payment, clearing GL and reconciled bank line. Sample each lifecycle state and anti-join both directions. Quarantine multiple matches, unmatched events, stale holds and differing totals. Preserve danks.store as a ledger key.

## Recovery and later retirement

No current complete bundle or successful restore verified. Follow [recovery steps 1–4](../../operations/backup-and-recovery.md) on a fresh disposable host. Prestage images, deny all outbound traffic at the hypervisor before restore, mask timers and disable cron, workers, webhooks and schedulers. Validate timestamp, successful backup receipt, checksums, inventory and independent Ecwid archive. Compare ERP, MP, WP media/database, n8n executions, configuration, mappings and receipt counts. With synthetic credentials only, replay duplicate fixtures and require unchanged receipts, zero new postings and no network traffic. Destroy disposable target after recording results.

Only after separate approval and ID review, deactivate each confirmed Ecwid-only n8n workflow with
`curl --fail --config "$PRIVATE_N8N_CONFIG" -X POST "$N8N_API/workflows/$ID/deactivate"`
(API root includes /api/v1). GET the same workflow and verify active=false, observe two scheduling cycles and confirm replacement readbacks. Never disable a shared workflow. Preserve exports for rollback by approved reactivation. No blanket subscription, hostname or credential removal.
