"""
mini_tracer.py — External Sentry Agent Tracing bridge for the small harness
(mini-swe-agent 3.1.0, the SUBJECT UNDER TEST).

Architecture (owner-corrected):
  - The small harness (mini-swe-agent) is the traced subject. Its code is NOT
    modified; tracing is layered on via its documented subclassing hooks
    (DefaultAgent.run / query / execute_actions).
  - This module is the external tracer: it observes harness runs and emits
    gen_ai.* spans (Sentry Agent Tracing conventions) to Sentry when a DSN is
    present in the process environment, or records them locally to JSONL when
    there is no DSN (local-only mode — nothing is sent).

Span model (per Sentry manual-instrumentation docs, Python SDK 3.x):
  invoke_agent mini-swe-agent      gen_ai.invoke_agent   (root, one per run)
   ├── chat <model>                gen_ai.chat           (one per model call)
   ├── execute_tool bash           gen_ai.execute_tool   (one per tool exec)
   └── ...

Key attributes:
  gen_ai.conversation.id          on every span (Conversations grouping)
  gen_ai.input.messages           OTEL-shaped JSON string (titles + transcript)
  gen_ai.usage.input_tokens / gen_ai.usage.output_tokens   (chat spans)
  mini.run.* / mini.tool.* / mini.step.*   custom metrics on a `mini.` prefix:
      tokens_in, tokens_out, cost_usd, broken_tool_calls, wasted_tokens,
      latency_ms, returncode, broken, exit_status ...

Secrets: this module NEVER reads .env files and never prints any secret.
It only checks whether SENTRY_DSN is present in the process environment.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

# ── Sentry SDK (sentry-sdk 3.1.0; guarded) ───────────────────────────────────
try:
    import sentry_sdk
    import sentry_sdk.ai as _sentry_ai

    SENTRY_SDK_AVAILABLE = True
except Exception:  # pragma: no cover
    sentry_sdk = None
    _sentry_ai = None
    SENTRY_SDK_AVAILABLE = False

# ── mini-swe-agent (the subject under test; installed in py3.12 user-site) ──
from minisweagent import __version__ as MINI_VERSION
from minisweagent.agents.default import DefaultAgent
from minisweagent.environments.local import LocalEnvironment, LocalEnvironmentConfig
from minisweagent.exceptions import FormatError, Submitted
from minisweagent.models.litellm_model import LitellmModel

AGENT_NAME = "mini-swe-agent"
DEFAULT_JSONL_DIR = Path(__file__).resolve().parent / "runs"

logger = logging.getLogger("mini_tracer")


def _env_present(name: str) -> bool:
    """True if env var exists and is non-empty. Never returns or prints its value."""
    return bool(os.environ.get(name))


# ── Local span (recorded when live export is off) ────────────────────────────
class LocalSpan:
    """Records attributes locally; API-compatible subset of a Sentry span."""

    def __init__(self, name: str, attributes: Optional[Dict[str, Any]] = None):
        self.name = name
        self.attributes: Dict[str, Any] = dict(attributes or {})
        self.status = "ok"

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def set_attributes(self, attrs: Dict[str, Any]) -> None:
        self.attributes.update(attrs)

    def set_status(self, status: str) -> None:
        self.status = status


class _LiveSpanProxy:
    """
    Wraps a real Sentry span: forwards attribute writes to it AND records them
    into a local sink, so the JSONL audit is complete in live mode too.
    """

    def __init__(self, span: Any, sink: Dict[str, Any]):
        self._span = span
        self._sink = sink

    def set_attribute(self, key: str, value: Any) -> None:
        self._sink[key] = value
        try:
            self._span.set_attribute(key, value)
        except Exception:
            pass

    def set_attributes(self, attrs: Dict[str, Any]) -> None:
        self._sink.update(attrs)
        try:
            self._span.set_attributes(attrs)
        except Exception:
            pass

    @property
    def status(self) -> str:
        return getattr(self._span, "status", "ok") or "ok"

    @status.setter
    def status(self, value: str) -> None:
        self._sink["__status__"] = value
        try:
            self._span.status = value
        except Exception:
            pass

    def __getattr__(self, name: str) -> Any:  # delegate everything else
        return getattr(self._span, name)


# ── Tracer ───────────────────────────────────────────────────────────────────
class Tracer:
    """
    External tracer. One instance per run (or per conversation for multi-turn).

    live mode  (SENTRY_DSN present in process env): spans go to Sentry via
               sentry_sdk.start_span + set_conversation_id, AND mirror to JSONL.
    local mode (no DSN): spans recorded to JSONL + memory only. Nothing is sent.
    """

    _sentry_initialized = False

    def __init__(
        self,
        conversation_id: Optional[str] = None,
        run_id: Optional[str] = None,
        jsonl_path: Optional[Path | str] = None,
        environment: str = "hackathon",
        release: Optional[str] = None,
    ):
        self.conversation_id = conversation_id or f"conv_{uuid.uuid4().hex[:16]}"
        self.run_id = run_id or f"run_{uuid.uuid4().hex[:10]}"
        forced = os.environ.get("MINI_TRACER_MODE", "").strip().lower()
        self.live = SENTRY_SDK_AVAILABLE and _env_present("SENTRY_DSN") and forced != "local"
        self.jsonl_path = Path(jsonl_path) if jsonl_path else (DEFAULT_JSONL_DIR / f"{self.conversation_id}.jsonl")
        self.spans: List[Dict[str, Any]] = []
        self._stack: List[str] = []

        if self.live:
            self._init_sentry(environment=environment, release=release or f"mini-swe-agent-{MINI_VERSION}")
            _sentry_ai.set_conversation_id(self.conversation_id)

    # -- init -----------------------------------------------------------------
    @classmethod
    def _init_sentry(cls, environment: str, release: str) -> None:
        if cls._sentry_initialized:
            return
        # DSN itself is read by the SDK from the environment; never handled here.
        sentry_sdk.init(
            environment=environment,
            release=release,
            traces_sample_rate=1.0,
        )
        cls._sentry_initialized = True
        logger.info("Tracer LIVE: Sentry SDK initialized (DSN present in env) — spans will be sent to Sentry")

    # -- span emission --------------------------------------------------------
    @contextmanager
    def span(
        self,
        name: str,
        attributes: Optional[Dict[str, Any]] = None,
        ok_exceptions: Tuple[type, ...] = (),
    ) -> Iterator[Any]:
        """
        Context manager emitting one span.

        Live mode wraps sentry_sdk.start_span so children nest under the
        active span automatically. Local mode yields a LocalSpan.
        Every span is mirrored to the JSONL audit file.

        ok_exceptions: exception types that should NOT mark the span as an
        error (e.g. mini-swe-agent's `Submitted` control-flow signal — the
        normal completion path of the harness).
        """
        attrs = dict(attributes or {})
        attrs.setdefault("gen_ai.conversation.id", self.conversation_id)

        parent = self._stack[-1] if self._stack else None
        record: Dict[str, Any] = {
            "name": name,
            "parent": parent,
            "conversation_id": self.conversation_id,
            "run_id": self.run_id,
            "start": time.time(),
            "attributes": attrs,
            "status": "ok",
        }

        result: Any = None
        live_cm = None
        late_attrs: Dict[str, Any] = {}
        if self.live:
            live_cm = sentry_sdk.start_span(name=name, attributes=attrs)
            result = _LiveSpanProxy(live_cm.__enter__(), late_attrs)
        else:
            result = LocalSpan(name, attrs)

        self._stack.append(name)
        try:
            yield result
        except Exception as e:
            if isinstance(e, ok_exceptions):
                # Control-flow signal (normal completion), not an error.
                if self.live:
                    try:
                        result.set_attribute("mini.exception.control", type(e).__name__)
                    except Exception:
                        pass
            else:
                record["status"] = "internal_error"
                record["error.type"] = type(e).__name__
                record["error.message"] = str(e)[:500]
                if self.live:
                    try:
                        result.set_attribute("error.type", type(e).__name__)
                        result.status = "internal_error"
                    except Exception:
                        pass
                else:
                    result.status = "internal_error"
            raise
        finally:
            self._stack.pop()
            record["end"] = time.time()
            record["duration_ms"] = round((record["end"] - record["start"]) * 1000, 3)
            if result is not None:
                # Fold late-set attributes into the record: live mode records through
                # _LiveSpanProxy's sink; local mode via LocalSpan.attributes.
                if late_attrs:
                    attrs.update({k: v for k, v in late_attrs.items() if not k.startswith("__")})
                elif hasattr(result, "attributes"):
                    attrs.update(result.attributes)
            if result is not None and getattr(result, "status", "ok") not in ("ok", None):
                record["status"] = result.status
            self.spans.append(record)
            self._write_jsonl(record)
            if self.live and live_cm is not None:
                try:
                    live_cm.__exit__(None, None, None)
                except Exception:
                    pass

    def _write_jsonl(self, record: Dict[str, Any]) -> None:
        try:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.jsonl_path, "a") as f:
                f.write(json.dumps(record, default=str) + "\n")
        except Exception as e:  # never let audit logging break the run
            logger.warning("jsonl write failed: %s", e)

    # -- helpers --------------------------------------------------------------
    @staticmethod
    def _otel_messages(messages: List[Dict[str, Any]], limit: int = 8000) -> str:
        """Convert chat messages to OTEL GenAI shape: [{role, parts:[{type,content}]}]."""
        converted = []
        for m in messages:
            content = m.get("content")
            if not isinstance(content, str):
                continue
            parts = [{"type": "text", "content": content}]
            converted.append({"role": m.get("role", "user"), "parts": parts})
        return json.dumps(converted, default=str)[:limit]

    @staticmethod
    def _extract_usage_cost(extra: Dict[str, Any]) -> Tuple[int, int, float]:
        """Pull (input_tokens, output_tokens, cost_usd) out of a model message's extra dict."""
        response = extra.get("response") or {}
        usage = response.get("usage") or {}
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        try:
            cost = float(extra.get("cost") or 0.0)
        except Exception:
            cost = 0.0
        return pt, ct, cost


