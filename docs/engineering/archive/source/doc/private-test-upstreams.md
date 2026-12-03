# Private upstreams on isolated Docker networks

Test3 reproduces #98: declared Docker loopback bindings do not accept host
connections while direct internal bridge addresses are reachable. Do not remove
network isolation or expose database/application ports to work around this.

`scripts/private_upstream.py` provides an optional loopback-only TCP path. It
requires a marked test configuration, an explicitly declared target port, exact
Compose project/service labels, and only internal project-owned live networks.
It resolves the running container on every connection; a changed bridge IP after
recreation is never cached. It rejects public/shared live networks and ports.
Traffic is streamed without logging requests, sessions, headers or SQL.

Example for the separate synthetic SignatureGate E2E project, whose private
configuration directory must contain `TEST_ENVIRONMENT` with value
`rootedops-synthetic-e2e`:

```bash
sudo python3 scripts/private_upstream.py /PRIVATE_E2E/compose.yml \
  --service appsmith-e2e --target-port 80 --listen-port 18088 --check-only
sudo python3 scripts/private_upstream.py /PRIVATE_E2E/compose.yml \
  --service appsmith-e2e --target-port 80 --listen-port 18088
sudo python3 scripts/private_upstream.py /PRIVATE_E2E/compose.yml \
  --service postgres-e2e --target-port 5432 --listen-port 15432
```

Run each persistent relay under a test-only systemd unit (example below), not an
unrecorded manual network change. Adapt the generated configuration path and
declared service/target/listen ports, and retain root ownership of the installed
unit/source. After Docker/host restart the listener returns; connections fail
closed until exactly one matching internal service is running. The relay does
not start containers, enable application writers, issue certificates or add public
routes. Run `--check-only` before relying on it and test container recreation and
host reboot separately.

`host_recovery.py publish` now probes every rendered private HTTP upstream before
writing vhosts or issuing TLS. An optional `--private-upstreams` JSON maps service
keys to relay addresses, for example `{"appsmith":"127.0.0.1:18081"}`. Unknown
services, non-loopback values and failed HTTP probes refuse publication. Existing
upstreams without overrides are also probed. A responding HTTP service is a
reachability check; it does not replace access-control or data-health acceptance.
Do not publish restored confidential data merely because this probe passes.

Production deployment and a general production relay are outside this change.
