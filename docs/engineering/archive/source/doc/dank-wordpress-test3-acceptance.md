# Isolated Test3 WordPress runtime acceptance

Run only after archive/data acceptance and test endpoint review. Keep the
original recovery inputs, quarantined payloads and private receipts unchanged.
The test service must use internal Docker networks and loopback-only ports.
Use `dank_wordpress_test_bindings.py` from the recovery branch to adopt only
byte-identical repository plugins when restored public-code permissions prevent
PHP reads. It retains the prior Compose; recreate only the isolated WordPress
service afterward. Never relax permissions on private quarantine directories.

The normal verifier retains the production canonical URL default. Explicit test
mode checks the marked deployment receipt and live network/port isolation:

```sh
sudo python3 scripts/dank-wordpress-production.py \
  --test-deployment .test-deployment --direct-docker
```

Test3 exposed Compose JSON's re-escaped PHP dollars. The verifier normalizes
only `WORDPRESS_CONFIG_EXTRA`; credentials and all other environment values
remain exact. Test-only `home` and `siteurl` must be
`https://shop-test3.dankmushrooms.net`. Preserve historical commerce identifiers,
order/customer IDs, GUIDs and source recovery site names.

Native acceptance uses the real restored Woo runtime, registered shipping
filters and REST handlers. Run after the verifier passes; do not change the
web service's commerce flags to execute this test:

```sh
umask 077
sudo python3 scripts/dank-wordpress-production.py \
  --test-deployment .test-deployment --direct-docker &&
sudo docker exec -i --user www-data \
  -e ROOTEDOPS_TEST_ACCEPTANCE=test3 \
  -e DANK_MP_WOO_ENABLED=1 -e DANK_MP_WOO_CUTOFF=1 \
  dank-store-test-dank-wordpress-1 php \
  < scripts/dank_wordpress_runtime_acceptance.php \
  > "$HOME/test3-wordpress-native.log" 2>&1
```

The flags affect only this child PHP process. The script requires CLI and exact
Test3 canonical options, disables cron, suppresses mail and rejects HTTP calls.
It uses artificial shipping rates, a new synthetic order/line and a temporary
manager inside a SQL transaction. It verifies tax-inclusive delivery/shipping/
pickup ordering, durable rejection of unproven completion, anonymous REST denial,
partial/final dispatch, duplicate/changed replay, excess quantity rejection,
exact durable dispatch proofs and stock/restock guards. It requires the
transaction to remain open, rolls back, and checks the durable order table to
exclude an object-cache false positive. No real product stock, customer order,
payment, label provider or external shipping-rate service is operated.

November 29, 2026 Test3 evidence: PHP lint and native execution return 0 at source
commit `dbfd7d1b8cc44b6661cec2343e899831f02327f3`; the private host files are
`~/test3-wordpress-runtime-20261129.{log,status}`. Runtime parity passes with
`e9abcef1d5b9f655ba133235bff2f32d041d35e7`. This does not establish external
provider checkout, label purchase, Appsmith Open Order navigation, WP-CLI runtime
or full commerce integration acceptance. Keep #166 open and PRs unmerged.
