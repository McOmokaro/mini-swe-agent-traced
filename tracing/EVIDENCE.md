# Evidence & Verification Tracker — Sentry Agent Tracing Challenge

## Standing protocol (owner-adopted from roster Part 3 — applies to every claim)

1. **Command + exit code** — record the exact command and its exit status. Zero exit with no artifact is not proof.
2. **Artifact path** — every claim names a file that exists.
3. **Diff or hash** — code changes carry `git diff --stat` / commit hash; receipts get hash-verification where available.
4. **Independent judge** — the worker never scores its own output. Scores come from a separate model/personas/simulated panel.
5. **Two-tool agreement** — material claims (e.g. "video is under the limit") verified with two independent tools.
6. **Fail-closed** — unverifiable ⇒ `UNVERIFIED`, never "passed".
7. **No silent auto-submit** — submission is human-only; agent prepares + preflights, owner submits.

**Reject outright:** single aggregate score w/o per-criterion breakdown · "compiles" w/o test/smoke log ·
README claims w/o the actual file · strategy w/o the specific track brief · judging sim w/o questions + objections.

## Evidence inventory (Sentry build)

| Item | Artifact | Verification |
|---|---|---|
| Harness installed | mini-swe-agent 3.1.0 | `pip show mini-swe-agent` → 3.1.0 |
| External tracer | `sentry-mini/mini_tracer.py` | git commits; span model documented in README |
| Matrix runner | `sentry-mini/run_harness.py` | H1–H5 stub runs, all exit 0 |
| Stub matrix audits | `runs/conv_final_h1..h5.jsonl`, `runs/smoke_h1..h5.jsonl` | per-span JSONL: names, attrs, parents, durations |
| Broken-tool fidelity | `runs/conv_final_h4.jsonl` | `mini.run.broken_tool_calls=2`, `wasted_tokens=1045` |
| Multi-turn conversation | `runs/conv_final_h5.jsonl` | 3 × `invoke_agent` spans, ONE `gen_ai.conversation.id` |
| Live-path check (pre-DSN) | `runs/conv_livpath_h*.jsonl` | `mode: LIVE` under invalid reserved-domain DSN; DNS-fail ⇒ nothing deliverable |
| **Live smoke (REAL DSN)** | `factory/stage4_fabrication/live_smoke_verification.txt` | **2 traces + 2 Conversations in Sentry project `sentry-mini`** (`smoke_live_h1` 4,960 tok; `smoke_live_h2` 470 tok); commit `437104c` |
| Sentry account setup | owner-authorized agent-handoff | CLI v4.9.0 auth'd; project `sentry-mini` created; DSN stored in mini env, never printed |
| Secret-shape scan | project grep + git-history scan | 0 hits (`nvapi-` / `sk-` / DSN shapes) |
| Git history | sentry-mini + factory repos | small commits, hashes via `git log --oneline` |

## Pending (stage → evidence)

- [x] ~~Live smoke → confirmed visible in owner's Sentry project~~ (DONE — H2 + H1; see above)
- [x] **Real-model matrix H1–H5** → COMPLETE & CLI-VERIFIED in Sentry: H1 12,495 tok / $0.004119 · H2 563 tok / $0.000645 · H3 21,395 tok, 2 broken tools · H4 1,270,713 tok, 2 broken tools · **H5 42,308 tok / $0.013961 (3 turns, ONE conversation)**; 12 `invoke_agent` traces; evidence: `factory/stage4_fabrication/real_matrix_verification.txt` + `sentry-mini/real_matrix_results.json`. Substitutions (glm-5.3 EOL; glm-flash too slow) recorded in README + results JSON.
- [x] **Deep-dive lanes (instrumentation v2)** → `deep_v1` (3 steps / 10 spans) + `deep_v2` obstacle course (**13 steps / 40 spans**, CLI-verified: 31,907 tok / $0.002138; engine share 99.6% model-time); step lens (`invoke → step → chat/tool`) + engine physics; evidence: `factory/stage4_fabrication/deep_dive_verification.txt`, `runs/deep_v*.jsonl`.
- [x] **Fixed fork `mini-swe-agent-fixed`** (commit `28b287e` on upstream `eea7bc9`; MIT; 5 files, +163/−21; fork notice + FIXES.md; tests **10/10**): defect #1 `context_window` fallback chain (registry → env → 128000 warn); defect #2 cost lookup warn-and-continue + strict `'error'` mode. Traced before/after: pristine crash spans (`real_h1_v1`, 4–16 ms step-1 failures) vs `fixed_v1` conversation (fixed harness, no workarounds, external tracer unchanged). **PUBLISHED: github.com/McOmokaro/mini-swe-agent-fixed** (public; owner-approved push; HEAD verified via ls-remote + raw fetch).
- [ ] Real Screenshot set per README checklist (Sentry UI; note resolutions; redact what owner wants)
- [ ] Demo video — stageshow strictly + bento grid; real evidence stays real; simulated screens stay labeled
- [ ] DEV post draft (shape targets: many headings, images, code blocks, ≥1 table, demo video; ≥10 min substance)
- [ ] Judge-simulation panel pass (independent — never self-graded)
- [ ] Final preflight-style audit → owner submits (deadline Dec 27, 23:59 PST)

## Research levers (from owner's compiled studies) — status

| Lever | Status |
|---|---|
| Many small commits > one dump | ✅ in practice (both repos) |
| README/post depth: headings, images, code blocks | ⏳ expand with real numbers after live runs |
| Demo video or table (~2× winners) | ✅ planned: video (stageshow+bento) AND matrix table |
| Narrow scope, smallest thing done well | ✅ smallest harness (mini-swe-agent) traced end-to-end |
| Differentiation (convergent-risk) | ✅ stated: external tracing of the smallest agent + broken/waste metrics + JSONL audit receipts |
| Hygiene: public repo, license, no leaked keys | ⏳ repo public at submit time (owner); key scans ✅ clean |
| Reactions (tie-break on DEV) | ⏳ post quality + share plan at publish |
