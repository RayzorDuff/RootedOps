# RootedOps 1.5.39

Adds a guarded loopback relay to reach isolated test containers when Docker
published ports do not accept host connections. Each connection resolves the
current container and checks its project, service, internal networks and ports.
Vhost publication now requires successful private HTTP probes. No public listener,
production change or automatic application startup. Phase patch; no tag.
