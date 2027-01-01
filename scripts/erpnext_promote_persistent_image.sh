#!/usr/bin/env bash
# Safely promote a verified ERPNext candidate image (built by scripts/erpnext_image_candidate.sh)
# to the configured persistent image tag (default: rootedops-erpnext:version-16) after tagging
# a timestamped rollback image and verifying zero-volume imports of rootedops_commerce and
# rootedops_payroll. Does NOT upgrade upstream Frappe/ERPNext base images.
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
CANDIDATE_TAG=""
TARGET_TAG=""
DRY_RUN=0
RECREATE=0

usage() {
  cat <<'EOF' >&2
Usage: bash scripts/erpnext_promote_persistent_image.sh --candidate rootedops-erpnext:review-NAME [options]

Options:
  --candidate TAG     Verified candidate tag built by scripts/erpnext_image_candidate.sh (required)
  --target TAG        Persistent image tag to update (default: rootedops-erpnext:<ERPNEXT_IMAGE_TAG or version-16>)
  --recreate          Recreate ERPNext services via docker compose after promoting the persistent tag
  --dry-run           Verify candidate and print promotion plan without modifying Docker tags or containers
EOF
  exit 2
}

while (($#)); do
  case "$1" in
    --candidate) (($# >= 2)) || usage; CANDIDATE_TAG="$2"; shift 2 ;;
    --target) (($# >= 2)) || usage; TARGET_TAG="$2"; shift 2 ;;
    --recreate) RECREATE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage ;;
  esac
done

[[ "$CANDIDATE_TAG" =~ ^rootedops-erpnext:review-[a-zA-Z0-9_.-]+$ ]] || {
  echo "Provide a verified candidate tag matching rootedops-erpnext:review-*" >&2
  exit 2
}

DOCKER=(sudo -n docker)
if [[ "${ERPNEXT_DOCKER_DIRECT:-0}" == "1" ]]; then
  DOCKER=(docker)
fi

if [[ -z "$TARGET_TAG" ]]; then
  env_tag="version-16"
  if [[ -f "$ROOT/.env" ]]; then
    parsed="$(awk -F= '/^ERPNEXT_IMAGE_TAG=/{print $2; exit}' "$ROOT/.env" | tr -d '[:space:]')"
    if [[ -n "$parsed" ]]; then
      env_tag="$parsed"
    fi
  fi
  TARGET_TAG="rootedops-erpnext:${env_tag}"
fi

echo "==> [1/4] Verifying candidate image ($CANDIDATE_TAG) with zero mounted volumes and zero network"
candidate_id="$("${DOCKER[@]}" image inspect "$CANDIDATE_TAG" --format '{{.Id}}')" || {
  echo "Candidate image not found: $CANDIDATE_TAG (build first with scripts/erpnext_image_candidate.sh --build)" >&2
  exit 1
}
"${DOCKER[@]}" run --rm --network none \
  --entrypoint /home/frappe/frappe-bench/env/bin/python "$candidate_id" -c '
import importlib
from importlib.metadata import version
from pathlib import Path
for name in ("rootedops_payroll", "rootedops_commerce"):
    mod = importlib.import_module(name)
    path = Path(mod.__file__).resolve()
    root = Path("/home/frappe/frappe-bench/apps") / name
    if not path.is_relative_to(root):
        raise SystemExit("Unexpected app import path: " + str(path))
    installed = version(name)
    if getattr(mod, "__version__", installed) != installed:
        raise SystemExit("Package and source version differ for " + name)
    print("VERIFIED_APP:", name, installed, path)
importlib.import_module("rootedops_commerce.live_order")
importlib.import_module("rootedops_commerce.routine_order")
importlib.import_module("rootedops_payroll.hooks")
'

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
rollback_tag="rootedops-erpnext:rollback-before-promote-${stamp}"
existing_id="$("${DOCKER[@]}" image inspect "$TARGET_TAG" --format '{{.Id}}' 2>/dev/null || true)"

source_revision=$("${DOCKER[@]}" image inspect "$candidate_id" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
base_id=$("${DOCKER[@]}" image inspect "$candidate_id" --format '{{index .Config.Labels "org.rootedops.base_image"}}')
echo "  SOURCE: $source_revision BASE: $base_id"
echo "==> [2/4] Promotion plan"
echo "  CANDIDATE: $CANDIDATE_TAG ($candidate_id)"
echo "  TARGET:    $TARGET_TAG (${existing_id:-<absent>})"
echo "  ROLLBACK:  $rollback_tag"

if (( DRY_RUN )); then
  echo "DRY_RUN_OK: candidate verified; no image tags or containers modified."
  exit 0
fi

[[ "$candidate_id" == "${APPROVED_CANDIDATE_ID:?review dry run first}" &&
   "$base_id" == "${APPROVED_BASE_ID:?supply rollback image ID}" &&
   "$source_revision" == "$(git -C "$ROOT" rev-parse HEAD)" &&
   "$existing_id" == "$base_id" && "$existing_id" != "$candidate_id" ]] ||
  { echo "Approval, source or rollback mismatch" >&2; exit 1; }
if (( RECREATE )) && [[ "${APPROVED_RECREATE_ID:-}" != "$candidate_id" ]]; then
  echo "Separate service recreation approval required" >&2; exit 1
fi
echo "==> [3/4] Preserving rollback tag and promoting persistent tag"
if [[ -n "$existing_id" && "$existing_id" != "$candidate_id" ]]; then
  "${DOCKER[@]}" tag "$existing_id" "$rollback_tag"
  echo "  ROLLBACK_TAGGED: $rollback_tag -> $existing_id"
fi
"${DOCKER[@]}" tag "$candidate_id" "$TARGET_TAG"
echo "  PROMOTED: $TARGET_TAG -> $candidate_id"

if (( RECREATE )); then
  echo "==> [4/4] Recreating ERPNext services with promoted persistent image"
  (
    cd "$ROOT"
    "${DOCKER[@]}" compose --env-file ./.env -f docker/docker-compose.yml up -d \
      erpnext-apps-init erpnext-backend erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-websocket erpnext-frontend
  )
else
  echo "==> [4/4] Service recreation skipped (pass --recreate in an approved window or run erpnext/deploy.sh erp.danks.store commerce)"
fi

echo "ERPNEXT_PERSISTENT_IMAGE_PROMOTED: target=$TARGET_TAG image=$candidate_id rollback=$rollback_tag"
