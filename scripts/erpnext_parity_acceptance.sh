#!/usr/bin/env bash
# Disposable GitHub runner only (#361): reproduce production's stale persistent image
# behind a current apps volume, then prove promotion, recreation, repeat, fresh-volume,
# rollback and restore with hash evidence. Creates containers, volumes and ./.env.
set -Eeuo pipefail

[[ "${GITHUB_ACTIONS:-}" == true && "${ERPNEXT_PARITY_ACCEPTANCE:-}" == 1 ]] || {
  echo "Refusing: this runs only as isolated CI acceptance." >&2; exit 2; }
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
[[ ! -e .env ]] || { echo "Refusing: .env already exists." >&2; exit 2; }

IMAGE_SOURCE=313b82555c148427733e1d285826377d3cca7537   # commit of production's persistent image
INSTALLED=90f8bf638b8e617b8fb2489f52115a16655870db      # commit production runs
# The platform recorded on production, the same pins as erpnext-payroll-acceptance.yml (#369).
# A floating tag would prove recovery on a platform production does not run.
BASE_IMAGE="${ERPNEXT_PARITY_BASE_IMAGE:-frappe/erpnext:v16.13.0}"
HRMS="${ERPNEXT_PARITY_HRMS:-be4178aa04054ceece66d2c9ea157552962bd663}"
ESS="${ERPNEXT_PARITY_ESS:-e13041752c1a218d6954ce9d7a2145031e762fa6}"
HEAD_SHA="$(git rev-parse HEAD)"
SITE=erp-acceptance.test
EVIDENCE="${EVIDENCE_DIR:?}"; mkdir -p "$EVIDENCE"
WORK="$(mktemp -d)"
TAG=rootedops-erpnext:version-16
SERVICES=(erpnext-backend erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-websocket erpnext-frontend)

sed -e "s/^ERPNEXT_SITE_NAME=.*/ERPNEXT_SITE_NAME=$SITE/" -e "s|^ERPNEXT_PUBLIC_URL=.*|ERPNEXT_PUBLIC_URL=http://$SITE|" \
    -e 's/^ERPNEXT_INSTALL_COMMERCE=.*/ERPNEXT_INSTALL_COMMERCE=1/' .env.example > .env
# A public origin the backend and workers can really fetch from.
sed -i 's|^ERPNEXT_PUBLIC_URL=.*|ERPNEXT_PUBLIC_URL=http://erpnext-frontend:8080|' .env
chmod 600 .env
COMPOSE=(sudo docker compose --env-file ./.env -f docker/docker-compose.yml)
once() { "${COMPOSE[@]}" --profile erpnext-init up --no-deps --no-build --exit-code-from "$1" "$1"; }
bench_() { "${COMPOSE[@]}" exec -T erpnext-backend bench --site "$SITE" "$@"; }
parity() { python3 -B scripts/erpnext_image_parity.py "$@"; }
ready() {
  for _ in $(seq 1 90); do
    curl -fsS -H "Host: $SITE" http://127.0.0.1:8086/api/method/ping >/dev/null 2>&1 && return 0
    sleep 2
  done
  "${COMPOSE[@]}" logs --tail 80 erpnext-backend erpnext-frontend; return 1
}
# What a browser needs besides pages: every asset the image requires, byte for byte through the
# frontend, and the websocket. A missing file fails acceptance (#369).
surface() {
  sudo docker exec -i erpnext-frontend python3 - "$SITE" < scripts/erpnext_assets_check.py || return 1
  for _ in $(seq 1 30); do
    if curl -fsS -H "Host: $SITE" "http://127.0.0.1:8086/socket.io/?EIO=4&transport=polling" 2>/dev/null | grep -q '"sid"'; then
      echo "PASS websocket handshake"; return 0
    fi
    sleep 2
  done
  echo "The websocket service does not answer" >&2
  "${COMPOSE[@]}" logs --tail 40 erpnext-websocket >&2; return 1
}
step() { printf '\n=== %s ===\n' "$1"; }

step "Build the image production was promoted from, and install a site on it"
git worktree add -q "$WORK/old" "$IMAGE_SOURCE"
# Pulled first so the recorded upstream digest is the one the build uses.
sudo docker pull -q "$BASE_IMAGE"
upstream="$(sudo docker image inspect "$BASE_IMAGE" --format '{{json .RepoDigests}}')"
sudo docker build -q -f "$WORK/old/docker/erpnext-custom.Dockerfile" \
  --build-arg ERPNEXT_BASE_IMAGE="$BASE_IMAGE" --build-arg ERPNEXT_HRMS_BRANCH="$HRMS" --build-arg ERPNEXT_ESS_BRANCH="$ESS" \
  --label "org.opencontainers.image.revision=$IMAGE_SOURCE" -t "$TAG" "$WORK/old"
