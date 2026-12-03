#!/bin/sh
# Operator supplies files captured after isolating and draining OrgWorks writers.
set -eu
umask 077
if [ "$#" -ne 3 ]; then
    echo 'Usage: seal.sh PRIVATE_CAPTURE_DIRECTORY AGE_RECIPIENT NEW_OUTPUT' >&2
    exit 2
fi
capture=$1
recipient=$2
output=$3
for file in ledger.dump n8n-state.tgz protected-runtime.env; do
    test -s "$capture/$file" && test ! -L "$capture/$file" || exit 1
done
test ! -e "$output" && test ! -L "$output"
stage=$(mktemp -d)
trap 'rm -r -- "$stage"' EXIT
trap 'exit 1' HUP INT TERM
cp "$capture/ledger.dump" "$capture/n8n-state.tgz" "$capture/protected-runtime.env" "$stage/"
root=$(cd "$(dirname "$0")/../../.." && pwd)
cp "$root"/integrations/orgworks/appsmith/OrgWorks.json "$stage/"
cp "$root"/n8n/orgworks-*.json "$stage/"
printf '%s\n' 'execution_authority=disabled' >"$stage/RESTORE_POLICY"
tar -czf "$stage/package.tar.gz" -C "$stage" ledger.dump n8n-state.tgz protected-runtime.env \
    RESTORE_POLICY OrgWorks.json orgworks-ledger-synthetic-mailbox.json orgworks-ledger-synthetic-worker.json \
    orgworks-synthetic-mailbox.json orgworks-synthetic-provisioning.json
age -r "$recipient" -o "$stage/package.age" "$stage/package.tar.gz"
(set -C; cat "$stage/package.age" >"$output")
