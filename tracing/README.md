# sentry-mini — Traced small harness for the Sentry Agent Tracing Challenge

**Status: LIVE — the full 5-harness matrix (real models) is verified in Sentry.**
Project: `polymorph-technologies-l/sentry-mini` · **12 `invoke_agent` traces** · 5 real conversations,
all confirmed with the Sentry CLI (`sentry agent-conversation list`, `sentry trace list`).
Evidence: `real_matrix_results.json` (this repo) + the CLI-output transcript in the factory
workspace (`factory/stage4_fabrication/real_matrix_verification.txt`).

## What this is

- **Subject under test:** `mini-swe-agent` **3.1.0** — the "100-line" minimal AI agent
  harness (SWE-agent team, Princeton/Stanford; MIT; `pip install mini-swe-agent`).
  **Not modified.**
- **External tracer:** `mini_tracer.py` — observes harness runs via the harness's
  documented subclassing hooks (`DefaultAgent.run/query/execute_actions`) and emits
  Sentry Agent Tracing spans. The harness is instrumented *from the outside*; the
  tracer is its own module.
- **Runner:** `run_harness.py` — the 5-harness matrix (H1–H5); stub mode for offline
  verification, real mode for live models.

Runtime: `/usr/bin/python3` (3.12.3) — mini-swe-agent 3.1.0, sentry-sdk 3.1.0,
litellm 1.96.2, opentelemetry 1.45.2 (user-site).

## The real matrix (Sentry-verified, Dec 23, 2026)

| # | Scenario | Model (live) | Conversation | Tokens | Cost (Sentry) | Notes |
|---|---|---|---|---|---|---|
| H1 | full tools, long context | nemotron-3-ultra-550b | `real_h1_v1` | 12,495 | $0.004119 | real agent loop, 6 tool calls |
| H2 | **zero tool calls** (chat-only) | nemotron-3-ultra-550b | `real_h2_v1` | 563 | $0.000645 | single model call, no tools |
| H3 | **error injection**, recovery | nemotron-3.5-lightning-30b | `real_h3_v1` | 21,395 | — | 2 broken tool calls (injected, labeled) |
| H4 | **broken tools / runaway loop** | nemotron-3-nano-omni-30b | `real_h4_v1` | 1,270,713 | — | 114 tool calls; real runaway — the waste story |
| H5 | **multi-turn** (3 turns) | nemotron-3-ultra-550b | `real_h5_v1` | 42,308 | $0.013961 | ONE conversation across 3 runs, all `Submitted` |

Models absent from Sentry's pricing registry show `$0.00` in its Cost column; tokens and
latency are real either way. Stub-mode numbers (used for offline verification) are
synthetic and labeled.

### Model substitutions & the fix chain (what went wrong → fixed)

1. **`glm-5.3` end-of-life.** The originally planned H1/H4 model returned HTTP 410 from
   the NVIDIA endpoint ("reached its end of life on 2026-10-28"). Lanes were re-probed
   against the live model list and re-mapped: H1/H2/H5 → `nemotron-3-ultra-550b`;
   `glm-5.3-flash` proved unusably slow (420 s timeout after 2 calls) → H3 →
   `nemotron-3.5-lightning-30b`, H4 → `nemotron-3-nano-omni-30b`.
2. **`ValueError: Please set model.context_window`.** NVIDIA-endpoint models are absent
   from litellm's registry, so the first agent step crashed. Fixed by passing
   `context_window=128000` when constructing the model.
3. **Lossless live-mode audit.** Sentry SDK span objects don't mirror late-set attributes
   into the local JSONL; a recording proxy (`_LiveSpanProxy`) now captures every attribute
   exactly as sent, plus a pre-exit `sentry_sdk.flush()`.
4. **Pipeline hygiene.** A truncated output pipe can SIGPIPE-kill a lane's writer and
   falsify its exit code; lanes write logs to files instead.

Each fix has a matching commit in this repository's history.

## Deep-dive lane — instrumentation v2 (step lens + engine physics)

Beyond the 5-lane matrix, one **deep-dive lane** runs a genuine obstacle course: the
harness must diagnose a broken script (`broken.sh` — real bash syntax error), fix a
corrupted CSV, compute a sum, write a report, and verify every artifact. No injections:
real failures only.

The v2 tracer adds a third level of depth to every run:

```
invoke_agent mini-swe-agent        gen_ai.invoke_agent
 └── step N                        mini.step             (one per loop iteration)
      ├── chat <model>             gen_ai.chat
      └── execute_tool bash        gen_ai.execute_tool
```

