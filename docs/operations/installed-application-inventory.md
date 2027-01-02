# Installed application inventory

Run before planning a coordinated deployment (#384). It records what is actually installed so it can be compared with what CI qualified. Everything here is read-only; a report does not authorize a change.

## Collect

From the reviewed checkout on the deployment host:

```sh
umask 077
python3 scripts/inventory_installed_applications.py --sudo-docker --output PRIVATE_DIR/inventory.json
```

For each of n8n, Appsmith and the SignatureGate database it records the configured image reference, image ID, repository digests and version. For n8n it adds the database type, each workflow's ID, name and published version, the authentication setting of its inbound nodes, and unfinished execution counts. It also lists every container's name, image, state and published ports. For PostgreSQL it adds database size, table count, role names with their superuser and login flags, and session counts by role. The report contains no environment variables, credentials, webhook paths, other workflow content or application rows. Keep the report private: names of workflows and roles describe the installation.

`version_qualified` compares the version with the one CI exercises; `image_is_the_qualified_one` compares the digest. A `false` is a decision to make before deploying, not an error. A `problem` entry and exit code 1 mean that application could not be read.

### Review inbound authentication

The command prints a `REVIEW` line for each published webhook, form, chat or MCP trigger that has no authentication or no selected credential. The report lists them under `inbound_to_review`. Check each one in the n8n editor:

- A provider signature may be checked in a later node. Confirm that an unsigned request stops there before any data is read or written.
- A public page, such as the QR code resolver, may be open on purpose.
- Otherwise, unpublish the workflow or add authentication in an approved change.

Do not test by sending requests to a production webhook, and do not copy `REVIEW` lines into a public issue.

## Record by hand

Appsmith CE has no qualified read API for these. In the editor, without saving, pulling or deploying:

| Application | Record |
| --- | --- |
| SignatureGate and MushroomProcess | Application URL and ID; page IDs; who has access |
| | Git connection: none, or remote, branch and published commit |
| | Datasource names and the database host and name each one points to (never passwords) |
| SignatureGate | Which n8n inventory family (`PGSQL` or `Airtable`) the application calls |
| MushroomProcess | Export the application and check for shared Git sync IDs before any Git connection (MushroomProcess #219) |

A shared Git sync ID loses objects on Pull. `e2e/appsmith/unique_sync_ids.py EXPORT COPY` in MushroomProcess (#222) reports the shared ones and writes only the copy.

## Compare with the repositories

Then, still read-only, compare the installed definitions: `scripts/upgrade_database.py --dry-run` in SignatureGate and `install_n8n_workflows.py plan --project-workflows` here (once #385 and #388 are merged).
