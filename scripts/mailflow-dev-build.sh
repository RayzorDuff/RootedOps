#!/usr/bin/env bash
set -euo pipefail
mode="${1:-both}"
case "$mode" in both|backend|frontend) ;; *) echo "Usage: bash scripts/mailflow-dev-build.sh [both|backend|frontend]"; exit 2;; esac
[[ $# -le 1 ]] || exit 2
source "$(dirname "${BASH_SOURCE[0]}")/mailflow-dev-common.sh"
node_base="${MAILFLOW_NODE_BASE:-node:22-alpine}"
frontend_base="${MAILFLOW_FRONTEND_BASE:-caddy:2-alpine}"
if [[ ${MAILFLOW_RELEASE_BUILD:-0} == 1 ]]; then
    [[ $mode == both ]] || { echo "Release builds require both components"; exit 2; }
    for base in "$node_base" "$frontend_base"; do
        [[ $base =~ ^[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64}$ ]] || { echo "Release builds require immutable base image digests"; exit 2; }
    done
fi
tag="dev-$SHORT"
log="$DEV/logs/build-$tag-$mode-$(date +%s).log"
builder="${MAILFLOW_BUILDER:-mailflow-dev-builder}"
[[ $builder =~ ^[a-z0-9][a-z0-9-]*$ ]] || exit 2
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
downstream_release=""
upstream_sha=""
source_repo=""
license_id=""
if git -C "$REPO" cat-file -e "$SHA:downstream-release.json" 2>/dev/null; then
    meta_json="$(git -C "$REPO" show "$SHA:downstream-release.json")"
    downstream_release="$(printf '%s' "$meta_json" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("downstreamRelease",""))')"
    upstream_sha="$(printf '%s' "$meta_json" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("upstreamSha",""))')"
    source_repo="$(printf '%s' "$meta_json" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("sourceRepository",""))')"
    license_id="$(printf '%s' "$meta_json" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("license",""))')"
fi
extra_labels=()
backend_extra=()
frontend_extra=()
if [[ -n "$downstream_release" ]]; then
    extra_labels+=(--label "org.opencontainers.image.version=$downstream_release")
    backend_extra+=(--build-arg "APP_VERSION=$downstream_release" -t "rootedops/mailflow-backend:$downstream_release")
    frontend_extra+=(-t "rootedops/mailflow-frontend:$downstream_release")
fi
if [[ -n "$upstream_sha" ]]; then
    extra_labels+=(--label "org.rootedops.mailflow.upstream-revision=$upstream_sha")
fi
if [[ -n "$source_repo" ]]; then
    extra_labels+=(--label "org.opencontainers.image.source=$source_repo")
fi
if [[ -n "$license_id" ]]; then
    extra_labels+=(--label "org.opencontainers.image.licenses=$license_id")
fi
if [[ $mode != frontend ]]; then
    git archive "$SHA" | docker buildx build --builder "$builder" --load --progress plain --build-arg "NODE_BASE=$node_base" --build-arg "BUILD_SHA=$SHA" "${backend_extra[@]}" --label "org.rootedops.image.node-base=$node_base" --label "org.opencontainers.image.revision=$SHA" "${extra_labels[@]}" -f backend/Dockerfile -t "rootedops/mailflow-backend:$tag" - 2>&1 | tee -a "$log"
fi
if [[ $mode != backend ]]; then
    git archive "$SHA" | docker buildx build --builder "$builder" --load --progress plain --build-arg "NODE_BASE=$node_base" --build-arg "FRONTEND_BASE=$frontend_base" --build-arg "VITE_BUILD_SHA=$SHA" "${frontend_extra[@]}" --label "org.rootedops.image.node-base=$node_base" --label "org.rootedops.image.frontend-base=$frontend_base" --label "org.opencontainers.image.revision=$SHA" "${extra_labels[@]}" -f frontend/Dockerfile -t "rootedops/mailflow-frontend:$tag" - 2>&1 | tee -a "$log"
fi
docker image ls --filter "reference=rootedops/mailflow-*:$tag"
echo "Build complete: $tag ($mode). Log: $log"

if [[ $mode == both ]]; then
    mkdir -p "$DEV/releases/$SHA"
    docker image inspect "rootedops/mailflow-backend:$tag" "rootedops/mailflow-frontend:$tag" > "$DEV/releases/$SHA/build-images.json"
    echo "Matched image inspection recorded: $DEV/releases/$SHA/build-images.json"
fi
