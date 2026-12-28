# mini-swe-agent · traced

**The 100-line AI agent harness, watched from the outside with Sentry Agent Tracing — the two real defects that kill real runs, the evidence, and the fix.**

> ### 🏆 Built for the [DEV.to **Sentry Agent Tracing Challenge**](https://dev.to/challenges/sentry-2026-12-02) (December 2026) — tag `#sentrychallenge`
> Start with **[FIXES.md](FIXES.md)** (the defects & repairs), **[SUBMISSION.md](SUBMISSION.md)** (challenge context), and **[`tracing/EVIDENCE.md`](tracing/EVIDENCE.md)** (raw verification transcripts).

---

## ▶ Watch it (88 seconds, recorded from real runs)

**[Full walkthrough (mp4)](docs/demo-walkthrough.mp4)** — crash on the pristine harness → the fixed fork completing the *same* path → live spans leaving for Sentry → the evidence board.

![the fixed harness completing the path that used to crash — both fix warnings on screen](docs/gif-fix-run.gif)

![a live instrumented run — `Tracer LIVE`, spans sent to Sentry, run totals on screen](docs/gif-live-traces.gif)

*Every terminal frame above is a **real recorded run**, not a re-enactment. The full cut is 88 s at 1080p.*

## The story in six beats

1. **Subject:** [`mini-swe-agent`](https://github.com/SWE-agent/mini-swe-agent) — >74% on SWE-bench Verified in ~100 lines. Small enough that nothing can hide; real enough that failures matter.
2. **Method:** an **external tracer** (this repo, `tracing/`) hooks the harness's documented subclassing points and emits Sentry Agent Tracing spans — `invoke_agent → step → chat / execute_tool` — with conversation ids, OTEL-shaped messages, token/cost accounting and "engine physics" (`model_time_ms` vs `tool_time_ms`). The harness is traced **unmodified**; the tracer is never the subject.
3. **What the trace showed:** **99.6% of the agent's life is spent thinking, 0.4% doing** (35,088 ms model vs 148 ms commands on the deep run) — and, more importantly, two defects that kill real runs:
   - **every run crashed at step one** on any model outside LiteLLM's registry → `ValueError: Please set model.context_window` (first `chat` span dead in 4–16 ms, root span `internal_error`);
   - **finished runs died at the cost step** → `RuntimeError: Error calculating cost…` (even a computed 0.0 crashed it).
4. **The fix — in the harness, not around it:** context-window resolution now falls back (explicit → registry → `MSWEA_CONTEXT_WINDOW` → safe 128 k default **with a warning**); cost tracking **warns and continues** by default (`cost_tracking: 'error'` restores strictness).
5. **Before → after, both in Sentry:** `real_h1_v1` dies at ~4 ms; `fixed_v1` — same tracer, no workarounds — completes: 13 spans, 4 steps, `Submitted`.
6. **Receipts, not vibes:** every number is re-readable from Sentry via the CLI; the fix ships under the upstream project's own test suite, **674 passed / 0 failed**, plus lint/docs/link CI.

## What's in this repo

| Path | What it is |
|---|---|
| `src/`, `tests/`, `pyproject.toml` | the **fixed harness** (fork of upstream `eea7bc9`, MIT — see Credits) |
| [`FIXES.md`](FIXES.md) | the two defects, the repairs, the reasoning, the tests |
| `tracing/mini_tracer.py` | the **external Sentry tracer** (spans, conversations, engine physics) |
| `tracing/run_harness.py` · `run_deep.py` | the 5-lane matrix runner (H1–H5) + the deep-dive obstacle course |
| `tracing/runs/*.jsonl` | **raw span-level audit records** for every claimed number |
| [`tracing/EVIDENCE.md`](tracing/EVIDENCE.md) · `real_matrix_results.json` | verification transcripts + the machine-readable results |
| `docs/` | the demo video + inline GIFs |

## Quickstart

```bash
git clone https://github.com/McOmokaro/mini-swe-agent-traced
cd mini-swe-agent-traced

# 1) the fixed harness — point it at ANY model; unregistered models warn, never crash
pip install -e .
mini -m "your-provider/your-model" -t "Create hello.txt and verify it" -y

# 2) the tracer, offline (no credentials, scripted responses, real code paths)
cd tracing
python3 run_harness.py --harness H4 --stub --conversation-id demo_h4
```

To send live traces to your own project: set `SENTRY_DSN` (plus your model key) in the environment and run the same commands without `--stub`.

## The two fixes (why they matter beyond this repo)

Both fixes are **backward-compatible** and target failure modes that hit *any* custom LiteLLM deployment backing a model that isn't in the registry: brand-new local/self-hosted models, niche endpoints, free tiers. Before the fix the agent is unusable on them; after, it degrades gracefully with an explicit warning. Details, tests and rationale: **[FIXES.md](FIXES.md)**.

## Verification & receipts

- **Sentry CLI re-read** of every conversation/span/token/cost after each run — transcripts in `tracing/EVIDENCE.md`; raw records in `tracing/runs/`.
- **Full-suite CI on every push** — the upstream project's own tests (plus lint, docs build, link checks): **674 passed / 0 failed**.
- **Fail closed:** anything unverified is labeled unverified — the honesty rules of the challenge entry were applied to the build itself.

## Credits & license

Built on the shoulders of **[SWE-agent/mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent)** by the Princeton/Stanford team (Kilian A. Lieret, Carlos E. Jimenez and contributors) — MIT. Upstream copyright is preserved in [`LICENSE.md`](LICENSE.md); modifications are noted there. This tree is a fork maintained by [@McOmokaro](https://github.com/McOmokaro): the two fixes, the tracing rig, the evidence and the demo — everything else is upstream, unmodified.

**Security:** see [SECURITY.md](SECURITY.md) — the harness executes model-authored commands *by design*; run it the way you'd run any code an LLM writes.
