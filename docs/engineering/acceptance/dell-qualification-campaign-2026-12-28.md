# Dell qualification campaign evidence, 2026-12-28

Read from a copy of the `ai-rooted` campaign state (campaign `dell-1798070716`) and regraded nothing. 13 of 31 cells have run; 18 are pending. One round per cell, so **no model is qualified for any category**. Reasoning quality of every written answer still awaits independent review.

| Model | Task | State | Score | Seconds | Outcome | Peak pages/s |
| --- | --- | --- | --- | --- | --- | --- |
| gpt-oss:20b (`a0b38d0b19f7`) | architecture-deviation | passed | 1.0 | 1119 | passed | 124 |
| qwen4:35b-a3b (`005324712b4c`) | architecture-deviation | passed | 1.0 | 757 | passed | 278 |
| qwen4:35b-a3b (`005324712b4c`) | coding-suite | passed | 1.0 | 1241 | passed | 370 |
| qwen4:35b-a3b (`005324712b4c`) | orchestration-assignment | failed | 0.75 | 1028 | graded wrong | 448 |
| qwen3.8:27b (`db6dd4b77689`) | architecture-deviation | failed | 1.0 | 10070 | session failed | 2469 |
| qwen3.8:27b (`db6dd4b77689`) | coding-suite | passed | 1.0 | 3058 | passed | 66 |
| qwen3.8:27b (`db6dd4b77689`) | orchestration-assignment | passed | 1.0 | 6475 | passed | 182 |
| deepseek-r1:32b (`901e4679cfde`) | architecture-deviation | failed | 0.0 | 999 | graded wrong | 4247 |
| deepseek-r1:32b (`901e4679cfde`) | coding-suite | failed | 0.0 | 3904 | graded wrong | 56 |
| deepseek-r1:32b (`901e4679cfde`) | orchestration-assignment | failed | 0.0 | 787 | graded wrong | 0 |
| gemma4:31b (`f705ac995624`) | architecture-deviation | passed | 1.0 | 5996 | passed | 56942 |
| gemma4:31b (`f705ac995624`) | coding-suite | passed | 1.0 | 3973 | passed | 350146 |
| gemma4:31b (`f705ac995624`) | orchestration-assignment | unhealthy | 0.0 | 9827 | stalled | 125 |

## Attribution

- **About the model** (session finished, answer graded wrong): `deepseek-r1:32b` on all three tasks, including no progress on any coding check; `qwen4:35b-a3b` on orchestration, where it got all assignments right and refused one worker it should not have.
- **Not about the model, pending investigation:** `qwen3.8:27b` architecture (session failed; the partial answer was correct) and `gemma4:31b` orchestration (stalled for 9827 s).
- The campaign report now counts these separately (`model_failures`, `execution_failures`) and proposes `inconclusive` for a category whose only failures are execution failures.
- **Resource safety:** the two `gemma4:31b` passes recorded peaks of 56,942 and 350,146 pages/s and available memory as low as 1.0 and 2.3 GiB, below the 5 GiB reserve. Only extremes were kept, so duration is unknown. Do not treat these passes as showing that the model can run safely on this machine. Its recorded loaded size (1.1 GB against 20 GB of weights) also shows the model telemetry observed something else.
- The watchdog stopped paging only when there was also no progress. It now stops sustained paging (5 minutes over 2,000 pages/s) even with progress.

## Not covered

Categories in the exercise set cover architecture, investigation and research, requirements, planning, orchestration, code review, operations, documentation and code change; only architecture, orchestration and coding have run. No result is applied to worker routing automatically.
