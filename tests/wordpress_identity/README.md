# Native WordPress access tests

Disposable WordPress with the published OpenID Connect and Members plugins, this checkout's board bridge and library, and an identity provider simulated inside WordPress. Synthetic data only; `setup.sh` refuses to run outside GitHub Actions.

The `wordpress-auth-pilot.yml` workflow runs it. A passing run covers the disposable site only, not a real authentik, proxy cache or Drive sharing. See [identity acceptance](../../docs/engineering/acceptance/identity-access-gates.md).