# ── Tracing agent (subclasses the harness; harness code untouched) ──────────
class TracingAgent(DefaultAgent):
    """DefaultAgent with tracing hooks layered via documented subclassing."""

    def __init__(self, model, env, tracer: Optional[Tracer] = None, **kwargs):
        super().__init__(model, env, **kwargs)
        self.tracer = tracer or Tracer()
        self._totals: Optional[Dict[str, Any]] = None
        self._step_count = 0

    # -- run ------------------------------------------------------------------
    def run(self, task: str = "", **kwargs) -> dict:
        main_model = getattr(self.model.config, "model_name", "unknown")
        attrs = {
            "sentry.op": "gen_ai.invoke_agent",
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.request.model": str(main_model),
            "mini.harness.name": AGENT_NAME,
            "mini.harness.version": MINI_VERSION,
            "mini.run.id": self.tracer.run_id,
            "mini.task.preview": (task or "")[:300],
        }
        totals = {
            "model_calls": 0,
            "tool_calls": 0,
            "broken_tool_calls": 0,
            "wasted_tokens": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
        }
        self._totals = totals

        with self.tracer.span(f"invoke_agent {AGENT_NAME}", attrs) as sp:
            try:
                result = super().run(task, **kwargs)
                exit_status = (result or {}).get("exit_status", "")
            except Exception:
                exit_status = "Exception"
                raise
            finally:
                totals["cost_usd"] = round(self.cost, 6)
                if sp is not None:
                    sp.set_attribute("mini.run.model_calls", totals["model_calls"])
                    sp.set_attribute("mini.run.tool_calls", totals["tool_calls"])
                    sp.set_attribute("mini.run.broken_tool_calls", totals["broken_tool_calls"])
                    sp.set_attribute("mini.run.wasted_tokens", totals["wasted_tokens"])
                    sp.set_attribute("mini.run.tokens_in", totals["tokens_in"])
                    sp.set_attribute("mini.run.tokens_out", totals["tokens_out"])
                    sp.set_attribute("mini.run.cost_usd", totals["cost_usd"])
                    sp.set_attribute("mini.run.exit_status", str(exit_status))
                    sp.set_attribute("mini.run.step_count", self._step_count)
                    # engine physics: split the measured child time between model and tools
                    mt = sum(s["duration_ms"] for s in self.tracer.spans
                             if s["run_id"] == self.tracer.run_id and s["name"].startswith("chat"))
                    tt = sum(s["duration_ms"] for s in self.tracer.spans
                             if s["run_id"] == self.tracer.run_id and s["name"].startswith("execute_tool"))
                    sp.set_attribute("mini.run.model_time_ms", round(mt, 1))
                    sp.set_attribute("mini.run.tool_time_ms", round(tt, 1))
                    if mt + tt > 0:
                        sp.set_attribute("mini.run.engine_share_pct", round(mt / (mt + tt) * 100, 1))
                    if mt > 0 and totals["tokens_out"]:
                        sp.set_attribute("mini.run.output_tokens_per_s", round(totals["tokens_out"] / (mt / 1000.0), 2))
                    if totals["model_calls"]:
                        sp.set_attribute("mini.run.avg_model_call_ms", round(mt / totals["model_calls"], 1))
            return result

    # -- step (loop-iteration lens) ----------------------------------------------
    def step(self) -> list:
        """Wrap each loop iteration: gives the trace a third level of depth."""
        self._step_count += 1
        snap = dict(self._totals or {})
        attrs = {
            "sentry.op": "mini.step",
            "mini.step.index": self._step_count,
        }
        with self.tracer.span(f"step {self._step_count}", attrs, ok_exceptions=(Submitted,)) as sp:
            try:
                result = super().step()
            finally:
                # Record the step's deltas even when the iteration ends via a
                # control-flow exception (submit) or a format error.
                if sp is not None and self._totals:
                    t = self._totals
                    for key, attr in (
                        ("model_calls", "mini.step.model_calls"),
                        ("tool_calls", "mini.step.tool_calls"),
                        ("tokens_in", "mini.step.tokens_in"),
                        ("tokens_out", "mini.step.tokens_out"),
                        ("broken_tool_calls", "mini.step.broken_tool_calls"),
                        ("wasted_tokens", "mini.step.wasted_tokens"),
                    ):
                        sp.set_attribute(attr, t.get(key, 0) - snap.get(key, 0))
            return result

    # -- model call -----------------------------------------------------------
    def query(self) -> dict:
        model_name = str(getattr(self.model.config, "model_name", "unknown"))
        provider = model_name.split("/", 1)[0] if "/" in model_name else "unknown"
        attrs = {
            "sentry.op": "gen_ai.chat",
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": model_name,
            "gen_ai.provider.name": provider,
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.input.messages": self.tracer._otel_messages(self.messages),
        }
        with self.tracer.span(f"chat {model_name}", attrs) as sp:
            try:
                message = super().query()
            except FormatError as e:
                # A billed call that produced no usable action: wasted tokens.
                extra = (e.messages[0].get("extra") or {}) if getattr(e, "messages", None) else {}
                pt, ct, cost = self.tracer._extract_usage_cost(extra)
                if self._totals is not None:
                    self._totals["model_calls"] += 1
                    self._totals["wasted_tokens"] += pt + ct
                if sp is not None:
                    sp.set_attribute("mini.step.wasted", True)
                    sp.set_attribute("mini.step.wasted_tokens", pt + ct)
                    sp.set_attribute("gen_ai.usage.input_tokens", pt)
                    sp.set_attribute("gen_ai.usage.output_tokens", ct)
                raise

            extra = message.get("extra") or {}
            pt, ct, cost = self.tracer._extract_usage_cost(extra)
            if self._totals is not None:
                self._totals["model_calls"] += 1
                self._totals["tokens_in"] += pt
                self._totals["tokens_out"] += ct
            if sp is not None:
                response = extra.get("response") or {}
                sp.set_attribute("gen_ai.response.model", str(response.get("model") or model_name))
                sp.set_attribute("gen_ai.usage.input_tokens", pt)
                sp.set_attribute("gen_ai.usage.output_tokens", ct)
                sp.set_attribute("mini.step.cost_usd", round(cost, 6))
                # engine physics: token mix + context size
                usage_details = response.get("usage") if isinstance(response.get("usage"), dict) else {}
                pd = (usage_details or {}).get("prompt_tokens_details") or {}
                cd = (usage_details or {}).get("completion_tokens_details") or {}
                cached = pd.get("cached_tokens") if isinstance(pd, dict) else getattr(pd, "cached_tokens", None)
                reasoning = cd.get("reasoning_tokens") if isinstance(cd, dict) else getattr(cd, "reasoning_tokens", None)
                if cached is not None:
                    sp.set_attribute("mini.step.cached_tokens", int(cached))
                if reasoning is not None:
                    sp.set_attribute("mini.step.reasoning_tokens", int(reasoning))
                sp.set_attribute("mini.step.context_messages", len(self.messages))
                finish = ((response.get("choices") or [{}])[0]).get("finish_reason")
                if finish:
                    sp.set_attribute("gen_ai.response.finish_reasons", json.dumps([finish]))
                # OTEL-shaped assistant output (text + tool calls)
                actions = extra.get("actions") or []
                out_parts = []
                content = message.get("content")
                if isinstance(content, str) and content.strip():
                    out_parts.append({"type": "text", "content": content[:2000]})
                for a in actions:
                    out_parts.append(
                        {
                            "type": "tool_call",
                            "name": "bash",
                            "arguments": json.dumps({"command": a.get("command", "")})[:2000],
                        }
                    )
                sp.set_attribute("gen_ai.output.messages", json.dumps([{"role": "assistant", "parts": out_parts}]))
            return message

    # -- tool execution ---------------------------------------------------------
    def execute_actions(self, message: dict) -> list:
        actions = message.get("extra", {}).get("actions", [])
        outputs = []
        for action in actions:
            command = str(action.get("command", ""))
            attrs = {
                "sentry.op": "gen_ai.execute_tool",
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "bash",
                "gen_ai.tool.type": "function",
                "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.tool.call.arguments": json.dumps({"command": command})[:2000],
            }
            if action.get("tool_call_id"):
                attrs["gen_ai.tool.call.id"] = str(action["tool_call_id"])
            with self.tracer.span("execute_tool bash", attrs, ok_exceptions=(Submitted,)) as sp:
                try:
                    output = self.env.execute(action)
                except Submitted as e:
                    # Normal harness completion path (agent submitted task).
                    if sp is not None:
                        submission = ""
                        if getattr(e, "messages", None):
                            submission = str(e.messages[-1].get("content", ""))[:2000]
                        sp.set_attribute("mini.tool.submitted", True)
                        sp.set_attribute("gen_ai.tool.call.result", submission)
                    raise
                outputs.append(output)
                rc = output.get("returncode")
                broken = bool(output.get("exception_info")) or (isinstance(rc, int) and rc < 0)
                if self._totals is not None:
                    self._totals["tool_calls"] += 1
                    if broken:
                        self._totals["broken_tool_calls"] += 1
                if sp is not None:
                    sp.set_attribute("gen_ai.tool.call.result", str(output.get("output") or "")[:3000])
                    sp.set_attribute("mini.tool.returncode", int(rc) if isinstance(rc, int) else -999)
                    sp.set_attribute("mini.tool.broken", broken)
                    out_text = str(output.get("output") or "")
                    sp.set_attribute("mini.tool.output_bytes", len(out_text.encode("utf-8", errors="replace")))
                    sp.set_attribute("mini.tool.output_lines", out_text.count("\n") + (1 if out_text else 0))
                    if (output.get("extra") or {}).get("injected_error"):
                        sp.set_attribute("mini.tool.injected_error", True)
                    if output.get("exception_info"):
                        sp.set_attribute("mini.tool.exception", str(output["exception_info"])[:500])
                        sp.set_attribute("error.type", "tool_execution_error")
                    if broken and hasattr(sp, "status"):
                        sp.status = "internal_error"
        return self.add_messages(*self.model.format_observation_messages(message, outputs, self.get_template_vars()))


