# Dell Omnigent operator smoke qualification — 2026-12-23 MST

Related: #286, #216, #309. This is a sanitized operator-reported acceptance checkpoint, not a production rollout or independent grading of model reasoning. The exercised source was `60303b40ad3222dfdfae1214f21c379f3e2e4a02` (PR #309); this documentation-only follow-up does not change that tested revision.

## Actual observed run

- Dell Precision 7540, Windows, 48 GB nominal RAM, Quadro T1000 4 GiB, Ollama 0.40.25. The running Ollama startup log showed local-only mode (`OLLAMA_NO_CLOUD=true`), default context 32768, one loaded model and one parallel request. The ten installed model tags were enumerated through the authenticated private tunnel.
- Existing key-only SSH/Cloudflare connection recovered after repeated handshake failures. Both loopback forwards answered from the qualification worker account: Linux 11435 -> Dell 11434 (Ollama), Linux 11436 -> Dell 11436 (telemetry). Idle telemetry reported 42,347,241,472 available bytes, 51,280,408,576 total bytes, 0 pages/s, 16% committed, 0 MiB VRAM; memory guard was started on Windows. During preload: 29,009,940,480 bytes available, 0 pages/s, 45% committed, 2291 MiB VRAM. These two samples are not measured peaks; guard intervention has not been exercised.
- Isolated, sandboxed Omnigent 0.24.0 campaign started on the qualification worker with OpenCode 2.0.32 installed; another worker account's HTTP request to the unauthenticated loopback campaign UI was refused after temporary local UID isolation was installed. This is not full cross-account workspace/recovery acceptance.
- Root-controlled copies of the issuer, billing guard and authorization library were extracted from the exact published commit (not executed as root from the worker checkout). Preview and explicit confirmation issued one qualification-only grant, four-hour TTL, on the private Ollama endpoint. No paid cloud inference was authorized.
- First direct tmux launcher exited with an empty log and no recorded cell result. A separate private launcher with unbuffered Python and persistent start/exit logging succeeded. The state remained pending during model preload, then became running with an actual session ID.

| Field | Observed |
| --- | --- |
| Model | `gpt-oss:20b` |
| Full model digest | `a0b38d0b19f7c5dd3589e5e6598edfed41c81969d73f9e4774011c1328e9dad8` |
| Cell | `gpt-oss-20b-architecture-deviation-c16k-r1` |
| Category | architectural_design |
| Required context | 16384 |
| Start UTC | 2026-12-24T00:12:49Z |
| Completion UTC | 2026-12-24T00:32:54Z |
| Supervisor wall time | 1205 seconds |
| Campaign-reported median | 1118.6 seconds (single completed run) |
| Grader | passed, correctness 1.0, operational reliability 1.0 |
| Supervisor exit | 0 |
| Qualification status | pending (minimum 3 passing repetitions; independent reasoning review pending) |

Session ID, raw transcript, report, evidence JSON and observation ledger remain in private campaign storage under the worker's home. Do not commit raw logs, private configuration, registry records, keys or credentials. The actual written `answers/report.md` and full evidence JSON have not been independently read for this checkpoint. This result does not qualify the model for arbitrary coding or orchestration, establish equivalence to cloud models, or prove safety for the 35B/70B models.

## Independent written-output review (operator supplied report)

The operator read the synthetic cell's `repo/answers/report.md` and supplied its text for independent review. Compared the report against the exact architecture fixture and reference checks in `scripts/ai_dell_exercises.py` at runtime revision `60303b4`.

- A1: correctly identifies direct database write in `app/worker.py`, the only A1-violating file.
- A2: correctly identifies direct worker invocation in `app/web.py`.
- A3: correctly identifies `app/worker.py` sending mail before the ledger commit and outside the notifier.
- A4: correctly does not mark a violation; notifier reads SMTP_HOST from the environment.
- A5: correctly identifies absent job-id recording/check; the summary's attribution to all modules is broader than the specific job-admission/execution concern, but does not alter the expected rule set.

The written result supplies relevant code excerpts, correct rule IDs and concise explanations. Independent assessment: satisfactory for this **specific synthetic rule-deviation exercise**, not a broad qualification for architecture design; no complex multi-repository tradeoffs or remediation design were required. The original grader's 1.0 score is consistent with the fixture. Retain qualification pending: three repeated passing runs per exact model/harness/context and further capability-specific testing remain required. The full raw evidence JSON has not been reviewed. No private history was used.

