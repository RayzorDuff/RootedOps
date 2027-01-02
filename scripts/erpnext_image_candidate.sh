#!/usr/bin/env bash
set -Eeuo pipefail
# Candidate image only: never change live image tags, containers or volumes.
usage() {
  echo 'Usage: scripts/erpnext_image_candidate.sh [--build] [--from-existing-image IMAGE] [--tag rootedops-erpnext:review-NAME]'
  echo 'Default verifies an existing candidate. --build explicitly creates a new candidate.'
  echo '--from-existing-image layers ONLY rootedops_payroll and rootedops_commerce onto an existing image without upgrading ERPNext/Frappe/HRMS/ESS.'
  echo '--source-revision SHA (with --from-existing-image) takes the app sources from that commit, for a rollback image of installed code.'
}
build=false
tag=""
from_existing=""
source_revision=""
while (($#)); do
  case "$1" in
    --build) build=true; shift ;;
    --from-existing-image) (($# >= 2)) || { usage >&2; exit 2; }; from_existing="$2"; shift 2 ;;
    --source-revision) (($# >= 2)) && [[ "$2" =~ ^[0-9a-f]{40}$ ]] || { usage >&2; exit 2; }; source_revision="$2"; shift 2 ;;
    --tag) (($# >= 2)) || { usage >&2; exit 2; }; tag="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
if [[ -z "$from_existing" ]]; then
  [[ -f .env && -f docker/docker-compose.yml ]] || { echo "Missing deployment configuration" >&2; exit 1; }
fi
head_revision="$(git rev-parse HEAD)"
revision="${source_revision:-$head_revision}"
if [[ -n "$source_revision" ]]; then
  [[ -n "$from_existing" ]] || { echo "--source-revision requires --from-existing-image" >&2; exit 2; }
  git cat-file -e "$source_revision^{commit}" || { echo "Unknown source revision" >&2; exit 1; }
fi
tag="${tag:-rootedops-erpnext:review-${revision:0:12}}"
[[ "$tag" =~ ^rootedops-erpnext:review-[a-zA-Z0-9_.-]+$ ]] ||
  { echo "Refusing non-candidate image tag: $tag" >&2; exit 2; }
if "$build"; then
  if [[ -n "$from_existing" ]]; then
    sudo -n docker image inspect "$from_existing" >/dev/null 2>&1 ||
      { echo "Base image not found locally: $from_existing" >&2; exit 1; }
    echo "Building overlay candidate $tag from $revision on top of $from_existing (no ERPNext/Frappe upgrade)."
    base_id=$(sudo -n docker image inspect "$from_existing" --format '{{.Id}}')
    [[ "$base_id" == "${APPROVED_BASE_ID:?supply reviewed base image ID}" ]] || exit 1
    context=$(mktemp -d)
    trap 'rm -rf -- "$context"' EXIT
    cp "${FLIT_WHEEL:?supply reviewed flit_core 3.12.0 wheel}" "$context/flit_core-3.12.0-py3-none-any.whl"
    git archive "$head_revision" docker/erpnext-apps-overlay.Dockerfile | tar -xf - -C "$context"
    git show "$head_revision:docker/erpnext-assets.sh" > "$context/erpnext-assets.sh"
    git show "$head_revision:docker/erpnext-entrypoint.sh" > "$context/erpnext-entrypoint.sh"
    git archive "$revision" erpnext/apps/rootedops_commerce erpnext/apps/rootedops_payroll | tar -xf - -C "$context"
    sudo -n docker build --pull=false \
      -f "$context/docker/erpnext-apps-overlay.Dockerfile" \
      --build-arg "BASE_IMAGE=${from_existing}" \
      --label "org.opencontainers.image.revision=$revision" \
      --label "org.rootedops.base_image=$base_id" \
      --tag "$tag" "$context"
    [[ "$(sudo -n docker image inspect "$from_existing" --format '{{.Id}}')" == "$base_id" ]] || exit 1
  else
    compose=(sudo -n docker compose --env-file ./.env -f docker/docker-compose.yml)
    mapfile -t args < <("${compose[@]}" config --format json |
      python3 -c '
import json,sys
cfg=json.load(sys.stdin)
values=cfg["services"]["erpnext-backend"]["build"]["args"]
for key in ("ERPNEXT_IMAGE_TAG","ERPNEXT_HRMS_BRANCH","ERPNEXT_ESS_BRANCH"):
    val=values.get(key)
    if not isinstance(val,str) or not val or "\n" in val:
        raise SystemExit("Missing or invalid image build arg: "+key)
    print(val)
')
    (("${#args[@]}" == 3)) || { echo "Cannot resolve image build arguments" >&2; exit 1; }
    echo "Building candidate $tag from $revision; live Compose tag remains untouched."
    git archive "$revision" docker/erpnext-custom.Dockerfile docker/fetch-frappe-app.sh \
      docker/erpnext-assets.sh docker/erpnext-entrypoint.sh \
      erpnext/apps/rootedops_commerce erpnext/apps/rootedops_payroll | \
      sudo -n docker build --pull=false \
      -f docker/erpnext-custom.Dockerfile \
      --build-arg "ERPNEXT_IMAGE_TAG=${args[0]}" \
      --build-arg "ERPNEXT_HRMS_BRANCH=${args[1]}" \
      --build-arg "ERPNEXT_ESS_BRANCH=${args[2]}" \
      --label "org.opencontainers.image.revision=$revision" \
      --tag "$tag" -
  fi
fi
image_id=$(sudo -n docker image inspect "$tag" --format '{{.Id}}') ||
  { echo "Candidate image missing; rerun with --build" >&2; exit 1; }
image_revision=$(sudo -n docker image inspect "$image_id" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
[[ "$image_revision" == "$revision" ]] ||
  { echo "Candidate image source revision differs from HEAD; rebuild the candidate" >&2; exit 1; }
echo "Verifying $tag with no mounted volumes and no network"
sudo -n docker run --rm --network none \
  --entrypoint /home/frappe/frappe-bench/env/bin/python "$image_id" -c '
from pathlib import Path
import importlib
from importlib.metadata import version
for name in ("rootedops_payroll","rootedops_commerce"):
    mod=importlib.import_module(name)
    path=Path(mod.__file__).resolve()
    root=Path("/home/frappe/frappe-bench/apps") / name
    if not path.is_relative_to(root):
        raise SystemExit("Unexpected app import path: "+str(path))
    installed = version(name)
    if getattr(mod, "__version__", installed) != installed:
        raise SystemExit("Package and source version differ for " + name)
    print(name, installed, path)
importlib.import_module("rootedops_commerce.live_order")
importlib.import_module("rootedops_payroll.hooks")
required = Path("/home/frappe/frappe-bench/image-assets/required.json")
if not required.is_file():
    raise SystemExit("The image has no built assets (#369)")
'
echo "Candidate imports passed; no production container or volume changes."
printf 'Source revision: %s\nImage ID: %s\n' "$revision" "$image_id"
sudo -n docker image inspect "$image_id" --format 'Registry digests: {{json .RepoDigests}}'