…plus "engine physics" attributes: `mini.run.model_time_ms` vs `mini.run.tool_time_ms`
and `mini.run.engine_share_pct` (where the time actually goes),
`mini.run.output_tokens_per_s` (generation throughput), `mini.run.avg_model_call_ms`,
per-step token deltas (`mini.step.tokens_in/out`, `mini.step.model_calls`,
`mini.step.tool_calls`), token mix where the provider reports it
(`mini.step.reasoning_tokens`, `mini.step.cached_tokens`), context size per call
(`mini.step.context_messages`), and per-tool output size (`mini.tool.output_bytes`,
`mini.tool.output_lines`).

**Deep lanes, observed (Sentry CLI-verified):**

| Run | What happened | Steps | Spans | Tokens | Cost | Engine share |
|---|---|---|---|---|---|---|
| `deep_v1` | one-shot FizzBuzz solve | 3 | 10 | 5,237 | $0.000494 | 99.5% model / 0.5% tools |
| `deep_v2` | obstacle course: read → diagnose → fix `broken.sh` → verify exit 0 → fix `data.csv` → sum → report → submit | **13** | **40** | **31,907** | **$0.002138** | 99.6% model / 0.4% tools |

The `deep_v2` waterfall reads like a lab notebook: 13 steps, 13 model calls, 12
commands — each with its exact command line, exit code, and output size attached.

## Span model (Sentry Agent Tracing conventions, Python SDK 3.x)

```
invoke_agent mini-swe-agent          gen_ai.invoke_agent   1 per run (root)
 ├── chat <model>                    gen_ai.chat           1 per model call
 ├── execute_tool bash               gen_ai.execute_tool   1 per command execution
 └── ...
```

| Attribute | Where | Purpose |
|---|---|---|
| `gen_ai.conversation.id` | every span | Conversations grouping (H5 = 3 turns share one id) |
| `gen_ai.input.messages` | chat spans | OTEL shape `[{role, parts}]` → conversation titles/transcript |
| `gen_ai.output.messages` | chat spans | assistant text + tool calls |
| `gen_ai.usage.input_tokens` / `output_tokens` | chat spans | token accounting (Sentry cost calc) |
| `mini.run.tokens_in` / `tokens_out` / `cost_usd` | invoke span | aggregate across all chat spans in the run |
| `mini.run.broken_tool_calls` | invoke span | executions that failed (exception / rc<0) |
| `mini.run.wasted_tokens` | invoke span | tokens billed on calls that produced no usable action |
| `mini.tool.broken` / `returncode` / `exception` | tool spans | per-call detail; broken calls get error status |
| `mini.tool.submitted` | tool span | normal completion path (not an error) |
| `mini.step.cost_usd` / `wasted` / `wasted_tokens` | chat spans | per-call cost and waste detail |

## Modes

- **local (no DSN):** spans recorded to `runs/<conversation>.jsonl` + printed summary.
  **Nothing is sent anywhere.**
- **live:** active exactly when `SENTRY_DSN` is present in the *process environment*.
  Spans go to Sentry via `sentry_sdk.start_span` + `sentry_sdk.ai.set_conversation_id`;
  the JSONL mirror stays lossless.

## Commands

```bash
cd sentry-mini
# offline verification (no credentials, scripted responses, real code paths)
/usr/bin/python3 run_harness.py --harness H4 --stub --conversation-id demo_h4

# real run (requires keys in the process environment; see Security)
/usr/bin/python3 run_harness.py --harness H1 --model nvidia_nim/nvidia/nemotron-3-ultra-550b-a55b --conversation-id rerun_h1

# verify arrival with the Sentry CLI (the only accepted proof)
sentry agent-conversation list polymorph-technologies-l/sentry-mini --period 1h
sentry trace list polymorph-technologies-l/sentry-mini --period 1h
```

## Runbook (rerun / extend)

1. Credentials live in the runner's env file (see Security); nothing is pasted in chat or code.
2. Probe model liveness before a matrix (`GET /v1/models` on the endpoint) — models EOL.
3. Run lanes; **verify via the Sentry CLI** — a zero exit code alone is not proof of arrival.
4. Local JSONL audit in `runs/` mirrors every span for offline inspection.

## Known gaps / honesty notes

- **H3 "streaming"**: mini-swe-agent 3.1.0's litellm path does not stream responses; the
  streaming dimension is documented as not exercised. Do not claim streaming metrics.
- **Injected failures** (H3/H4) come from `ErrorInjectingEnvironment` — deterministic and
  labeled (`mini.tool.injected_error`); in production the same span shape occurs naturally
  when a command times out or exits abnormally.
- **Stub-mode numbers are synthetic** (scripted tokens, registered stub pricing); real
  numbers come only from real runs.
- H4's token count is a genuine runaway-loop observation, not an injected number.

## Security

- No secret value ever appears in code, logs, or chat. DSN presence is checked as a
  boolean only (`SET`/`UNSET`). No traces are sent in local mode.
- `runs/` and `sandbox/` are generated artifacts (safe to clear).
