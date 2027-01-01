#!/usr/bin/env bash
# Publish only a committed matched build, then verify anonymous recovery by digest.
set -euo pipefail
[[ $# -eq 1 && $1 =~ ^[a-f0-9]{40}$ ]] || { echo "Usage: bash scripts/mailflow-dev-publish.sh ACCEPTED_SOURCE_SHA"; exit 2; }
accepted=$1
rootedops_scripts=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$rootedops_scripts/mailflow-dev-common.sh"
trap 'kill "$KEEPALIVE" 2>/dev/null || true' EXIT
[[ $accepted == "$SHA" ]] || { echo "Checkout differs from accepted source"; exit 2; }
namespace="${MAILFLOW_REGISTRY_NAMESPACE:-ghcr.io/rayzorduff}"
[[ $namespace =~ ^[a-z0-9][a-z0-9._:/-]*$ ]] || exit 2
release="$DEV/releases/$SHA"
[[ -f $release/build-images.json ]] || { echo "Build both images first"; exit 2; }
[[ ! -e $release/registry.json ]] || { echo "Existing accepted receipt; do not republish"; exit 2; }
node_base=
for component in backend frontend; do
    local_image="rootedops/mailflow-$component:dev-$SHORT"
    expected_id=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))[["backend","frontend"].index(sys.argv[2])]["Id"])' "$release/build-images.json" "$component")
    [[ $(docker image inspect --format '{{.Id}}' "$local_image") == "$expected_id" ]] || { echo "Local image differs from the recorded paired build"; exit 2; }
    for label in org.opencontainers.image.revision org.rootedops.image.node-base; do
        value=$(docker image inspect --format "{{index .Config.Labels \"$label\"}}" "$local_image")
        if [[ $label == org.opencontainers.image.revision ]]; then
            [[ $value == "$SHA" ]] || { echo "Image source mismatch"; exit 2; }
        else
            [[ $value =~ @sha256:[a-f0-9]{64}$ ]] || { echo "Release image base must be immutable"; exit 2; }
            [[ -z $node_base || $node_base == "$value" ]] || { echo "Paired images use different Node bases"; exit 2; }
            node_base=$value
        fi
    done
    if [[ $component == frontend ]]; then
        value=$(docker image inspect --format '{{index .Config.Labels "org.rootedops.image.frontend-base"}}' "$local_image")
        [[ $value =~ @sha256:[a-f0-9]{64}$ ]] || { echo "Frontend runtime base must be immutable"; exit 2; }
    fi
done
# Check both local candidates before the first registry mutation.
for component in backend frontend; do
    remote="$namespace/mailflow-$component:$SHA"
    docker tag "rootedops/mailflow-$component:dev-$SHORT" "$remote"
    docker push "$remote"
done
# Resolve only the pushed repositories, never a different locally cached digest.
: > "$release/images.env"
for component in backend frontend; do
    docker image inspect "$namespace/mailflow-$component:$SHA" | python3 -c '
import json,sys
component,namespace=sys.argv[1:]
refs=[r for r in json.load(sys.stdin)[0].get("RepoDigests",[]) if r.startswith(namespace+"/mailflow-"+component+"@sha256:")]
if len(refs)!=1: raise SystemExit("Expected exactly one pushed repository digest")
print("MAILFLOW_"+component.upper()+"_IMAGE="+refs[0])
' "$component" "$namespace" >> "$release/images.env"
done
# docker() is a shell function; the verifier uses the CLI via sudo's normal PATH.
sudo -n python3 "$rootedops_scripts/mailflow_release.py" --env-file "$release/images.env" --source-sha "$SHA" --output "$release/registry.json"
sudo -n chown "$(id -u):$(id -g)" "$release/registry.json"
echo "Immutable recovery references verified. Review $release/images.env and registry.json. No services started."
