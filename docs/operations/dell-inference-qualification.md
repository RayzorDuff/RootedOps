# Dell inference qualification

Part of [AgentWorks](../engineering/specifications/agentworks.md), the RootedOps AI worker subsystem.

This guide measures and qualifies the shared Dell Ollama inference resource before any worker routes work to it. Three properties are checked separately, and none of them implies another:

| Property | Question | Tool |
| --- | --- | --- |
| Availability | Is the server reachable and is the model installed? | `scripts/ai_dell_availability_probe.py` |
| Performance | How fast are model loading, prompt processing and output, and does the context hold? | `scripts/ai_dell_inference_benchmark.py` |
| Coding qualification | Can a harness and model complete real repository work? | `scripts/ai_dell_coding_qualification.py` |

To qualify installed models unattended through real Omnigent sessions, use [the overnight campaign](#overnight-qualification-through-omnigent). The numbered sections after "Before you start" measure one model by hand.

A successful chat or arithmetic answer establishes availability only. The routing policy keeps every Dell coding capability `failed` or `pending` until an operator reviews passing qualification evidence and edits `shared_resources[].qualifications` deliberately. The tools never change the policy.

The contracts, grading rules and current findings are in the [engineering specification](../engineering/specifications/dell-inference-qualification.md).

## Before you start

- Run one heavy test at a time. Hold the orchestration reservation for `shared:dell-ollama` (see [Omnigent](omnigent.md#shared-dell-resource)) and confirm that no task or person is using the Dell.
- Do not install, pull or remove models. Do not restart Ollama, change Windows services, alter the tunnel or change credentials. The tools need none of these actions.
- Export the private endpoint once. The tools accept only loopback or private addresses:

```bash
export ROOTEDOPS_DELL_OLLAMA_URL=http://127.0.0.1:11435
python3 scripts/ai_dell_availability_probe.py
```

The benchmark checks for activity before each run. A model that stays resident after its `expires_at` time has a request in flight, so the benchmark stops with `resource_busy`. It also refuses to load a model that would evict a different resident model (`other_model_loaded`) unless you pass `--allow-evict`. One host-wide lock (`/var/tmp/rootedops-dell-ollama.lock`) stops two benchmarks or campaigns on the same host, whichever Linux account runs them. It cannot see people or tasks that reach the Dell another way; hold the reservation for those.

The benchmark does not load a model the Dell cannot hold: without memory telemetry it loads only weights up to 20 GiB, and with telemetry it keeps a physical-memory reserve. Skipped cells are recorded as `telemetry_required` or `insufficient_memory`.

## 1. Collect Windows hardware and offload diagnostics

On the Dell, in an ordinary (non-administrator) PowerShell window, run the read-only script from a copy of this repository:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\dell-inference-diagnostics.ps1 -OutFile dell-diag.json
```

It reports the CPU, RAM, GPU and dedicated GPU memory, current GPU memory use, resident models with their GPU and CPU split, `OLLAMA_*` settings and the offload lines from the Ollama server log. It changes nothing and redacts the Windows user name. Keep the JSON with the benchmark evidence. A `gpu_fraction` well below 1 means most of the model runs on the CPU, which limits prompt processing speed most.

## 2. Benchmark performance

Review the run matrix first. `plan` contacts nothing:

```bash
python3 scripts/ai_dell_inference_benchmark.py plan --tool-probe --overflow
```

The default matrix runs `gpt-oss-mac-ai:32k` at 8K, 16K and 32K context through the native Ollama API and the OpenAI-compatible API. It uses synthetic prompts of about 512, 4,096 and 12,288 tokens, two repetitions each. The first run after a model load is cold, and later runs are warm. Each prompt begins with a unique code, so later runs cannot reuse a cached prompt, and the model is asked to repeat that code at the end. `--overflow` adds one prompt larger than the context to show whether the server silently truncates it. `--tool-probe` checks the structured tool-call encoding on both APIs.

Run it when the Dell is idle:

```bash
python3 scripts/ai_dell_inference_benchmark.py run --tool-probe --overflow --pause 5 \
  --output "dell-benchmark-$(date -u +%Y%m%dT%H%M%SZ).json"
```

Choose other cells with repeated `--target MODEL@NUM_CTX`, `--prompt-tokens` and `--paths native,openai`. `--think low|medium|high|none` sets the GPT-OSS reasoning level. The OpenAI-compatible API cannot change `num_ctx` per request, so it runs only at the model's configured context. The `gpt-oss-mac-ai:16k` and `:32k` variants exist for this reason. Other OpenAI-compatible cells are recorded as skipped.

To time a harness on the same prompt, give a command template. `{prompt_file}`, `{prompt}` and `{model}` are substituted, and the model must be the exact `provider/model` pin so that the harness cannot fall back to another model:

```bash
python3 scripts/ai_dell_inference_benchmark.py run --paths native --target gpt-oss-mac-ai:32k \
  --prompt-tokens 512 --repeat 1 \
  --harness 'opencode=opencode run --model {model} {prompt}' \
  --harness-model dell-ollama/gpt-oss-mac-ai:32k --output dell-harness-benchmark.json
```

Omnigent sessions have no equivalent command. Use the qualification suite's operator-driven mode (below), and record the elapsed time for each stage.

Read the `summary` section of the evidence. For each API, model and context it gives cold load and time to first token, warm prompt and output speed, total duration, the needle recovery rate, truncation, reasoning-length stops and template leaks. It also gives a `suitability` class projected for one agent turn: `interactive`, `supervised_batch`, `overnight_low_priority` or `unsuitable`. Suitability describes performance only. It never qualifies a model for coding.

## 3. Run the coding qualification suite

Prepare a new synthetic workspace. It holds a small Git repository, a private bare `origin`, one prompt per stage and the grader's state. Nothing touches a real repository or network remote:

```bash
WS="$HOME/dell-qualification/run-$(date -u +%Y%m%dT%H%M%SZ)"
python3 scripts/ai_dell_coding_qualification.py prepare --workspace "$WS"
python3 scripts/ai_dell_coding_qualification.py prepare --workspace "$WS.selftest"
python3 scripts/ai_dell_coding_qualification.py self-test --workspace "$WS.selftest"
```

The self-test uses its own workspace. It applies the reference solution and should pass, which confirms the graders on this host. Self-test evidence never counts toward qualification.

Drive a harness through the five stages (task comprehension, file reading, a focused source edit, test execution and a pushed synthetic checkpoint). Each stage is graded from the resulting files and Git state as soon as it finishes:

```bash
python3 scripts/ai_dell_coding_qualification.py run --workspace "$WS" --harness opencode \
  --model dell-ollama/gpt-oss-mac-ai:32k \
  --harness-command 'opencode run --model {model} {prompt}' \
  --stage-timeout 3600 --output "$WS.json"
```

For an Omnigent session, open a session on the intended worker with the pinned model and the repository at `$WS/repo`. Paste each file in `$WS/prompts` in order, then grade the workspace and record the elapsed seconds you observed:

```bash
python3 scripts/ai_dell_coding_qualification.py verify --workspace "$WS" --harness omnigent-opencode \
  --model dell-ollama/gpt-oss-mac-ai:32k \
  --elapsed '{"task_comprehension": 300, "file_reading": 120}' --output "$WS.json"
```

Repeat the run in new workspaces. Then combine the evidence:

```bash
python3 scripts/ai_dell_coding_qualification.py summarize "$HOME"/dell-qualification/run-*.json
```

A capability is proposed `passed` only when at least three distinct runs with the same harness and model all pass the stages it needs. Any failure proposes `failed`. Mixed harnesses or models stay `pending`. The summary sets `applies_automatically: false`: review it, the benchmark and the diagnostics together before you edit the routing policy in a reviewed change.

## 4. Decide how the Dell is used

- Keep the Dell out of coding work until the suite passes for the exact harness and model pin.
- Assign low-priority or overnight work only where the benchmark's suitability class allows it, and only for capabilities that passed.
- Set the harness's advertised context limit to the server's effective context (the model variant's `num_ctx`). If the harness believes the window is larger, it will not compact before the server discards the start of the prompt.

## Overnight qualification through Omnigent

`scripts/ai_dell_campaign.py` runs qualification cells one at a time, each as a real Omnigent session in its own synthetic Git workspace, and grades the result from files. The Omnigent stack it uses is separate from production: its own database, loopback port and enforcement, with the host daemon, OpenCode and every command the model runs inside a sandbox. The sandbox has no network except this stack's server, an egress proxy that refuses everything and the Dell's inference and listing requests; user directories, login tokens and other services are not visible. No hosted model or paid route is reachable, so a failing local model cannot fall back to a cloud one.

### One-time preparation

1. **Dell (Windows).** Keep the machine awake and plugged in for the whole window (`powercfg /change standby-timeout-ac 0` and `powercfg /change hibernate-timeout-ac 0`). Keep `OLLAMA_NO_CLOUD=1`.
2. **Context length.** Agent sessions use Ollama's OpenAI-compatible API, which ignores a per-request `num_ctx`; the context is the server's default, observed as 16384. For 32K cells set the user environment variable `OLLAMA_CONTEXT_LENGTH=32768` and restart Ollama. Cells whose required context is not available stay pending with `context_insufficient`.
3. **Memory telemetry** (required for weights over 20 GiB, which includes `qwen4:35b-a3b` and `deepseek-r1:70b`). On the Dell:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\dell-resource-telemetry.ps1 -Guard -LogFile dell-telemetry.jsonl
   ```

   Add a forward for it to the existing tunnel service (root, on the Linux host): `-L 127.0.0.1:11436:127.0.0.1:11436`. Then check `curl http://127.0.0.1:11436/`. The script has not yet been run on the Dell; check its first samples against Task Manager.
4. **Linux account.** Omnigent 0.24.0 under `~/.local/opt/omnigent-v0.24.0`, OpenCode 2.x (2.0.18 or later) under `~/.local/opt/opencode-2.0.32`, `bwrap` and `tmux`.
5. **Authorization registry** (root, once): `sudo install -d -m 0755 /etc/rootedops-authz`.

### Start a night's run

Run as the worker account from a checkout of the approved revision:

```bash
export ROOTEDOPS_DELL_OLLAMA_URL=http://127.0.0.1:11435
export ROOTEDOPS_DELL_TELEMETRY_URL=http://127.0.0.1:11436/   # omit if telemetry is not set up
python3 scripts/ai_dell_campaign.py up
python3 scripts/ai_dell_campaign.py prepare --limit 30
python3 scripts/ai_dell_campaign.py status
```

`up` prints the host id and daemon process id. A person then authorizes exactly the prepared cells. The first command changes nothing and prints what would be issued with a confirmation token; repeat it with `--confirm`:

```bash
sudo python3 scripts/ai_session_authorize.py issue-campaign \
  --campaign "$HOME/dell-qualification/campaign/campaign.json" \
  --account "$USER" --host-id HOST_ID --host-name dell-qualification \
  --daemon-pid DAEMON_PID --attested-by YOUR_NAME --ttl-hours 16
```

Use `$HOME` and `$USER` of the worker account. Each record allows one model, at one digest, in one directory, until it expires; it never permits ordinary dispatch. Start the supervisor where it survives your logout:

```bash
tmux new-session -d -s dell-campaign \
  "cd $PWD && python3 scripts/ai_dell_campaign.py run --hours 12 \
     2>>$HOME/dell-qualification/campaign/run.log"
```

The session inherits the two exported variables only when tmux starts its server from the same shell; otherwise pass `--telemetry-url` and the global `--url` on the command.

To watch: `python3 scripts/ai_dell_campaign.py status`, `tail -f ~/dell-qualification/campaign/run.log`, or open the stack's web UI at `http://127.0.0.1:6799` on the host (forward the port over SSH to view it elsewhere). The sessions are not in the production Omnigent. The stack's server has no login: while it is up, any local account on the host can reach it, so run it only on a host whose accounts you trust and `down` it afterwards.

### Order, resumption and failures

Models run in the operator's priority order (`qwen4:35b-a3b`, `qwen3.8:27b`, `deepseek-r1:32b`, `gemma4:31b`, `qwen3-coder:30b`, `gemma4:26b`, `gpt-oss:20b`, `deepseek-r1:70b`, then smaller models). By default (`--order task-first`), each first-pass task (`architecture-deviation`, `coding-suite`, `orchestration-assignment`) is interleaved across every candidate model so a single slow model cannot prevent evaluation of other candidates; pass `--order model-first` to group one model's first-pass tasks together. Weights of 30 GiB or more wait until at least one smaller cell has finished under supervision. `plan` prints the order without contacting anything; `--model`, `--task`, `--rounds`, `--order` and `--context` narrow it.

Run `run` again after any interruption: finished cells are not repeated and their workspaces are not rebuilt. After a reboot, run `up` again and reissue authorizations, because the host daemon is new. A cell left `running` by a supervisor that died is stopped and recorded as `error: interrupted`, with its workspace kept under `cells/CELL`. `retry CELL` keeps the earlier attempt as `cells/CELL.attempt-N`.

If a known failed, unhealthy or interrupted cell of the current run leaves its own inference request unwinding in flight, the supervisor performs a bounded wait-and-recheck (`--cleanup-wait-seconds`, default 300 s, bounded by `--hours`) before abandoning remaining cells. It never admits concurrent inference, never terminates another user's workload, and stops immediately if an unrelated model is loaded or the Dell is already busy before the campaign's own failed session. Progress is logged before, during and after model preload. The run output explicitly distinguishes `campaign_status`: `completed`, `stopped_with_pending` (with `stop_reason`), and `operational_failure`.

| Result | Meaning | Next step |
| --- | --- | --- |
| `passed`, `failed` | Graded. A failed answer or failed session is a result, not an error. | Read `cells/CELL/evidence.json` and `answers/report.md`. |
| `unhealthy` | Stopped by the watchdog (memory floor, sustained paging even with progress, no progress for 120 minutes, or 8 hours). Its model is unloaded. | Check telemetry, then `retry CELL` if the cause is fixed. |
| `pending` with `last_skip` | Not started: `telemetry_required`, `insufficient_memory`, `context_insufficient`, or no current authorization. | Fix the prerequisite and run again. |
| `error`, `contaminated` | The stack or workspace failed; no judgement about the model. | `retry CELL` rebuilds it; authorize again. |

The supervisor stops if the Dell is in use by someone else or stops answering. It never approves a tool request: any approval prompt is declined.

### After the run

```bash
python3 scripts/ai_dell_campaign.py report > dell-report.json
python3 scripts/ai_dell_campaign.py down
```

The report separates completed-session answer correctness (`correctness`), partial machine-readable answer correctness across failed sessions (`partial_answer_correctness`), successful session execution reliability (`session_execution_reliability` / `operational_reliability`), written report counts (`reports_written`), and watchdog aborts (`unhealthy_runs`). A failed session is never counted as operationally reliable. A capability is proposed `passed` only after three passing runs (`--rounds 3`, the default, spread over several nights) with no failure. Reasoning quality is always `pending_independent_review`: a person or a different, qualified worker reads each `answers/report.md`. The exercises are small and synthetic; passing them shows reliability on that kind of task, not on the real repositories. Nothing edits the routing policy.

Observations are kept in `campaign/observations` with model, digest, quantization, context, category, score, duration and memory peaks. Cells stopped by the watchdog are recorded as `abandoned`, not as failures of the model.