# ── Error-injecting environment (H3/H4 — labelled, documented injection) ────
class ErrorInjectingEnvironment(LocalEnvironment):
    """
    LocalEnvironment that deterministically fails selected tool calls.
    Used to produce BROKEN TOOL CALLS in traces on purpose (H3/H4).
    Every injected failure is labelled with mini.tool.injected_error=true.
    """

    def __init__(self, fail_calls: Optional[List[int]] = None, fail_mode: str = "exception", **kwargs):
        super().__init__(**kwargs)
        self.fail_calls = set(fail_calls or [])
        self.fail_mode = fail_mode
        self._n = 0

    def execute(self, action: dict, cwd: str = "", *, timeout: Optional[int] = None) -> Dict[str, Any]:
        self._n += 1
        if self._n in self.fail_calls:
            if self.fail_mode == "timeout":
                # An execution-level failure, exactly like a hung command.
                out = {
                    "output": "",
                    "returncode": -1,
                    "exception_info": f"Injected tool failure: command timed out after {self.config.timeout}s",
                    "extra": {"exception_type": "TimeoutExpired", "injected_error": True},
                }
                return out
            out = {
                "output": "",
                "returncode": -1,
                "exception_info": "Injected tool failure: broken tool call (simulated execution error)",
                "extra": {"exception_type": "InjectedError", "injected_error": True},
            }
            return out
        return super().execute(action, cwd, timeout=timeout)


