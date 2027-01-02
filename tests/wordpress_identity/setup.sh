#!/usr/bin/env bash
# Build one disposable WordPress with the real OpenID Connect and Members plugins, this checkout's bridge and
# board library, and an in-process identity provider. Synthetic data only; refuses to run outside CI.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true ]] || { echo 'Disposable CI only' >&2; exit 2; }
repo=$(cd "$(dirname "$0")/../.." && pwd)
work=${1:?work directory}; wp_version=${2:?WordPress version}; wp_sha=${3:?WordPress sha256}
site=$work/site
mkdir -p "$work/state" "$work/board/meetings/2026-11-10" "$work/board/supplements/Governance Documents/Colorado" \
  "$work/board/supplements/Treasury Reports" "$work/board/supplements/Board Resolutions/2026"
fetch() { curl -fsSL --retry 3 -o "$work/$1.zip" "$2"; echo "$3  $work/$1.zip" | sha256sum -c -; }
fetch core "https://downloads.wordpress.org/release/wordpress-$wp_version.zip" "$wp_sha"
fetch oidc https://downloads.wordpress.org/plugin/daggerhart-openid-connect-generic.3.13.0.zip \
  5f13bbf20ea0ef2a982f6cb30cc9efcc07a3d6a7ddb05b2130194f100ad54763
fetch members https://downloads.wordpress.org/plugin/members.3.3.8.zip \
  9bdc15e875d3acc43c19cf8259f421a5e780bc9479c274dded976f84eb5843eb
unzip -q "$work/core.zip" -d "$work" && mv "$work/wordpress" "$site"
unzip -q "$work/oidc.zip" -d "$site/wp-content/plugins"
unzip -q "$work/members.zip" -d "$site/wp-content/plugins"
cp -r "$repo/wordpress/plugins/rootedpsyche-board-library" "$site/wp-content/plugins/"
mkdir -p "$site/wp-content/mu-plugins"
cp "$repo/wordpress/mu-plugins/rootedops-wordpress-authentik.php" "$repo/tests/wordpress_identity/synthetic-idp.php" \
  "$site/wp-content/mu-plugins/"
cp "$repo/tests/wordpress_identity/wp-config.php" "$site/"
cp "$repo/tests/wordpress_identity/router.php" "$work/"
echo SYNTHETIC-MEETING > "$work/board/meetings/2026-11-10/Minutes.pdf"
echo SYNTHETIC-TREASURY > "$work/board/supplements/Treasury Reports/Report.pdf"
echo SYNTHETIC-GOVERNANCE > "$work/board/supplements/Governance Documents/Colorado/Articles.pdf"
echo SYNTHETIC-RESOLUTION > "$work/board/supplements/Board Resolutions/2026/Adopted.pdf"
openssl genrsa -out "$work/state/key.pem" 2048 2>/dev/null
IDENTITY_TEST_DIR=$work php "$repo/tests/wordpress_identity/tool.php" install
