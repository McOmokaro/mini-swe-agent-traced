#!/usr/bin/env python3
"""
run_harness.py — 5-harness matrix runner for the traced small harness.

Runs mini-swe-agent (the SUBJECT UNDER TEST) under the external tracer from
mini_tracer.py. Each harness is one scenario from the owner-approved matrix:

  H1  glm-5.3   full tools, long context
  H2  nemotron  no tools (zero tool calls; chat-only trace)
  H3  glm-flash error injection (a tool call fails mid-run; agent recovers)
  H4  glm       broken tool calls (injected execution failures + a format error)
  H5  nemotron  multi-turn (3 turns, ONE conversation id -> Sentry Conversations)

Modes:
  --stub   : no credentials needed; scripted responses through the real
             harness code path (parsing, cost calc, observation formatting).
             Real bash commands still execute in a scratch sandbox.
  (default): real model run — requires the model endpoint credentials to be
             present in the environment (owner-provided; never handled here).

Nothing is sent to Sentry unless SENTRY_DSN is present in the process env.
No .env files are read. No secrets are printed.

Usage:
  /usr/bin/python3 run_harness.py --harness H1 --stub
  /usr/bin/python3 run_harness.py --harness H3 --stub --jsonl runs/H3.jsonl
  /usr/bin/python3 run_harness.py --harness H1 --model nvidia_nim/z-ai/glm-5.3
  /usr/bin/python3 run_harness.py --harness H5 --model openrouter/nvidia/nemotron-3-ultra-550b-a55b:free
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from mini_tracer import (
    AGENT_NAME,
    ErrorInjectingEnvironment,
    ScriptedStubModel,
    Tracer,
    TracingAgent,
    summarize_run,
)

PROJECT_DIR = Path(__file__).resolve().parent
RUNS_DIR = PROJECT_DIR / "runs"
SANDBOX_DIR = PROJECT_DIR / "sandbox"

DEFAULT_TASKS = {
    "H1": "Audit the files in the sandbox directory: list them, inspect any README, and report a summary.",
    "H2": "Without running any commands, describe in prose the difference between latency and tokens in agent traces.",
    "H3": "Process the data files in the sandbox. Expect a transient failure; investigate and recover.",
    "H4": "Probe the environment's tools; some tool invocations fail; characterize the failures.",
    "H5": "Turn 1: create a small text file. Turn 2: verify its content. Turn 3: append a line and verify again.",
}

# ── Stub scripts (deterministic; real commands, canned model replies) ────────
STUB_SCRIPTS = {
    "H1": [
        {"text": "THOUGHT: list the sandbox first.", "command": f"ls -la {SANDBOX_DIR}", "tokens": (600, 60)},
        {"text": "THOUGHT: read the README for the long context block.", "command": f"cat {SANDBOX_DIR}/README-task.md", "tokens": (1500, 80)},
        {"text": "THOUGHT: summarize and finish.", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && echo 'sandbox audited: 2 files, README read'", "tokens": (2600, 120)},
    ],
    "H3": [
        {"text": "THOUGHT: list data files.", "command": f"ls {SANDBOX_DIR}", "tokens": (400, 40)},
        {"text": "THOUGHT: process the data file.", "command": f"cat {SANDBOX_DIR}/data.txt", "tokens": (900, 60)},
        {"text": "THOUGHT: retry step after the transient failure.", "command": f"cat {SANDBOX_DIR}/data.txt", "tokens": (1200, 50)},
        {"text": "THOUGHT: done, submit.", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && echo 'recovered from transient failure'", "tokens": (1600, 90)},
    ],
    "H4": [
        {"text": "THOUGHT: probe tool A.", "command": "echo probe-A-ok", "tokens": (300, 30)},
        # Unknown tool name -> parse error -> FormatError -> wasted tokens (billed call, no action)
        {"tool_name": "not_a_real_tool", "arguments": {"command": "echo nope"}, "text": "THOUGHT: call a tool that does not exist.", "tokens": (450, 40)},
        # Tool call with valid name but missing required 'command' argument -> FormatError
        {"tool_name": "bash", "arguments": {"wrong_key": "value"}, "text": "THOUGHT: malformed arguments.", "tokens": (520, 35)},
        {"text": "THOUGHT: recover with a good call.", "command": "echo probe-recovered", "tokens": (700, 45)},
        {"text": "THOUGHT: finish.", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && echo 'characterized injected failures'", "tokens": (900, 70)},
    ],
    "H5": {  # per-turn scripts (list of lists)
        "turn1": [
            {"text": "THOUGHT: create the file.", "command": f"echo 'turn1 content' > {SANDBOX_DIR}/multi_turn.txt && cat {SANDBOX_DIR}/multi_turn.txt", "tokens": (220, 30)},
            {"text": "THOUGHT: submit.", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && echo 'created'", "tokens": (300, 25)},
        ],
        "turn2": [
            {"text": "THOUGHT: verify the file.", "command": f"cat {SANDBOX_DIR}/multi_turn.txt", "tokens": (260, 28)},
            {"text": "THOUGHT: submit.", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && echo 'verified'", "tokens": (320, 22)},
        ],
        "turn3": [
            {"text": "THOUGHT: append and verify.", "command": f"echo 'turn3 appended' >> {SANDBOX_DIR}/multi_turn.txt && cat {SANDBOX_DIR}/multi_turn.txt", "tokens": (340, 34)},
            {"text": "THOUGHT: submit.", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && echo 'appended'", "tokens": (380, 24)},
        ],
    },
}


def load_agent_config() -> dict:
    """Load the mini-swe-agent 'mini' template set (tool-call flavour)."""
    import yaml

    cfg_path = Path(__import__("minisweagent").package_dir) / "config" / "mini.yaml"
    cfg = yaml.safe_load(cfg_path.read_text())
    return cfg["agent"]


def ensure_sandbox() -> None:
    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    (SANDBOX_DIR / "README-task.md").write_text(
        "# Task sandbox\n\nThis file is intentionally stuffed with context so that "
        "prompt tokens grow across turns.\n" + ("Filler line for long-context harness H1. " * 120) + "\n"
    )
    (SANDBOX_DIR / "data.txt").write_text("alpha\nbeta\ngamma\n")


def make_env(harness: str):
    if harness in ("H3", "H4"):
        fail_at = [2] if harness == "H3" else [3, 4]
        mode = "exception"
        return ErrorInjectingEnvironment(fail_calls=fail_at, fail_mode=mode, cwd=str(SANDBOX_DIR))
    return ErrorInjectingEnvironment(fail_calls=[], cwd=str(SANDBOX_DIR))


def run_stub_harness(harness: str, conversation_id: str | None, jsonl: Path | None) -> int:
    agent_cfg = load_agent_config()
    tracer = Tracer(conversation_id=conversation_id, jsonl_path=jsonl)

    if harness == "H5":
        turn_tasks = [
            "Turn 1 of 3: create a small text file named multi_turn.txt in the current directory containing the line 'turn1 content'.",
            "Turn 2 of 3: verify the content of multi_turn.txt.",
            "Turn 3 of 3: append the line 'turn3 appended' to multi_turn.txt and verify the result.",
        ]
        for i, (turn_name, turn_task) in enumerate(zip(["turn1", "turn2", "turn3"], turn_tasks), start=1):
            tracer.run_id = f"run_{turn_name}"
            model = ScriptedStubModel(STUB_SCRIPTS["H5"][turn_name])
            env = make_env("H5")
            agent = TracingAgent(model, env, tracer=tracer, **agent_cfg)
            agent.run(turn_task)
        print("\n" + summarize_run(tracer, None))
        print(f"turns completed : 3 (conv {tracer.conversation_id})")
        return 0

    if harness == "H2":
        # Text-only trace: zero tool calls.
        from minisweagent.models.litellm_model import LitellmModel  # noqa: F401  (kept for parity)

        model = ScriptedStubModel(
            [
                {
                    "text": "Latency is wall-clock time per call; tokens are billed input/output volume. "
                    "Traces show both per span.",
                    "tokens": (350, 120),
                }
            ]
        )
        attrs = {
            "sentry.op": "gen_ai.invoke_agent",
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.request.model": "stub/mini-harness",
            "mini.harness.name": AGENT_NAME,
            "mini.run.id": tracer.run_id,
        }
        with tracer.span(f"invoke_agent {AGENT_NAME}", attrs) as sp:
            chat_attrs = {
                "sentry.op": "gen_ai.chat",
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": "stub/mini-harness",
                "gen_ai.provider.name": "stub",
                "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.input.messages": tracer._otel_messages(
                    [{"role": "user", "content": DEFAULT_TASKS["H2"]}]
                ),
            }
            with tracer.span("chat stub/mini-harness", chat_attrs) as csp:
                resp = model.query_text([{"role": "user", "content": DEFAULT_TASKS["H2"]}])
                pt, ct, cost = tracer._extract_usage_cost(resp.get("extra") or {})
                csp.set_attribute("gen_ai.usage.input_tokens", pt)
                csp.set_attribute("gen_ai.usage.output_tokens", ct)
            if sp is not None:
                sp.set_attribute("mini.run.tokens_in", pt)
                sp.set_attribute("mini.run.tokens_out", ct)
                sp.set_attribute("mini.run.tool_calls", 0)
                sp.set_attribute("mini.run.model_calls", 1)
                sp.set_attribute("mini.run.cost_usd", round(cost, 6))
                sp.set_attribute("mini.run.broken_tool_calls", 0)
                sp.set_attribute("mini.run.wasted_tokens", 0)
                sp.set_attribute("mini.run.exit_status", "n/a (chat-only run)")
        print(resp.get("content", ""))
        print("\n" + summarize_run(tracer, {"tokens_in": pt, "tokens_out": ct, "cost_usd": cost, "broken_tool_calls": 0, "wasted_tokens": 0}))
        return 0

    model = ScriptedStubModel(STUB_SCRIPTS[harness])
    env = make_env(harness)
    agent = TracingAgent(model, env, tracer=tracer, **agent_cfg)
    result = agent.run(DEFAULT_TASKS[harness])
    print("\n" + summarize_run(tracer, agent._totals))
    print(f"exit_status     : {result.get('exit_status')}")
    return 0


def run_real_harness(harness: str, model_name: str, conversation_id: str | None, jsonl: Path | None) -> int:
    from minisweagent.models.litellm_model import LitellmModel

    agent_cfg = load_agent_config()
    tracer = Tracer(conversation_id=conversation_id, jsonl_path=jsonl)
    # NVIDIA-endpoint models aren't in litellm's registry: set context_window explicitly
    # (the agent loop's context management requires it; litellm returns None -> ValueError).
    model = LitellmModel(
        model_name=model_name,
        cost_tracking="ignore_errors",
        model_kwargs={"drop_params": True},
        context_window=128000,
    )

    if harness == "H2":
        attrs = {
            "sentry.op": "gen_ai.invoke_agent",
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.request.model": model_name,
            "mini.harness.name": AGENT_NAME,
            "mini.run.id": tracer.run_id,
        }
        with tracer.span(f"invoke_agent {AGENT_NAME}", attrs) as sp:
            chat_attrs = {
                "sentry.op": "gen_ai.chat",
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": model_name,
                "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.input.messages": tracer._otel_messages([{"role": "user", "content": DEFAULT_TASKS["H2"]}]),
            }
            with tracer.span(f"chat {model_name}", chat_attrs) as csp:
                resp = model.query_text([{"role": "user", "content": DEFAULT_TASKS["H2"]}])
                pt, ct, cost = tracer._extract_usage_cost(resp.get("extra") or {})
                csp.set_attribute("gen_ai.usage.input_tokens", pt)
                csp.set_attribute("gen_ai.usage.output_tokens", ct)
            if sp is not None:
                sp.set_attribute("mini.run.tokens_in", pt)
                sp.set_attribute("mini.run.tokens_out", ct)
                sp.set_attribute("mini.run.tool_calls", 0)
                sp.set_attribute("mini.run.model_calls", 1)
                sp.set_attribute("mini.run.cost_usd", round(cost, 6))
                sp.set_attribute("mini.run.broken_tool_calls", 0)
                sp.set_attribute("mini.run.wasted_tokens", 0)
                sp.set_attribute("mini.run.exit_status", "n/a (chat-only run)")
        print(resp.get("content", ""))
        print("\n" + summarize_run(tracer, {"tokens_in": pt, "tokens_out": ct, "cost_usd": cost, "broken_tool_calls": 0, "wasted_tokens": 0}))
        return 0

    if harness == "H5":
        for i, turn_task in enumerate(["Turn 1 of 3: create a small text file named multi_turn.txt in the current directory containing the line 'turn1 content'.",
                                        "Turn 2 of 3: verify the content of multi_turn.txt.",
                                        "Turn 3 of 3: append the line 'turn3 appended' to multi_turn.txt and verify the result."], start=1):
            tracer.run_id = f"run_turn{i}"
            env = make_env("H1")  # no injection for H5
            agent = TracingAgent(model, env, tracer=tracer, **agent_cfg)
            agent.run(turn_task)
        print("\n" + summarize_run(tracer, None))
        return 0

    env = make_env(harness)
    agent = TracingAgent(model, env, tracer=tracer, **agent_cfg)
    result = agent.run(DEFAULT_TASKS[harness])
    print("\n" + summarize_run(tracer, agent._totals))
    print(f"exit_status     : {result.get('exit_status')}")
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(description="Run the 5-harness matrix under the external Sentry tracer.")
    ap.add_argument("--harness", "-H", required=True, choices=["H1", "H2", "H3", "H4", "H5"])
    ap.add_argument("--stub", action="store_true", help="Use scripted stub model (no credentials).")
    ap.add_argument("--model", "-m", default=None, help="Model string for real runs, e.g. nvidia_nim/z-ai/glm-5.3")
    ap.add_argument("--conversation-id", default=None)
    ap.add_argument("--jsonl", default=None, type=Path)
    args = ap.parse_args()

    ensure_sandbox()
    conv = args.conversation_id or f"conv_{args.harness.lower()}_{int(time.time())}"

    if args.stub or not args.model:
        if not args.stub:
            print("NOTE: no --model given; defaulting to --stub (no credentials needed).", file=sys.stderr)
        rc = run_stub_harness(args.harness, conv, args.jsonl)
    else:
        rc = run_real_harness(args.harness, args.model, conv, args.jsonl)

    # Best-effort flush so live Sentry spans leave the process before exit.
    try:
        import sentry_sdk as _s
        _s.flush(timeout=15)
    except Exception:
        pass
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
