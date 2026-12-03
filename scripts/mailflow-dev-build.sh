#!/usr/bin/env bash
set -euo pipefail
mode="${1:-both}"
case "$mode" in both|backend|frontend) ;; *) echo "Usage: bash scripts/mailflow-dev-build.sh [both|backend|frontend]"; exit 2;; esac
[[ $# -le 1 ]] || exit 2
source "$(dirname "${BASH_SOURCE[0]}")/mailflow-dev-common.sh"
tag="dev-$SHORT"
log="$DEV/logs/build-$tag-$mode-$(date +%s).log"
builder=mailflow-dev-builder
cleanup() {
    docker buildx stop "$builder" >/dev/null 2>&1 || true
    kill "$KEEPALIVE" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if ! docker buildx inspect "$builder" >/dev/null 2>&1; then
    docker buildx create --name "$builder" --driver docker-container --driver-opt memory=3g --driver-opt cpu-period=100000 --driver-opt cpu-quota=200000
fi
echo "Revision $SHA; scope $mode" | tee "$log"
if [[ $mode != frontend ]]; then
    git archive "$SHA" | docker buildx build --builder "$builder" --load --progress plain --build-arg "BUILD_SHA=$SHA" --label "org.opencontainers.image.revision=$SHA" -f backend/Dockerfile -t "rootedops/mailflow-backend:$tag" - 2>&1 | tee -a "$log"
fi
if [[ $mode != backend ]]; then
    git archive "$SHA" | docker buildx build --builder "$builder" --load --progress plain --build-arg "VITE_BUILD_SHA=$SHA" --label "org.opencontainers.image.revision=$SHA" -f frontend/Dockerfile -t "rootedops/mailflow-frontend:$tag" - 2>&1 | tee -a "$log"
fi
docker image ls --filter "reference=rootedops/mailflow-*:$tag"
echo "Build complete: $tag ($mode). Log: $log"
