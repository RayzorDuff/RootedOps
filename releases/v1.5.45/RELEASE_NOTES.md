# RootedOps 1.5.45 — maintained optional native operator tools

Development phase for draft PR174. Node 24.23.0 (supported through April 2028)
and npm 11.21.3 replace the EOL Ubuntu Node18 path. Retain the native-tested Codex
0.172.0 pin; npm lockfile integrity covers its platform packages. Official Node
archive hashes are reviewed in tools/native-codex/runtime.json.

Root installs only host prerequisites/tmux with bounded package-lock handling.
Node/npm/Codex are installed and verified as the non-root operator, with a
versioned private prefix, persistent Bash PATH, safe repeat installation and
failure diagnostics. Authentication and sandbox/approval configuration are not
changed. Fresh-user Linux CI tests actual artifacts without login.

No full bootstrap or native installation ran on production/Test3. Keep the draft
pending operator fresh-session login/approval acceptance. See
doc/native-codex-operator-acceptance.md. No tag or production activation.
