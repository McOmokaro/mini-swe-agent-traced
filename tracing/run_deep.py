#!/usr/bin/env python3
"""
run_deep.py — the DEEP-DIVE lane: one long, genuine multi-step debugging session
under the external tracer (instrumentation v2: step lens + engine physics).

The harness must: write a buggy FizzBuzz script WITHOUT testing it, run it, save
the output, inspect it, fix what's wrong, re-run until correct, then finish.
Every loop iteration ("step") and every model call and every command lands in
Sentry as its own span — a genuinely deep waterfall, not a smoke test.

Usage:
  /usr/bin/python3 run_deep.py --model nvidia_nim/nvidia/nemotron-3.5-lightning-30b-a3b \
      --conversation-id deep_v1
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from minisweagent.models.litellm_model import LitellmModel  # noqa: E402
from mini_tracer import Tracer, TracingAgent, summarize_run  # noqa: E402
from run_harness import ensure_sandbox, load_agent_config, make_env  # noqa: E402

TASK = (
    "Complete ALL of the following subtasks, verifying each with a command as you go. "
    "1) The file broken.sh in the current directory fails when run. Diagnose why and fix it so "
    "`bash broken.sh` exits 0. "
    "2) The file data.csv has three rows; its second column must contain only integers, but one "
    "row is wrong. Find it and fix it. "
    "3) After the CSV is fixed, compute the sum of the second column with a python3 one-liner and "
    "save it to sum.txt. "
    "4) Create report.txt with one line per subtask: the broken.sh fix confirmed, the data.csv fix "
    "confirmed, and the computed sum. "
    "5) Finish only when every artifact is correct and verified."
)


def setup_deep() -> None:
    """Plant genuinely broken artifacts — real failures, nothing injected."""
    from run_harness import SANDBOX_DIR

    (SANDBOX_DIR / "broken.sh").write_text(
        "#!/bin/bash\n"
        "# prints a greeting\n"
        "if [ 1 -eq 1 ] then\n"
        '  echo "everything is fine"\n'
        "fi\n"
        "echo done\n"
    )
    (SANDBOX_DIR / "data.csv").write_text("alpha,1\nbeta,two\ngamma,3\n")


def main() -> int:
    ap = argparse.ArgumentParser(description="Deep-dive traced lane (multi-step debugging).")
    ap.add_argument("--model", "-m", required=True)
    ap.add_argument("--conversation-id", default="deep_v1")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ensure_sandbox()
    setup_deep()
    cfg = load_agent_config()

    tracer = Tracer(conversation_id=args.conversation_id)
    model = LitellmModel(
        model_name=args.model,
        cost_tracking="ignore_errors",
        model_kwargs={"drop_params": True},
        context_window=128000,
    )
    env = make_env("H1")  # genuine behavior: NO failure injection in the deep lane
    agent = TracingAgent(model, env, tracer=tracer, **cfg)

    result = agent.run(TASK)

    print("\n" + summarize_run(tracer, agent._totals))
    print("exit_status:", result.get("exit_status"))
    print("steps:", agent._step_count)

    try:
        import sentry_sdk

        sentry_sdk.flush(timeout=15)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