old_id="$(sudo docker image inspect "$TAG" --format '{{.Id}}')"
"${COMPOSE[@]}" up -d --no-build erpnext-db erpnext-redis-cache erpnext-redis-queue
once erpnext-apps-init
once erpnext-configurator
once erpnext-bootstrap
"${COMPOSE[@]}" up -d --no-deps --no-build "${SERVICES[@]}"
ready

step "Reproduce the drift: sources newer than the image in the shared volume (the retired deploy path)"
git archive "$HEAD_SHA" erpnext/apps/rootedops_commerce |
  sudo docker exec -i -u 0 erpnext-backend tar -xf - -C /home/frappe/frappe-bench/apps/rootedops_commerce --strip-components=3
sudo docker exec -u 0 erpnext-backend chown -R frappe /home/frappe/frappe-bench/apps/rootedops_commerce
bench_ migrate >/dev/null
# The frontend last: it resolves the backend once, and a joint restart can hand out new addresses.
"${COMPOSE[@]}" restart "${SERVICES[@]:0:5}"
"${COMPOSE[@]}" restart erpnext-frontend; ready
expected="$(git diff --name-only "$IMAGE_SOURCE" "$HEAD_SHA" -- erpnext/apps/rootedops_commerce | wc -l)"
if parity report --image "$TAG" --app rootedops_commerce --evidence "$EVIDENCE/before.json" | tee "$WORK/before.log"; then
  echo "The drift was not detected" >&2; exit 1
fi
found="$(grep -c '^DIFF: persistent-image ' "$WORK/before.log")"
[[ "$found" == "$expected" ]] || { echo "Expected $expected image differences, found $found" >&2; exit 1; }
if ./erpnext/deploy.sh "$SITE" all --revision "$HEAD_SHA"; then echo "A stale image was deployed" >&2; exit 1; fi
bench_ backup --with-files | tee "$WORK/backup.log"

step "Build rollback (installed commit) and release candidates from the running platform, then promote"
python3 -m pip download -q --no-deps flit_core==3.12.0 -d "$WORK/wheel"
export FLIT_WHEEL="$WORK/wheel/flit_core-3.12.0-py3-none-any.whl" APPROVED_BASE_ID="$old_id"
bash scripts/erpnext_image_candidate.sh --build --from-existing-image "$TAG" --source-revision "$INSTALLED" \
  --tag rootedops-erpnext:review-rollback
bash scripts/erpnext_image_candidate.sh --build --from-existing-image "$TAG" --tag rootedops-erpnext:review-release
export APPROVED_CANDIDATE_ID="$(sudo docker image inspect rootedops-erpnext:review-release --format '{{.Id}}')"
rollback_id="$(sudo docker image inspect rootedops-erpnext:review-rollback --format '{{.Id}}')"
# The command the entrypoint falls back to must be the one the base image declares.
declared="$(sudo docker image inspect "$BASE_IMAGE" --format '{{join .Config.Cmd " "}}')"
echo "base command: $declared"
sudo docker run --rm --network none --entrypoint cat rootedops-erpnext:review-release \
  /home/frappe/frappe-bench/image-assets/required.json > "$EVIDENCE/required.json"
bash scripts/erpnext_promote_persistent_image.sh --candidate rootedops-erpnext:review-release --dry-run
bash scripts/erpnext_promote_persistent_image.sh --candidate rootedops-erpnext:review-release

step "Deploy, recreate every service, and verify again"
./erpnext/deploy.sh "$SITE" all --revision "$HEAD_SHA"; ready
running="$(sudo docker exec erpnext-backend bash -c "tr '\\0' ' ' </proc/1/cmdline")"
echo "running command: $running"
[[ "$running" == *"--chdir=${declared#*--chdir=} " ]] || { echo "The entrypoint does not start the base image's command" >&2; exit 1; }
parity report --image "$TAG" --evidence "$EVIDENCE/deployed.json"
"${COMPOSE[@]}" up -d --force-recreate --no-deps --no-build "${SERVICES[@]}"; ready
parity report --image "$TAG" --evidence "$EVIDENCE/recreated.json"
surface | tee "$EVIDENCE/surface-recreated.txt"
bench_ migrate
bench_ list-apps | tee "$EVIDENCE/installed-apps.txt"
# With the payroll notification release: its schema arrived over the upgraded volume and
# the running workers execute the same payroll code as the committed source (#357).
identity=erpnext/apps/rootedops_payroll/rootedops_payroll/tests/acceptance/identity.py
if [[ -f "$identity" ]]; then
  code="$(python3 "$identity" erpnext/apps/rootedops_payroll/rootedops_payroll)"
  "${COMPOSE[@]}" exec -T erpnext-backend bash -c "cd /home/frappe/frappe-bench/sites &&
    ../env/bin/python -m rootedops_payroll.tests.acceptance.identity $SITE $code" | tee "$EVIDENCE/payroll-workers.txt"