# ── Scripted stub model (dry-run without credentials) ────────────────────────
def _register_stub_pricing() -> bool:
    """Register deterministic synthetic pricing for the stub model so the REAL
    litellm cost path runs in dry-runs. Clearly synthetic: 0.5/M input, 1.5/M output."""
    try:
        import litellm

        litellm.register_model(
            {
                "stub/mini-harness": {
                    "input_cost_per_token": 5e-7,
                    "output_cost_per_token": 1.5e-6,
                    "max_input_tokens": 131072,
                    "max_output_tokens": 131072,
                    # litellm requires a provider it recognizes for the cost lookup path;
                    # the span provider attribute stays "stub" (honest label).
                    "litellm_provider": "openai",
                    "mode": "chat",
                }
            }
        )
        return True
    except Exception as e:
        logger.warning("stub pricing registration failed (%s); cost will be 0.0", e)
        return False


class ScriptedStubModel(LitellmModel):
    """
    Replays a scripted sequence of model responses through the REAL LitellmModel
    code path (tool-call parsing, cost calc, observation formatting). No network.
    Each spec: {"text": str, "command": str|None, "tool_name": str|None,
                "arguments": dict|None, "tokens": (prompt, completion)}
    """

    def __init__(self, script: List[Dict[str, Any]], **kwargs):
        _register_stub_pricing()
        super().__init__(model_name="stub/mini-harness", **kwargs)
        self._script = list(script)
        self._i = 0

    def _query(self, messages: List[Dict[str, str]], **kwargs):  # type: ignore[override]
        from litellm.types.utils import (
            ChatCompletionMessageToolCall,
            Choices,
            Function,
            Message,
            ModelResponse,
            Usage,
        )

        spec = self._script[min(self._i, len(self._script) - 1)] if self._script else {}
        self._i += 1
        pt, ct = spec.get("tokens", (120, 40))

        tool_calls = None
        command = spec.get("command")
        if command:
            tool_calls = [
                ChatCompletionMessageToolCall(
                    id=f"call_{self._i}",
                    type="function",
                    function=Function(name="bash", arguments=json.dumps({"command": command})),
                )
            ]
        elif spec.get("tool_name"):
            tool_calls = [
                ChatCompletionMessageToolCall(
                    id=f"call_{self._i}",
                    type="function",
                    function=Function(
                        name=spec["tool_name"],
                        arguments=json.dumps(spec.get("arguments") or {}),
                    ),
                )
            ]

        return ModelResponse(
            id=f"stub-{self._i}",
            model=self.config.model_name,
            choices=[
                Choices(
                    index=0,
                    message=Message(
                        content=spec.get("text", "THOUGHT: (stub) proceeding."),
                        role="assistant",
                        tool_calls=tool_calls,
                    ),
                    finish_reason="tool_calls" if tool_calls else "stop",
                )
            ],
            usage=Usage(prompt_tokens=pt, completion_tokens=ct, total_tokens=pt + ct),
        )

    def get_template_vars(self, **kwargs) -> Dict[str, Any]:
        vars_ = super().get_template_vars(**kwargs)
        return vars_


# ── Summary ──────────────────────────────────────────────────────────────────
def summarize_run(tracer: Tracer, totals: Optional[Dict[str, Any]] = None) -> str:
    """Human-readable run summary (span counts + aggregate metrics)."""
    by_name: Dict[str, int] = {}
    for s in tracer.spans:
        base = s["name"].split(" ", 1)[0]
        by_name[base] = by_name.get(base, 0) + 1
    lines = [
        f"conversation_id : {tracer.conversation_id}",
        f"run_id          : {tracer.run_id}",
        f"mode            : {'LIVE (to Sentry)' if tracer.live else 'LOCAL-ONLY (nothing sent)'}",
        f"spans           : {len(tracer.spans)} total  {by_name}",
        f"jsonl           : {tracer.jsonl_path}",
    ]
    if totals:
        lines += [
            f"tokens_in/out   : {totals.get('tokens_in')} / {totals.get('tokens_out')}",
            f"cost_usd (est.) : {totals.get('cost_usd')}",
            f"broken tools    : {totals.get('broken_tool_calls')}",
            f"wasted tokens   : {totals.get('wasted_tokens')}",
        ]
    return "\n".join(lines)
