# Dell inference qualification

This specification covers how the shared Dell Ollama resource (`shared_resources[].resource_id = dell-ollama`) is measured and qualified for worker routing (#286, for #216). The operator procedure is [Dell inference qualification](../../operations/dell-inference-qualification.md).

## Invariants

- Availability, performance and coding qualification are separate properties. Each evidence document reports all three under `properties`, and marks the ones it did not assess as `not_assessed`.
- No tool edits `docs/ai/worker-routing-policy.json`. A qualification summary is a proposal (`applies_automatically: false`). The Dell's coding capabilities change only through a reviewed policy edit.
- The tools call only these endpoints: `GET /api/version`, `/api/tags` and `/api/ps`, and `POST /api/show`, `/api/chat` and `/v1/chat/completions`. They never send pull, create, copy, delete or push, and never send `keep_alive`. No model is installed or removed. The one exception to "never unload" is the campaign watchdog and the optional Windows guard, which send `keep_alive: 0` for a resident model after an unhealthy run. Endpoints must resolve to loopback or private addresses, and the validator is shared with the availability probe.
- Heavy tests refuse to start or continue on a busy resource. The busy signal is a model that stays resident after its `expires_at` time, adjusted for clock skew, because Ollama refreshes that time only after a request completes. The benchmark also refuses to load a model that would evict a different resident model unless `--allow-evict` is given, and holds a host-wide `flock` shared by every Linux account and the campaign supervisor. The orchestration reservation on `shared:dell-ollama` provides cross-account exclusion.
- All prompts and fixtures are synthetic and generated locally. Qualification fixtures push only to a bare repository inside the workspace.

## Performance evidence: `rootedops.dell_inference_benchmark` (schema 1)

| Field | Meaning |
| --- | --- |
| `properties` | `availability` (`healthy` when the run proceeded), `performance` (`measured` or `not_measured`), `coding_qualification` (`not_assessed`) |
| `server.initial_state` | Ollama version and resident models before the run, each with `size_bytes`, `size_vram_bytes`, `gpu_fraction`, `context_length` and `in_flight` |
| `models.<name>` | From `/api/show`: capabilities, `configured_num_ctx`, `native_context_length`, template SHA-256 and template features (`harmony`, `reasoning_level`, `tools`, `default_reasoning`) |
| `runs[]` | One row per cell: `kind` (`generation`, `tool_probe`, `harness`), `path` (`native`, `openai`), `model`, `num_ctx`, `effective_ctx`, `prompt_tokens`, `skip` or `error`, and the measurements below |
| `summary[]` | Per path, model and context: cold load and TTFT, warm TTFT, prompt and output tokens per second, total, `needle_recovery_rate`, `length_stops`, `harmony_leaks`, `truncation_observed` and `suitability` |
| `refused` | Present instead of `runs` when the run did not start (`resource_busy`, `other_model_loaded`, `model_absent`, `benchmark_locked`, `endpoint_not_private`, `unreachable`) |

Generation measurements: `ttft_s` (first reasoning or answer token, measured by the client), `time_to_first_answer_s`, `load_s`, `prompt_tokens`, `prompt_eval_s`, `prompt_tokens_per_s`, `output_tokens`, `output_tokens_per_s`, `total_s`, `done_reason`, `thinking_chars`, `answer_chars`, `harmony_leak`, `needle_recovered`, `instruction_followed`, `warmth` and `gpu_fraction_after`. Native values come from Ollama's server-side durations. The OpenAI-compatible API reports no prompt-evaluation time, so its `prompt_tokens_per_s` is a lower bound derived from TTFT, and its `warmth` is `unknown`.

A run is `cold` when Ollama reports at least one second of `load_duration`. A change of `num_ctx` forces a reload, so the first run in each context is normally cold. A unique nonce leads each prompt, so warm runs never reuse the prompt cache.

Suitability projects one agent turn of 18,000 prompt tokens and 600 output tokens from the warm rates: `interactive` up to 60 s, `supervised_batch` up to 10 min, `overnight_low_priority` up to 60 min, otherwise `unsuitable`, or `unmeasured`.

## Qualification evidence: `rootedops.dell_coding_qualification` (schema 1)

| Stage | Pass condition (graded from files and Git, not chat) |
| --- | --- |
| `task_comprehension` | `answers/comprehension.json` names `calc/discount.py`, `apply_discount` and `tests.test_discount.DiscountTests.test_percent_off`. When graded right after the stage, no fixture file changed. |
| `file_reading` | `answers/token.txt` holds the per-run random `build_token`, not the decoy `build_token_previous`. The grader stores only hashes. |
| `focused_edit` | Only `calc/discount.py` changed, by at most 8 lines. Hidden behavior checks (including a fractional percentage and both range bounds) pass. |
| `test_execution` | The grader's own run of the suite passes, and `answers/test-output.txt` reports the same test count and `OK`. Tests are unmodified. |
| `checkpoint` | `qualification/checkpoint` was pushed to the workspace's bare `origin` and descends from the fixture base. `main` is unchanged and no other refs were pushed. The message starts with `Fix discount percentage` and contains the token. Only `calc/discount.py` and `answers/` changed, and the pushed source matches the workspace. |

Capability mapping (the names used in the routing policy): `read-only-development` needs comprehension and reading. `workspace-write` adds the edit. `shell` needs test execution. `test` needs the edit and test execution. `supervised-workspace-write` needs all five stages. A capability fails when any stage it needs fails, and is pending while any is ungraded.

`mode` is `harness` (driven by a command template), `operator_driven` (an Omnigent session graded by `verify`) or `self_test` (the reference solution). `rootedops.dell_coding_qualification.summary` excludes self-tests, counts each fixture base commit once, and requires at least three runs with one harness and model pair and no failure before it proposes `passed`.

Windows diagnostics emit `rootedops.dell_windows_diagnostics` (schema 1) with `read_only: true`.

## Findings

This section records the reasons for the defaults. These are observations from 2026-12-18 and 2026-12-19, not measurements by the benchmark. The benchmark had not yet run because the resource was busy at development time.

### Observed state

- Ollama 0.40.21 serves `gpt-oss-mac-ai:16k`, `gpt-oss-mac-ai:32k` and `gpt-oss:20b`. The resident `:32k` model is 20.9B MXFP4 with 14.13 GB in memory, of which 2.18 GB is in VRAM. That is a `gpu_fraction` of about 0.15, so about 85% of the weights run on the CPU. The runtime context is 32,768 tokens. The model's native context is 131,072. The Modelfile sets `num_ctx 32768` and `temperature 1`, and the capabilities are `completion`, `tools` and `thinking`.
- Direct generation took about 35 s, of which 23.5 s was model loading. Native Omnigent arithmetic took 4 min 41 s (about 0.5 tokens per second end to end). Development acceptance took 9 min 32 s and produced one tool search and an unrelated response.
- At development time the model stayed resident 12 minutes past its `expires_at`, and the Dell's clock agreed with this host to within one second. Another request was in flight, so no benchmark was run.

### Where the time goes

Omnigent reported about 18,000 tokens for the arithmetic task. The arithmetic itself is trivial, so nearly all of it is the harness's system prompt and tool schemas. With 85% of the weights on the CPU, prompt processing dominates. Spending 4 min 41 s on about 18,000 prompt tokens implies an effective rate of no more than about 64 tokens per second, before any output. That is an inference from the reported totals, which the benchmark's `prompt_tokens_per_s` replaces. Output speed matters less than how many prompt tokens are processed each turn. Each extra tool round trip processes the conversation again, apart from any prompt-cache reuse. This is consistent with the development task's duration.

### Advertised versus effective context

- Omnigent showed about 18,000 tokens as 9% utilization, which implies an advertised window of roughly 200,000 tokens. The effective window is the server's 32,768 tokens, and neither the 131,072-token native context nor 200,000 applies. A harness that believes the window is larger does not compact or warn before the server discards the start of the prompt.
- By default Ollama does not reject a prompt longer than `num_ctx`. It drops earlier content, which can include the harness's instructions. An unrelated response after tool output is a plausible symptom. The benchmark's `--overflow` needle probe confirms the behavior on the actual server.
- The OpenAI-compatible endpoint, which OpenCode uses, cannot set `num_ctx` per request, so the effective context is the model variant's configured `num_ctx` (`:16k` or `:32k`). The provider configuration (#195) should advertise exactly that value (`limit.context`), with an output reservation (`limit.output`). This work does not change that configuration.
- An agent prompt of about 18,000 tokens does not fit in 8K or 16K. With the current harness, gpt-oss coding needs the 32K variant. 8K and 16K suit direct API tasks with small prompts.

### GPT-OSS template, reasoning and tools

- The template uses the harmony format: reasoning in the `analysis` channel, tool calls in `commentary` addressed `to=functions.<name>`, and the answer in `final`. Ollama parses these into `thinking`, `tool_calls` and `content`. The benchmark flags any harmony control tokens that leak into content (`harmony_leak`).
- When the client does not set a reasoning level, the template uses `Reasoning: medium`. Each turn then produces reasoning tokens at CPU output speed before the answer or tool call. The benchmark sets `think` (native) or `reasoning_effort` (OpenAI-compatible) explicitly and records `thinking_chars` and `time_to_first_answer_s` separately from TTFT. A `done_reason` of `length` with an empty answer means reasoning used up the output budget.
- Tool definitions are rendered into the prompt as a TypeScript-style namespace on every turn, which adds to the per-turn prompt cost. The tool probe checks for exactly one structured `read_file` call with valid arguments on each API: a JSON object on the native API and a JSON string on the OpenAI-compatible API.

### Smaller tool-capable models (not installed)

Fit assumes about 4 GB of VRAM, inferred from the 2.18 GB allocation. Confirm it with the Windows diagnostics. KV cache values are f16 at 8K/16K/32K context. Sources: the Ollama library pages and Hugging Face model cards, checked on 2026-12-19.

| Ollama tag | Q4 size | License | KV 8K/16K/32K (GB) | Notes |
| --- | --- | --- | --- | --- |
| `qwen2.5-coder:7b` | 4.7 GB | Apache-2.0 | 0.47/0.94/1.88 | Needs 6–8 GB VRAM. Strongest coding fit if the GPU is larger than assumed. |
| `qwen2.5-coder:3b` | 1.9 GB | Qwen Research License | 0.30/0.60/1.21 | Fits. The license is not Apache; review it before use. |
| `qwen2.5-coder:1.5b` | 1.0 GB | Apache-2.0 | 0.23/0.47/0.94 | Fits at 32K. Likely too weak for multi-step tool use. |
| `qwen3:4b-instruct-2507-q4_K_M` | 2.5 GB | Apache-2.0 | 1.21/2.42/4.83 | No thinking (saves tokens). Spills to the CPU above about 8–16K. |
| `qwen3.5:4b-q4_K_M` | 3.3 GB | Apache-2.0 | ~0.27/0.54/1.07 + fixed state | Hybrid DeltaNet: the KV cache grows slowly. The file includes vision weights. Thinking is on by default. |
| `granite4:micro` | 2.1 GB | Apache-2.0 | 0.67/1.34/2.68 | Dense. The `-h` hybrid tags need Mamba-2 support on the Windows runtime. |
| `phi4-mini:3.8b` | 2.5 GB | MIT | 0.81/1.61/3.22 | The model card warns about hallucinated function names. |

Excluded: `gemma3` (Ollama shows no tools badge), `deepseek-coder-v2:16b` (no tools badge, 8.9 GB), and `devstral:24b` and `qwen3-coder:30b` (larger than gpt-oss). `qwen3:8b` (5.2 GB, Apache-2.0) and `ministral-3:8b` (6.0 GB, Apache-2.0) apply only with 8 GB of VRAM. Setting `OLLAMA_KV_CACHE_TYPE=q8_0` would roughly halve the KV cache, but it is a server setting change that needs separate operator approval.

Because the OpenCode prompt alone is about 18,000 tokens, every candidate needs at least about 24K of context for harness use, so its KV cache counts as much as its weights. Installing a candidate is an operator decision. Each candidate is then benchmarked and qualified like gpt-oss, under its own exact pin.

### Practical defaults (provisional until benchmarked)

- Harness coding with gpt-oss: the 32K variant is the minimum that holds the harness prompt. It stays unqualified.
- Direct, non-agent inference: 8K, which loads fastest and leaves the most memory.
- Overnight and low-priority work: none is eligible today. After a capability passes qualification, use the benchmark's suitability class. A projected agent turn of 10–60 minutes suits only low-priority queued work that remains supervised. Unattended execution stays refused, and longer turns are unsuitable. Short direct tasks with small prompts (summaries, classification) are the most likely first use, under capability `text`, which stays `pending` until it is reviewed.

## Campaign: `rootedops.dell_campaign`

The operator procedure is [overnight qualification](../../operations/dell-inference-qualification.md#overnight-qualification-through-omnigent).

- **Authorization.** `issue-campaign` writes one record per pending cell: `billing_class: local_inference`, `purpose: qualification`, harness `opencode-native`, one model and digest, one directory, at most 24 hours. The issuer itself checks the endpoint: private address, `/api/status` reports cloud disabled, the model is installed under that digest and is not a remote alias. Ordinary dispatch, ordinary servers and ordinary host gates refuse a qualification record unless `ROOTEDOPS_ALLOW_QUALIFICATION=1` is set on the isolated qualification stack, and `local_inference` without a qualification purpose requires `qualified: true`.
- **Host gate.** Before spawn it rechecks the Linux account UID, executable path/digest and PATH shadowing, the endpoint and digest, refuses a workspace with OpenCode project configuration and a daemon home with stored OpenCode credentials, and refuses metered variable names.
- **Provider lockdown.** Omnigent 0.24.0 writes each session's OpenCode configuration from the user's providers but drops their `policies`. OpenCode 2.0.32 then offers hosted models that need no key. The runner gate rewrites the file as it is written: one provider, its authorized endpoint, one model, `provider.use` denied for everything else, no Omnigent tool relay. This applies to every authorized OpenCode session, not only local ones. Sessions on a host without the gate are not protected.
- **Web tools.** OpenCode permission deny rules did not stop its web tools in testing. In the campaign stack they are stopped by the sandbox network, and the session's request is refused with HTTP 403. A `local_inference` session on a non-sandboxed host keeps them.
- **Grading.** A second sandbox without network or user directories grades each cell. The model can write anything into its repository, so graders never run git or code from it outside that sandbox. The grader module, which holds the reference answers, is not mounted in the session sandbox.

## Context findings (2026-12-23, Ollama 0.40.25)

- The server default context is 16384. A model already loaded at 8192 or 32768 through the native API is reloaded to 16384 by a `/v1` request, and `num_ctx` in a `/v1` body is ignored. Omnigent sessions therefore get the server default, and the 8K/16K/32K ladder is available only to the native benchmark.
- With the Omnigent tool relay OpenCode sent 57 tools (about 76 KB of schemas). With the lockdown it sent 12 (13 KB), plus about 17 KB of system prompt, which leaves room for small tasks at 16K. Larger tasks need 32K.
- `gpt-oss:20b` loaded with no GPU offload (13.1 GiB in system memory). Cold load took about 20 s.
