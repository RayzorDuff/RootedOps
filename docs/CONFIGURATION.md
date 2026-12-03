# Configuration reference

The checked-in `.env.example` documents configuration names and sample values. The private root `.env` is installation input; do not copy its values into source or change encryption keys during ordinary upgrades. Configure selected services before starting them.

## Where configuration lives

| Input | Ownership and use |
| --- | --- |
| `.env` | Database passwords, application secrets, URLs, integration switches and image selectors. Restricted to the installation owner and required services. |
| `docker/docker-compose.yml` plus private override | Core service wiring, networks, mounts, ports and startup dependencies. Use the same reviewed files/project name on every invocation. |
| Separate WordPress and scheduling Compose files | Independent projects, credentials and persistent volumes. |
| Rallly upstream `.env` | Separate credentials and installation configuration; the root `.env` does not replace it. |
| n8n/Appsmith/application databases | Saved workflows, credentials and datasource destinations; environment changes do not rewrite these records automatically. |
| Host Nginx, TLS and scheduler configuration | Administrator-managed routes, certificates and execution account. Templates do not install them automatically. |

The private production override in [INSTALL](../INSTALL.md) replaces unsafe public port mappings without changing source defaults. Keep it in protected recovery configuration. Avoid logging `docker compose config` output; use `config --quiet` for routine validation.

## Settings by responsibility

| Area | Important inputs | Required decision |
| --- | --- | --- |
| Databases | `SIG_DB_*`, `MP_BRIDGE_DB_*`, `NC_DB_*`, `DOCUMENSO_DB_*`, `ERPNEXT_DB_*` | Distinct database identities/passwords; internal connectivity; retain original values for data recovery. |
| ERPNext | `ERPNEXT_SITE_NAME`, `ERPNEXT_PUBLIC_URL`, `ERPNEXT_ADMIN_PASSWORD`, image/HRMS/ESS revisions | Site identity is not merely a DNS alias; select compatible applications before bootstrap. |
| Automation | `N8N_HOST`, `WEBHOOK_URL`, `N8N_EDITOR_BASE_URL`, `N8N_ENCRYPTION_KEY` | Correct HTTPS ingress and durable credential decryption. Legacy basic-auth fields do not replace owner setup. |
| Signing | `DOCUMENSO_PUBLIC_URL`, encryption/auth secrets, signing passphrase, SMTP | Compatible runtime image, approved readable P12 and authorized sender. |
| Commerce | `MP_SYNC_*`, Woo/customer switches, processor credentials | Keep publication, order intake, inventory and accounting ownership separate; enable only the accepted path. |
| Identity/mail | `ROOTEDOPS_AUTHENTIK_*`, `MAILFLOW_*`, `COMPOSE_PROFILES` | Dedicated secrets, explicit enrollment/application admission and separate mailbox authorization. |
| Backups | `BACKUP_*`, `LOCAL_STAGING_PARENT`, `REMOTE_BACKUP_ROOT`, `RCLONE_CONFIG_FILE`, `KEEP_DAILY_DAYS` | Correct backup owner, remote namespace, consistency mode and retention. |

Blank integration credentials, disabled flags and illustrative IDs are not working provider configuration. n8n environment access is enabled for existing workflows; protect editor access accordingly. Application feature/license availability must be checked against the installed upstream edition.

## Source defaults and installation state

Source defaults include global backups, disabled commerce timer fencing and empty optional profiles. A deployed installation can deliberately select other values. Do not turn a particular organization's settings or historical acceptance into new defaults for every user.

Image tags that float are not immutable recovery references. The backup inventory records actual image identities/platforms and required custom bytes. Never change a restored site's keys or rebuild from a floating tag to make startup succeed.

Configuration for specific tasks is documented in [operations](OPERATIONS.md). Detailed authority and integration contracts are indexed in [SPEC](SPEC.md).