fi

step "Repeating the deployment changes nothing"
./erpnext/deploy.sh "$SITE" all --revision "$HEAD_SHA"; ready
[[ "$(sudo docker image inspect "$TAG" --format '{{.Id}}')" == "$APPROVED_CANDIDATE_ID" ]]
parity report --image "$TAG" --evidence "$EVIDENCE/repeated.json"

step "A lost apps volume is rebuilt from the image without reverting code"
volume="$(sudo docker inspect erpnext-backend --format '{{range .Mounts}}{{if eq .Destination "/home/frappe/frappe-bench/apps"}}{{.Name}}{{end}}{{end}}')"
"${COMPOSE[@]}" rm -sf "${SERVICES[@]}" erpnext-apps-init erpnext-configurator erpnext-bootstrap
sudo docker volume rm "$volume"
once erpnext-apps-init
once erpnext-configurator
"${COMPOSE[@]}" up -d --no-deps --no-build "${SERVICES[@]}"; ready
parity report --image "$TAG" --evidence "$EVIDENCE/fresh-volume.json"
surface | tee "$EVIDENCE/surface-fresh-volume.txt"

step "Lost asset volumes are filled again from the image"
"${COMPOSE[@]}" up -d --force-recreate --renew-anon-volumes --no-deps --no-build "${SERVICES[@]}"; ready
surface | tee "$EVIDENCE/surface-fresh-assets.txt"

step "Commerce acceptance on the recreated services"
# The native tests load these CI-only helpers from /opt, outside the application code.
sudo docker exec -u 0 erpnext-backend mkdir -p /opt/identity /opt/history
sudo docker cp scripts/erpnext_identity_frappe.py erpnext-backend:/opt/identity/
sudo docker cp config/erpnext-integration-identities erpnext-backend:/opt/identity/profiles
for helper in accounting readback; do
  sudo docker cp "scripts/commerce_history_${helper}_erp.py" erpnext-backend:/opt/history/
done
bench_ set-config allow_tests true
bench_ run-tests --app rootedops_commerce

step "Payroll app tests on the recreated services"
bench_ run-tests --app rootedops_payroll

step "Restore the pre-promotion backup into this disposable site"
database="$(sed -n 's/^Database *: *\([^ ]*\).*/\1/p' "$WORK/backup.log")"
[[ -n "$database" ]]
bench_ --force restore "${database#./}" --db-root-password "$(sed -n 's/^ERPNEXT_DB_ROOT_PASSWORD=//p' .env)"
bench_ migrate
surface | tee "$EVIDENCE/surface-restored.txt"

step "Roll back to the image of the installed commit, then forward again"
sudo docker tag "$rollback_id" "$TAG"
parity sync --image "$TAG"
"${COMPOSE[@]}" up -d --force-recreate --no-deps --no-build "${SERVICES[@]}"; ready
parity report --image "$TAG" --revision "$INSTALLED" --evidence "$EVIDENCE/rolled-back.json"
surface | tee "$EVIDENCE/surface-rolled-back.txt"
sudo docker tag "$APPROVED_CANDIDATE_ID" "$TAG"
parity sync --image "$TAG"
"${COMPOSE[@]}" up -d --force-recreate --no-deps --no-build "${SERVICES[@]}"; ready
bench_ migrate
parity report --image "$TAG" --evidence "$EVIDENCE/rolled-forward.json"
surface | tee "$EVIDENCE/surface-rolled-forward.txt"

step "The image without built assets, started on the volumes the new one filled, still serves the platform"
sudo docker tag "$old_id" "$TAG"
parity sync --image "$TAG"
"${COMPOSE[@]}" up -d --force-recreate --no-deps --no-build "${SERVICES[@]}"; ready
# That image has no manifest of its own, so the release's is used: every file must still be served.
sudo docker cp "$EVIDENCE/required.json" erpnext-frontend:/tmp/required.json
sed "s|bench / 'image-assets' / 'required.json'|Path('/tmp/required.json')|;s|bench / 'image-assets' / 'assets.json'|served|" \
  scripts/erpnext_assets_check.py | sudo docker exec -i erpnext-frontend python3 - "$SITE" | tee "$EVIDENCE/surface-original-image.txt"
sudo docker tag "$APPROVED_CANDIDATE_ID" "$TAG"
parity sync --image "$TAG"
"${COMPOSE[@]}" up -d --force-recreate --no-deps --no-build "${SERVICES[@]}"; ready

