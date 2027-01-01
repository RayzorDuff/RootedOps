#!/usr/bin/env bash
# Install the pinned Dejavu release and the agentworks-memory command on a worker host (#368).
# Root-owned, repeatable. It installs no hooks, edits no agent configuration and starts nothing.
#
#   sudo scripts/install_agentworks_memory.sh [--archive FILE]   install or upgrade
#   sudo scripts/install_agentworks_memory.sh --rollback         restore the previous installation
#   sudo scripts/install_agentworks_memory.sh --uninstall        remove it; indexes and configuration stay
# --root DIR installs below DIR instead of /, for tests.
set -Eeuo pipefail
umask 022

repo="$(cd "$(dirname "$0")/.." && pwd)"
root="" archive="" action=install
while (($#)); do
  case "$1" in
    --root) root="${2:?}"; shift 2 ;;
    --archive) archive="${2:?}"; shift 2 ;;
    --rollback) action=rollback; shift ;;
    --uninstall) action=uninstall; shift ;;
    *) echo "usage: $0 [--archive FILE] [--rollback|--uninstall] [--root DIR]" >&2; exit 2 ;;
  esac
done
[[ -n "$root" || $EUID == 0 ]] || { echo "Run as root." >&2; exit 2; }
target="$root/usr/local/libexec/agentworks-memory"
command="$root/usr/local/bin/agentworks-memory"

if [[ $action == uninstall ]]; then
  rm -rf -- "$target" "$target.previous"
  rm -f -- "$command"
  echo "Removed. Per-account configuration and indexes are kept."
  exit 0
fi
if [[ $action == rollback ]]; then
  [[ -d "$target.previous" ]] || { echo "No previous installation to restore." >&2; exit 2; }
  rm -rf -- "$target"
  mv -- "$target.previous" "$target"
  echo "Restored the previous installation."
  exit 0
fi

pin() { python3 -I -c 'import json,sys; v=json.load(open(sys.argv[1]))
for k in sys.argv[2:]: v=v[k]
print(v)' "$repo/config/agentworks/dejavu.json" "$@"; }
case "$(uname -m)" in
  x86_64) arch=linux_amd64 ;;
  aarch64) arch=linux_arm64 ;;
  *) echo "Unsupported architecture: $(uname -m)" >&2; exit 2 ;;
esac
version="$(pin version)"
digest="$(pin sha256 "$arch")"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
if [[ -z "$archive" ]]; then
  archive="$work/deja.tar.gz"
  curl -fsSL --proto '=https' --tlsv1.2 -o "$archive" \
    "https://github.com/vshulcz/deja-vu/releases/download/v$version/deja-vu_${version}_${arch}.tar.gz"
fi
echo "$digest  $archive" | sha256sum -c --quiet - || { echo "Archive digest does not match the pin." >&2; exit 2; }
tar -xzf "$archive" -C "$work" --no-same-owner deja LICENSE

new="$work/new"
install -d -m 755 "$new"
install -m 755 "$work/deja" "$new/deja"
install -m 644 "$work/LICENSE" "$new/LICENSE.deja"
install -m 644 "$repo/scripts/agentworks_memory.py" "$repo/scripts/agentworks_omnigent.py" "$new/"
printf '{"deja": "%s", "sha256": "%s"}\n' "$version" "$digest" > "$new/installed.json"

install -d -m 755 "$(dirname "$target")" "$(dirname "$command")"
if [[ -d "$target" ]]; then
  if diff -qr "$new" "$target" >/dev/null 2>&1; then
    changed=no
  else
    rm -rf -- "$target.previous"
    mv -- "$target" "$target.previous"
    changed=yes
  fi
else
  changed=yes
fi
[[ $changed == no ]] || cp -r --preserve=mode -- "$new" "$target"
printf '#!/bin/sh\nexec /usr/bin/python3 -I %s/agentworks_memory.py "$@"\n' "${target#"$root"}" > "$work/command"
install -m 755 "$work/command" "$command"
command -v sqlite3 >/dev/null || echo "Install the sqlite3 package if OpenCode history should be indexed." >&2
echo "agentworks-memory with Dejavu $version: changed=$changed"
