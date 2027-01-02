# Troubleshooting

Begin with the installation's actual revision, Compose files, project name and private configuration. Keep diagnostic output private and inspect before changing data. A historical command against another host is not a repair procedure for yours.

| Symptom | Check and next step |
| --- | --- |
| Validation reports missing variables/files | Check selected `.env`, profile, bind source and override. Do not let Docker create directories where a certificate or configuration file is required. |
| Browser cannot reach an isolated service | Internal Docker networking can make host-side published ports unusable. Use the existing direct-container SSH tunnel in Getting started; do not disable recovery isolation. |
| Unexpected public database/application port | Review the resolved port model. Ordinary Compose overrides may append mappings; use supported replacement semantics and inspect actual bindings. |
| Documenso image build fails on upstream dependencies | Do not keep rebuilding floating main. Select a reviewed compatible image/build; retain keys, schema and certificate compatibility. |
| Documenso has no first administrator | Source disables signup. Complete a private approved first-account/role procedure for the selected version; registration is not automatic admin provisioning. |
| n8n sample admin credentials do not log in | Complete current n8n owner setup. Legacy basic-auth variables are not user management. Preserve its encryption key. |
| ERP site fails during initialization | Inspect MariaDB health and initializer/configurator exits, app-volume content and the complete `bash -lc` argument. Do not delete volumes or restart the full stack to hide partial state. |
| ERPNext backend is not started because a dependency failed | The backend waits for `erpnext-apps-init` and `erpnext-configurator` to succeed. Read the configurator log. It refuses a `common_site_config.json` that is not valid JSON and leaves it unchanged; repair that file or restore it from backup. |
| ERP source looks right but imports fail | Compare installed packages, runtime image and restored app source; source checksums alone cannot prove dependency compatibility. |
| Backup reports inventory drift | Reconcile real mounted volumes/binds and source identity. Keep drift rejection enabled; do not fabricate missing archives. |
| Backup writer does not drain | Check the two configured timer/service states and service results. The safeguard waits for natural completion; it does not kill in-flight work. |
| Mounted document tree is absent | Verify the expected FUSE/remote identity before using it. Do not accept an underlying local fallback directory or blanket `--allow-non-empty`. Preserve local data and rebind only reviewed consumers after remount. |
| Restore sees an existing marker/container/volume | Preserve the failed target and receipts. Use the supported investigation/clean-target process, not marker deletion. |
| TLS/callback or links use the wrong hostname | Reconcile DNS, proxy headers, application public URLs and saved datasource/workflow destinations. A redirect is not an identity-issuer migration. |

## Known usability limits

There is no turnkey production installer or validated minimum full-stack host size. Several image defaults float; the legacy Documenso build and multiline initializer rendering require explicit review. Some first-user setup and SMTP settings are upstream/version-specific rather than fully exposed by RootedOps environment variables. Existing deployment helpers can assume main or historical site defaults; always supply the actual site and inspect their behavior before use.

Recovery data verification is automated, but suppression/remapping and restored application startup remain a reviewed service-specific plan. These limits are documented rather than silently solved by changing runtime behavior in a documentation release.

See [INSTALL](../INSTALL.md), [operations](OPERATIONS.md) and the [technical specification index](SPEC.md). Exact historical failures and their dispositions are retained in engineering records.