step "Integrated lifecycle: from the installed commit with an unexpected file, interrupted, resumed, rolled back"
sudo docker tag "$rollback_id" "$TAG"
parity sync --image "$TAG"
"${COMPOSE[@]}" up -d --force-recreate --no-deps --no-build "${SERVICES[@]}"; ready
stray=rootedops_commerce/rootedops_commerce/operator_note.txt
echo "kept by the deployment" | sudo docker exec -i erpnext-backend tee "/home/frappe/frappe-bench/apps/$stray" >/dev/null
step "Public URL: developer mode with internal port 8000 must not leak into it"
public() { python3 -B scripts/erpnext_public_url.py "$@"; }
bench_ set-config -p developer_mode 1
sed 's|^ERPNEXT_PUBLIC_URL=.*|ERPNEXT_PUBLIC_URL=https://erp.acceptance.test|' .env > "$WORK/https.env"
bench_ set-config host_name https://erp.acceptance.test
public check --env-file "$WORK/https.env" 2>"$WORK/url.log" && { echo "The appended port was not detected" >&2; exit 1; }
grep -q 'https://erp.acceptance.test:8000' "$WORK/url.log"
public apply --env-file "$WORK/https.env"
bench_ set-config host_name http://erpnext-frontend:9
sed 's|^ERPNEXT_PUBLIC_URL=.*|ERPNEXT_PUBLIC_URL=http://erpnext-frontend:9|' .env > "$WORK/dead.env"
if public pdf --env-file "$WORK/dead.env"; then echo "A PDF passed without its public asset" >&2; exit 1; fi
bench_ set-config host_name http://erpnext-frontend   # the deployment below must correct this
export ROOTEDOPS_ERPNEXT_STATE="$EVIDENCE/lifecycle"
value() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$@"; }
./erpnext/deploy.sh prepare --site "$SITE" --revision "$HEAD_SHA" --installed "$INSTALLED" --wheel "$FLIT_WHEEL"
if ./erpnext/deploy.sh plan --site "$SITE" --installed "$INSTALLED"; then echo "Drift was not blocking" >&2; exit 1; fi
./erpnext/deploy.sh plan --site "$SITE" --installed "$INSTALLED" --allow-drift | tee "$WORK/plan.json"
plan="$(value "$WORK/plan.json" plan_sha256)"
if ERPNEXT_LIFECYCLE_FAIL_AT=accept ./erpnext/deploy.sh apply --site "$SITE" --confirm-plan-sha256 "$plan"; then
  echo "The injected failure did not stop the deployment" >&2; exit 1
fi
held() { sudo docker exec erpnext-backend grep -c '"maintenance_mode": 1' "/home/frappe/frappe-bench/sites/$SITE/site_config.json"; }
[[ "$(held)" == 1 ]] || { echo "A failed deployment left the site open" >&2; exit 1; }
./erpnext/deploy.sh apply --site "$SITE" --confirm-plan-sha256 "$plan"
if held; then echo "The hold was not released" >&2; exit 1; fi
ready
tar -xOf "$ROOTEDOPS_ERPNEXT_STATE"/*/unexpected-files.tar "$stray" | grep -q "kept by the deployment"
public check
"${COMPOSE[@]}" up -d --force-recreate --no-deps --no-build "${SERVICES[@]}"; ready
public pdf | tee "$EVIDENCE/pdf.txt"
./erpnext/deploy.sh apply --site "$SITE" --confirm-plan-sha256 "$plan" | grep -q '"repeated": true'
./erpnext/deploy.sh plan --site "$SITE" | grep -q '"state": "current"'
./erpnext/deploy.sh rollback --site "$SITE" --confirm-plan-sha256 "$plan"; ready
parity report --image "$TAG" --revision "$INSTALLED" --evidence "$EVIDENCE/lifecycle-rolled-back.json"
surface | tee "$EVIDENCE/surface-lifecycle-rolled-back.txt"
./erpnext/deploy.sh status --site "$SITE" > "$EVIDENCE/lifecycle-status.json"
# Backups hold the synthetic site's configuration; receipts are the evidence.
find "$ROOTEDOPS_ERPNEXT_STATE" -name '*.tar' -delete

{
  echo "source_revision=$HEAD_SHA"
  echo "previous_image_source=$IMAGE_SOURCE previous_image_id=$old_id"
  echo "installed_revision=$INSTALLED rollback_image_id=$rollback_id"
  echo "release_image_id=$APPROVED_CANDIDATE_ID"
  echo "upstream_digests=$upstream"
  echo "base_image=$BASE_IMAGE hrms=$HRMS employee_self_service=$ESS"
} | tee "$EVIDENCE/images.txt"
echo ERPNEXT_PARITY_ACCEPTANCE_OK
