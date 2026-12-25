# Dell inference qualification

Part of [AgentWorks](../engineering/specifications/agentworks.md), the RootedOps AI worker subsystem.

This guide measures and qualifies the shared Dell Ollama inference resource before any worker routes work to it. Three properties are checked separately, and none of them implies another:

| Property | Question | Tool |
| --- | --- | --- |
| Availability | Is the server reachable and is the model installed? | `scripts/ai_dell_availability_probe.py` |
| Performance | How fast are model loading, prompt processing and output, and does the context hold? | `scripts/ai_dell_inference_benchmark.py` |
| Coding qualification | Can a harness and model complete real repository work? | `scripts/ai_dell_coding_qualification.py` |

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

The benchmark checks for activity before each run. A model that stays resident after its `expires_at` time has a request in flight, so the benchmark stops with `resource_busy`. It also refuses to load a model that would evict a different resident model (`other_model_loaded`) unless you pass `--allow-evict`. A host-local lock stops two benchmarks on the same host. Cross-account exclusion depends on the reservation.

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
