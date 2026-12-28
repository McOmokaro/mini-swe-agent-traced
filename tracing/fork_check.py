#!/usr/bin/env python3
"""
fork_check.py — traced run through the FIXED harness fork, deliberately WITHOUT the
workarounds that the pristine harness required:

  * no `context_window=...` argument  -> exercises fork fix #1 (registry fallback)
  * default cost tracking             -> exercises fork fix #2 (warn, don't crash)

The external tracer is unchanged: the same mini_tracer observes the fixed harness.
Run with the fork first on PYTHONPATH:

  PYTHONPATH=../mini-swe-agent-fixed/src /usr/bin/python3 fork_check.py --conversation-id fixed_v1
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mini_tracer import Tracer, TracingAgent, summarize_run  # noqa: E402
from run_harness import ensure_sandbox, load_agent_config, make_env  # noqa: E402

TASK = (
    "In the current directory: create untested.py that prints the numbers 1 to 5, one per line. "
    "Run it with python3 and save the output to out.txt. Verify the content of out.txt, "
    "then finish."
)


def main() -> int:
    ap = argparse.ArgumentParser(description="Traced run through the fixed harness fork.")
    ap.add_argument("--model", "-m", default="nvidia_nim/nvidia/nemotron-3.5-lightning-30b-a3b")
    ap.add_argument("--conversation-id", default="fixed_v1")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)

    import minisweagent

    harness_path = str(minisweagent.__file__)
    print(f"harness in use : {harness_path}")
    assert "mini-swe-agent-fixed" in harness_path, "NOT running the fork — set PYTHONPATH to the fork's src/"

    ensure_sandbox()
    cfg = load_agent_config()
    tracer = Tracer(conversation_id=args.conversation_id)

    # Deliberate: no context_window, default cost tracking — the pristine harness crashed
    # on both; the fork must survive both.
    from minisweagent.models.litellm_model import LitellmModel

    model = LitellmModel(model_name=args.model, model_kwargs={"drop_params": True})

    agent = TracingAgent(model, make_env("H1"), tracer=tracer, **cfg)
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
