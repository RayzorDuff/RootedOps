# Test WordPress cron guard

Generated isolated Rooted Psyche and Dank WordPress services explicitly define
DISABLE_WP_CRON=true through WORDPRESS_CONFIG_EXTRA. Source production Compose
configuration is preserved. This prevents request-triggered cron scheduling in
restored test sites; server network isolation remains independently required.
Do not run explicit WP-CLI cron commands against recovered jobs during rehearsal.

The November 30 grouped/global capture comparison found changes only in Authentik
task/log/cache tables and three WordPress option transients, including doing_cron.
Native inspection showed DISABLE_WP_CRON was undefined in the running Dank clone.
Both captures and original inputs are retained. This follow-up hardens future test
generation and the existing clone; it does not retroactively change those captures
or prove production-equivalent scheduling behavior.

For an existing marked Test3 deployment, preserve its private generated YAML,
verify the marker, internal networks and loopback bindings, then apply the helper
only to the two named WordPress service definitions. Recreate the running Dank
container using the same image and named volumes. Recreate Rooted Psyche WordPress
stopped if it was stopped before the change. Preserve every other service state.

Record before/after image and persistent volume/bind identities, verify runtime
DISABLE_WP_CRON=true, site URLs, WordPress health and all four Dank must-use plugin
hashes after recreation. A temporary official checksum-verified WP-CLI PHAR may be
copied into container /tmp for read-only checks; this does not add it to the source
image. Do not reset database credentials, delete data volumes, activate restored
providers or modify production.

Native November 30 acceptance passed eight assertions in the private receipt
`test3-wp-cron-apply-20261130-163013/result.json`: exact running set, other container
identities, images and persistent mounts, four must-use plugin hashes, cron and
test URLs, installed core, HTTP 200 and the still-stopped Rooted Psyche writer.
The preflight normalizes Compose's escaped dollar signs when comparing generated
environment values with Docker's runtime values. Its earlier failed preflight
made no changes and remains preserved.

A targeted repeat made twelve HTTP requests after recreation. Every request
returned 200, runtime cron stayed disabled and hashes of the cron schedule and
lock-related options stayed unchanged. Receipt: `test3-wp-cron-targeted-repeat.json`.
This verifies the correction without replacing Candidate C or repeating a whole
capture: the producer did not change and the previous four table differences
remain explicit. Theme transient caching and Authentik background activity are
separate from request-triggered cron and still require consistency review.
