#!/usr/bin/env bash
# Opt-in OrgWorks and downstream MailFlow development profile for an isolated host.
# Never part of a default or production RootedOps installation.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
state=${ORGWORKS_DEV_STATE:-$HOME/.local/share/orgworks-mailflow-dev}
toolchain="$root/tests/orgworks/toolchain"

mailflow_repo=${ORGWORKS_MAILFLOW_REPOSITORY:-https://github.com/RayzorDuff/mailflow.git}
mailflow_revision=5556e8246899263cec5be0e02c79a97ec7fbe701
node_base=node@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a
frontend_base=caddy@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
baseline_backend=ghcr.io/maathimself/mailflow-backend@sha256:1376df954db75ccd127d6937c24c1bf7f4183fc4e141f75b66e22c9bd2dc1998
baseline_frontend=ghcr.io/maathimself/mailflow-frontend@sha256:bda596d18aabb510a3e88d82871e5b709914666c2ee5347e58e2169f2c9ba1c1

node_version=22.16.0
node_sha256=f4cb75bb036f0d0eddf6b79d9596df1aaab9ddccd6a20bf489be5abe9467e84e
node_dir="$state/node-v$node_version-linux-x64"

# reference-by-digest|local tag (empty when the harness refers to the digest)
images=(
    "postgres@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a|postgres:16"
    "postgres@sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d|postgres:16-alpine"
    "appsmith/appsmith-ce@sha256:ec74dfc5136c72f75581012226d56963dded0e5492e1153b7c35b3441072c49f|appsmith/appsmith-ce:v2.4.2"
    "ghcr.io/goauthentik/server@sha256:1675a017c46ba7f4f15333aeafeeb64538c581673bcbcd36af872cdf7de4e7f7|"
    "n8nio/n8n@sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2|"
)

die() { printf '%s\n' "$*" >&2; exit 1; }
docker_() { sudo -n docker "$@"; }
image_id() { docker_ image inspect --format '{{.Id}}' "$1" 2>/dev/null || true; }

host_checks() {
    [[ $EUID -ne 0 ]] || die 'Run as the deployment user, not root.'
    [[ $(uname -m) == x86_64 ]] || die 'Only linux/amd64 is qualified.'
}

require_sudo() {
    sudo -n true 2>/dev/null || die 'Passwordless sudo is required. Review and run: scripts/orgworks_mailflow_dev.sh sudo-grant'
}

host_deps() {
    sudo apt-get update
    sudo apt-get install -y docker.io docker-buildx python3 python3-venv nginx openssl curl xz-utils git util-linux
    sudo systemctl enable --now docker
    # Evaluation services are systemd --user units and must outlive the SSH session.
    sudo loginctl enable-linger "$(id -un)"
}

sudo_file() { printf '/etc/sudoers.d/90-orgworks-dev-%s' "$(id -un)"; }

sudo_grant() {
    local temporary
    printf 'This grants %s unrestricted passwordless sudo (equivalent to root) until sudo-revoke.\n' "$(id -un)"
    printf 'Use it only on the isolated development host. Type "grant" to continue: '
    read -r answer
    [[ $answer == grant ]] || die 'No change.'
    temporary=$(mktemp)
    printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$(id -un)" >"$temporary"
    sudo visudo -cf "$temporary" >/dev/null
    sudo install -m 440 -o root -g root "$temporary" "$(sudo_file)"
    rm -f "$temporary"
}

sudo_revoke() {
    sudo rm -f "$(sudo_file)"
    sudo -k
}

install_toolchain() {
    umask 077
    mkdir -p "$state"
    python3 -m venv "$state/venv"
    "$state/venv/bin/pip" install --quiet -r "$toolchain/requirements.lock"
    if [[ ! -x "$node_dir/bin/node" ]]; then
        local archive="$state/node-v$node_version-linux-x64.tar.xz"
        curl -fsSL -o "$archive" "https://nodejs.org/dist/v$node_version/node-v$node_version-linux-x64.tar.xz"
        printf '%s  %s\n' "$node_sha256" "$archive" | sha256sum -c -
        tar -xJf "$archive" -C "$state"
        rm -f "$archive"
    fi
    mkdir -p "$state/playwright"
    install -m 600 "$toolchain/package.json" "$toolchain/package-lock.json" "$state/playwright/"
    (cd "$state/playwright" && PATH="$node_dir/bin:$PATH" npm ci --ignore-scripts --no-audit --no-fund)
    PATH="$node_dir/bin:$PATH" "$state/playwright/node_modules/.bin/playwright" install chromium
}

browser_deps() {
    [[ -x "$state/playwright/node_modules/.bin/playwright" ]] || die 'Run toolchain first.'
    sudo "$node_dir/bin/node" "$state/playwright/node_modules/playwright/cli.js" install-deps chromium
}

pull_images() {
    require_sudo
    local entry reference tag id existing
    for entry in "${images[@]}"; do
        reference=${entry%%|*}
        tag=${entry#*|}
        [[ -n $(image_id "$reference") ]] || docker_ pull "$reference"
        [[ -n $tag ]] || continue
        id=$(image_id "$reference")
        existing=$(image_id "$tag")
        if [[ -z $existing ]]; then
            docker_ tag "$reference" "$tag"
        elif [[ $existing != "$id" ]]; then
            die "Local tag $tag already names a different image; not replacing it."
        fi
    done
}

build_mailflow() {
    require_sudo
    local source="$state/mailflow-src" tag=dev-${mailflow_revision:0:12} backend frontend
    umask 077
    mkdir -p "$state"
    [[ -d "$source/.git" ]] || git clone --no-checkout "$mailflow_repo" "$source"
    git -C "$source" cat-file -e "$mailflow_revision^{commit}" 2>/dev/null || git -C "$source" fetch origin
    git -C "$source" checkout --quiet --detach "$mailflow_revision"
    rm -f "$state/mailflow-qualification.json"
    MAILFLOW_REPO="$source" MAILFLOW_DEV_DIR="$state/mailflow-build" MAILFLOW_RELEASE_BUILD=1 \
        MAILFLOW_NODE_BASE="$node_base" MAILFLOW_FRONTEND_BASE="$frontend_base" \
        bash "$root/scripts/mailflow-dev-build.sh" both
    local reference
    for reference in "$baseline_backend" "$baseline_frontend"; do
        [[ -n $(image_id "$reference") ]] || docker_ pull "$reference"
    done
    MAILFLOW_REPO="$source" MAILFLOW_DEV_DIR="$state/mailflow-build" \
        MAILFLOW_BASELINE_BACKEND_IMAGE="$baseline_backend" \
        MAILFLOW_BASELINE_FRONTEND_IMAGE="$baseline_frontend" \
        bash "$root/scripts/mailflow-dev-release-test.sh"
    backend=$(image_id "rootedops/mailflow-backend:$tag")
    frontend=$(image_id "rootedops/mailflow-frontend:$tag")
    python3 "$root/tests/orgworks/mailflow_qualification.py" write "$state/mailflow-qualification.json" \
        "$mailflow_revision" "$backend" "$frontend" "$node_base" "$frontend_base" "$baseline_backend"
    printf 'Qualified MailFlow pair: %s %s\nReceipt: %s\n' "$backend" "$frontend" "$state/mailflow-qualification.json"
}

evaluation() {
    require_sudo
    ORGWORKS_PYTHON="$state/venv/bin/python" ORGWORKS_NODE_BIN="$node_dir/bin/node" \
        ORGWORKS_PLAYWRIGHT="$state/playwright/node_modules/playwright" \
        ORGWORKS_MAILFLOW_INFRA="$root" ORGWORKS_MAILFLOW_RECEIPT="$state/mailflow-qualification.json" \
        exec "$root/tests/orgworks/operator-evaluation.sh" native "$1"
}

regressions() {
    require_sudo
    local python="$state/venv/bin/python" suite
    cd "$root"
    PYTHONPATH="$root/integrations/orgworks/providers:$root/integrations/orgworks/gateway:$root/tests/orgworks" \
        "$python" -m unittest discover -s tests/orgworks -p 'test_*.py'
    # The ledger suite needs PostgreSQL server binaries; use the pinned image
    # without a network instead of adding a host PostgreSQL installation.
    printf '== native-postgres\n'
    docker_ run --rm --pull never --network none --user postgres -v "$root:/src:ro" -w /src \
        -e ORGWORKS_PG_BIN=/usr/lib/postgresql/16/bin postgres:16 sh tests/orgworks/native-postgres.sh
    # native-n8n calls docker directly and is documented to run under sudo.
    printf '== native-n8n\n'
    sudo -n sh "$root/tests/orgworks/native-n8n.sh"
    for suite in native-gateway-worker native-broker; do
        printf '== %s\n' "$suite"
        ORGWORKS_PYTHON="$python" "$root/tests/orgworks/$suite.sh"
    done
}

usage() {
    cat <<'USAGE'
Usage: scripts/orgworks_mailflow_dev.sh COMMAND
  host-deps     install host packages and enable user lingering (sudo)
  sudo-grant    grant passwordless sudo for the isolated evaluation (sudo, prompts)
  sudo-revoke   remove that grant (sudo)
  toolchain     create the pinned Python, Node and Playwright toolchain
  browser-deps  install Chromium system libraries (sudo)
  images        pull the pinned dependency images
  build         build, release-test and qualify the matched MailFlow pair
  regressions   run the OrgWorks unit and isolated native suites
  start|status|access|launcher|stop   control the integrated evaluation
USAGE
}

host_checks
case "${1:-}" in
    host-deps) host_deps ;;
    sudo-grant) sudo_grant ;;
    sudo-revoke) sudo_revoke ;;
    toolchain) install_toolchain ;;
    browser-deps) browser_deps ;;
    images) pull_images ;;
    build) build_mailflow ;;
    regressions) regressions ;;
    start|status|access|launcher|stop) evaluation "$1" ;;
    *) usage; exit 2 ;;
esac