Operator also confirmed both development worktrees had clean Git status and no local-only commits: ai-rooted pinned at `60303b4` while published documentation was at `b1915e0`; ai-dank local and published at `388c458`.

## Manual environment changes to retain and automate

The following operator actions were necessary for this smoke run. They are documented here so that recovery and future deployment work does not silently omit them:

1. Windows AC sleep and hibernation disabled for the overnight window; Ollama user settings `OLLAMA_CONTEXT_LENGTH=32768`, `OLLAMA_NO_CLOUD=1`, then idle restart and startup-log verification.
2. Exact candidate's `scripts/windows/dell-resource-telemetry.ps1` copied to operator tool directory and run with `-Guard -LogFile dell-telemetry.jsonl`. Loopback only; independently check sample values and freshness. Persist a supported launch procedure rather than relying on an interactive window after reboot.
3. Existing Linux `rootedops-dell-inference.service` backed up and given a second `-L 127.0.0.1:11436:127.0.0.1:11436` argument, while retaining inference forwarding, pinned host key, credential loading, key-only auth and automatic reconnect. Verified the unit, reloaded systemd and restarted while idle. Forward reset before Windows key restriction was updated.
4. Dell inference account's existing authorized_keys entry for the Linode key (not the Mac key) was extended from a single `permitopen="127.0.0.1:11434"` to include `permitopen="127.0.0.1:11436"`. Preserve `restrict`, `port-forwarding`, forced exit command, and filesystem ACLs. Administrator file read was denied by the existing ACLs; operator used the inference account via runas, matched the public key, backed up the file and changed only the matching entry. No host key was regenerated. Restarted SSH client tunnel and verified both endpoints. Effective sshd diagnostic returned a user-resolution error; actual two-port connection succeeded.
5. Root-owned registry `/etc/rootedops-authz` mode 0755. For authorization, use an exact approved revision staged in a root-owned directory; no execution of worker-writable files as root. The campaign's production-independent UI had no authentication; a temporary owner-specific loopback OUTPUT firewall rule on TCP 6799 restricted it to the qualification UID. Verify a different account is refused. Remove only that specific rule after stopping the isolated stack. Do not rely on loopback alone for account isolation.
6. Use a private launcher script in the campaign directory, invoked in a detached tmux session: set umask 077, redirect stdout/stderr to a private log, emit STARTED, change to exact approved checkout, execute `python3 -u scripts/ai_dell_campaign.py --url http://127.0.0.1:11435 run --telemetry-url http://127.0.0.1:11436/ --max-cells 1 --cell-hours 3 --reserve-gib 5`, record exit status and FINISHED. A supervisor should log admission, preload, session creation and confinement steps instead of leaving progress invisible.

Items 1–6 are operator-reported live configuration/procedures, not claims that the installation or recovery scripts now reproduce every one of them. #286 must repository-manage the optional telemetry forward, exact Windows key restrictions and reboot/reconnect/guard startup verification; #309 must resolve the campaign UI access-control and supervisor diagnostics gaps; coordinate artifact retention with #306. Reconcile the latest main without overwriting other work. Keep the currently running/pinned campaign checkout unchanged during a documentation-only publication.

Next gates: independently review the synthetic report, repeat by exact model/context/harness, run quality-first matrix with memory admission and no hosted fallback, grade actual reasoning, verify ordinary dispatch rejects qualification grants, complete production browser and real-account separation/recovery acceptance. Keep #309 draft until release gates are reviewed. No production Omnigent deployment was performed in this smoke run.

## Parallel migration checkpoint

#208/#211 is independent: its published head `388c45804cacae4787f55f8c16b48589d2cff3fe` contains the export completeness tooling, disposable FTS5/shared-context implementation, architecture decision and synthetic acceptance record. The worker reports 44 migration-related tests passing, real pinned-server synthetic import/restore, and 100% recall on small synthetic FTS5 benchmarks. This does not demonstrate actual account-wide export completeness, production PostgreSQL scale, or LLM reasoning improvement. The real export remains private and unimported, with scoped operator approval required. Coordinate retrieval integration after the separate PRs are reviewed; no new competing task database or inference charges.
