# Optional and separately deployed services

Select services deliberately, preserve their own configuration and volumes, and budget resources before adding them. They are not all started by the core Compose file.

## Scheduling

Tymeslot uses `docker/scheduling/tymeslot.compose.yml` and the root private `.env`; Rallly uses its separately pinned upstream checkout and separate `.env`. Configure their own HTTPS URLs, SMTP identities and provider callbacks. Tymeslot organizers and public booking guests have different account needs. Rallly poll respondents need not become organizer accounts.

```bash
sudo docker compose --env-file .env -p rootedops-scheduling -f docker/scheduling/tymeslot.compose.yml config --quiet
sudo docker compose --env-file .env -p rootedops-scheduling -f docker/scheduling/tymeslot.compose.yml up -d
```

The Tymeslot source fixes a Gmail SMTP host and display-name default. If those are not your installation's settings, supply a reviewed private Compose override for SMTP/display identity and use that same override on every call; changing an unexposed `.env` field cannot alter the service. Complete the intended organizer's first-account setup privately, verify administrator access and then restrict registration/password login as appropriate. Public booking guests remain separate.

For Rallly, from the repository root on a fresh installation:

```bash
RALLLY_REVISION=$(python3 -c 'import sys; sys.path.insert(0,"scripts"); import host_recovery; print(host_recovery.RALLLY_REV)')
git clone https://github.com/lukevella/rallly-selfhosted.git docker/scheduling/rallly-selfhosted
git -C docker/scheduling/rallly-selfhosted checkout --detach "$RALLLY_REVISION"
(cd docker/scheduling/rallly-selfhosted && ./rallly.sh setup)
```

Use its interactive setup and generated `.env`: set your `DOMAIN`, `PROXY_MODE=external`, `WEB_PORT=127.0.0.1:3003` and authorized SMTP/support sender. Keep generated database/storage secrets intact and review `docker/scheduling/rallly.env.example` as a reference, not a replacement credential file. Then use `sudo ./rallly.sh start` and `sudo ./rallly.sh status` from the upstream checkout. Complete the intended organizer's email/login flow privately before exposing access. Organizer Google login, calendar/Meet authorization and mail credentials are distinct. Do not rerun fresh setup over an existing poll database.

Test conflict handling, booking/rescheduling/cancellation, poll finalization and intended notifications under approved test conditions. A schema migration may prevent image-only rollback. The full backup must include scheduling database/storage volumes and original encryption/storage keys.

## Webmail and identity

The `mail` and `identity` profiles are opt-in. Follow [identity and access](identity-and-access.md) rather than equating SSO login with mailbox readiness. MailFlow is a mail client; the underlying mail hosting provider and organizational lifecycle remain separate.

## LibreChat

The core definitions include separate adult and child LibreChat instances with separate databases/keys. Configure actual public URLs and authorized model-provider credentials, claim initial accounts privately and restore intended registration settings. Child configuration must not inherit adult/developer tools or secrets. Search/RAG services are not implicitly part of this deployment. GitHub MCP credentials, when selected, should have narrowly scoped read access.

## Omnigent

The `omnigent` profile is opt-in and runs the shared Omnigent server (`v0.24.0`) with dedicated PostgreSQL storage, Authentik OIDC, loopback-only ingress, and separate native host runners. It does not replace existing LibreChat or Kids AI deployments. Follow [Omnigent operations](omnigent.md) for digest verification, private `.env` validation, native runner registration, and TestN restore boundaries.

## Minecraft

The Minecraft profile is a separate family sidecar. Review EULA, actual transport, public address/ports and the persistent world path in current Compose before enabling it. It is not an HTTP application to route through Nginx. Do not infer network ports from historical Bedrock instructions: the current service defines additional transport mappings. World backups require the existing stop/capture/restart handling to avoid copying an active LevelDB world.

Old hostnames, map-install details, provider setup and earlier acceptance remain in the [engineering archive](../engineering/archive/README.md). Use current source and pinned upstream documentation when changing these services.
