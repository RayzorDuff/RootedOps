#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
image=${ORGWORKS_APPSMITH_IMAGE:-appsmith/appsmith-ce:v2.4.2}
node_bin=${ORGWORKS_NODE_BIN:-node}
container=$(sudo -n docker run -d --pull never --network none --memory 4g --cpus 2 \
    --label org.rootedops.owner=orgworks-178 \
    -e APPSMITH_DISABLE_TELEMETRY=true -e APPSMITH_DISABLE_INTERCOM=true \
    -e APPSMITH_DISABLE_SIGNUP=false "$image")
cleanup() {
    sudo -n docker stop "$container" >/dev/null
    sudo -n docker container rm -v "$container" >/dev/null
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
attempt=0
until [ "$(sudo -n docker inspect "$container" --format '{{.State.Health.Status}}')" = healthy ]; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 36 ]; then
        echo 'Isolated Appsmith did not become healthy' >&2
        exit 1
    fi
    sleep 5
done
pid=$(sudo -n docker inspect "$container" --format '{{.State.Pid}}')
sudo -n nsenter -n -t "$pid" runuser -u "$(id -un)" -- env \
    "ORGWORKS_PLAYWRIGHT=${ORGWORKS_PLAYWRIGHT:-playwright}" \
    "ORGWORKS_APPSMITH_EXPORT=${ORGWORKS_APPSMITH_EXPORT:-}" \
    "$node_bin" tests/orgworks/native-appsmith.cjs
