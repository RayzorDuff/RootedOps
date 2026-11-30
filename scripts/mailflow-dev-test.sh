#!/usr/bin/env bash
set -euo pipefail
# Usage: bash scripts/mailflow-dev-test.sh [full|backend|frontend] [test path filters...]
mode="${1:-full}"
if (( $# )); then shift; fi
case "$mode" in full|backend|frontend) ;; *) echo "Invalid mode"; exit 2;; esac
if [[ $mode == full && $# != 0 ]]; then echo "Full mode does not accept filters"; exit 2; fi
source "$(dirname "${BASH_SOURCE[0]}")/mailflow-dev-common.sh"
run="mfdev-$(date +%s)-$$"
net="$run-net"; pg="$run-postgres"; work="$run-workspace"
log="$DEV/logs/test-$SHORT-$run.log"
cleanup() {
    docker rm -f -v "$run-install" "$run-test" "$pg" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
    docker volume rm "$work" >/dev/null 2>&1 || true
    kill "$KEEPALIVE" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "Revision $SHA; scope $mode" | tee "$log"
docker network create --internal "$net"
docker volume create "$work"
git archive "$SHA" | docker run --rm -i --name "$run-install" --cpus="$CPUS" --memory="$MEMORY" --mount "type=volume,source=$work,target=/workspace" node:22-alpine sh -ec '
    cd /workspace; tar -xf -
    if [ "$1" != frontend ]; then (cd backend; npm ci); fi
    if [ "$1" != backend ]; then (cd frontend; ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci); fi
' sh "$mode" 2>&1 | tee -a "$log"
if [[ $mode != frontend ]]; then
    docker run -d --name "$pg" --network "$net" --network-alias postgres --cpus=1 --memory=512m -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=mailflow_test postgres:16-alpine
    for i in $(seq 1 60); do
        docker exec "$pg" pg_isready -U postgres -d mailflow_test >/dev/null 2>&1 && break
        sleep 2
    done
    docker exec "$pg" pg_isready -U postgres -d mailflow_test
fi
docker run --rm --name "$run-test" --network "$net" --cpus="$CPUS" --memory="$MEMORY" --mount "type=volume,source=$work,target=/workspace" -e MAILFLOW_TEST_DATABASE_URL=postgres://postgres:postgres@postgres:5432/mailflow_test -e NODE_OPTIONS=--max-old-space-size=2048 node:22-alpine sh -ec '
    mode=$1; shift
    if [ "$mode" != frontend ]; then
        cd /workspace/backend
        npm run lint; npm run lint:plugins; node --check src/index.js
        npm test -- --maxWorkers=2 "$@"
    fi
    if [ "$mode" != backend ]; then
        cd /workspace/frontend
        npm run lint
        if [ "$#" -eq 0 ]; then
            npm run build
            npm test -- --test-concurrency=2
        else
            npm test -- --test-concurrency=2 "$@"
        fi
    fi
' sh "$mode" "$@" 2>&1 | tee -a "$log"
echo "Checks completed: $mode ($SHA). Log: $log"
