"""Stage: invoke — one bounded LLM invocation attempt (R-5, R-8)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Callable
from typing import Any, Protocol

from nora.domain.errors import PartialReplyError
from nora.domain.models import TagContext
from nora.domain.tag_trace import TagTrace
from nora.domain.turn_deadline import turn_deadline
from nora.domain.turn_record import TurnCapture, capture_turn
from nora.obs.tracing import trace_attributes as build_trace_attributes

log = logging.getLogger("nora.engagement.invoke")


class AgentRunner(Protocol):
    """The narrow shape this stage needs: build one agent and run one turn."""

    async def invoke(
        self,
        *,
        doctrine: Any,
        tools: list[Any],
        pre_fill: list[dict[str, Any]],
        guard: Any,
        tool_call_log: Any = None,
        reasoning_watch: Any = None,
        tool_hooks: tuple[Any, ...] = (),
        tag_message: str,
        limits: dict[str, Any],
        ctx: TagContext,
        trace_attributes: dict[str, Any],
        follow_up: Callable[[str], str | None] | None = None,
        force_send_reply: bool = False,
    ) -> tuple[str | None, str, TagTrace]: ...


def _blank_trace(*, ctx: TagContext, outcome: str) -> TagTrace:
    """A trace for a tag whose invocation never returned — no `agent` survived
    to extract from. `transcript` is still real: it comes from `ctx`,
    not from the dead invocation."""
    return TagTrace(
        tag_id=ctx.tag_id, conversation_id=ctx.message.conversation_id,
        messages=(), transcript=ctx.transcript, outcome=outcome,
        created_at=int(time.time() * 1000),
    )


async def run(
    *,
    runner: AgentRunner,
    doctrine: Any,
    tools: list[Any],
    pre_fill: list[dict[str, Any]],
    guard: Any,
    tool_call_log: Any = None,
    reasoning_watch: Any = None,
    tool_hooks: tuple[Any, ...] = (),
    tag_message: str,
    limits: dict[str, Any],
    ctx: TagContext,
    timeout_seconds: float,
    metrics: Any,
    audience: str,
    follow_up: Callable[[str], str | None] | None = None,
    force_send_reply: bool = False,
) -> tuple[bool, float, str | None, str, TagTrace]:
    """Return `(ok, elapsed, stop_reason, final_text, trace)`."""
    started = time.perf_counter()
    ok = True
    stop_reason: str | None = None
    # The model's FINAL prose, when it ended a turn without calling the tool.
    # Empty on every healthy turn, because a turn that called `send_reply` has
    # said what it had to say through the tool. See `pipeline`'s recovery.
    final_text = ""
    trace: TagTrace
    captured = TurnCapture()
    try:
        # The SAME number `wait_for` enforces, published to every tool the turn
        # runs (the vision describer reads how much of it is left).
        with turn_deadline(timeout_seconds), capture_turn() as captured:
            stop_reason, final_text, trace = await asyncio.wait_for(
                runner.invoke(
                    doctrine=doctrine, tools=tools, pre_fill=pre_fill, guard=guard,
                    tool_call_log=tool_call_log, reasoning_watch=reasoning_watch,
                    tool_hooks=tool_hooks, tag_message=tag_message, limits=limits,
                    ctx=ctx,
                    trace_attributes=build_trace_attributes(ctx, doctrine),
                    follow_up=follow_up, force_send_reply=force_send_reply,
                ),
                timeout=timeout_seconds,
            )
        # The runner has no access to the assembled transcript window (only
        # to `agent`), so it always hands back `transcript=()` — filled in
        # here, the one place that holds both the trace and `ctx`.
        trace = dataclasses.replace(trace, transcript=ctx.transcript)
    except TimeoutError:
        log.error("invocation_timeout (tag=%s)", ctx.tag_id)
        metrics.inc(
            "nora_silent_failures_total", reason="invocation_timeout",
            platform=ctx.message.platform, audience=audience,
        )
        ok = False
        trace = _blank_trace(ctx=ctx, outcome="timeout")
    except PartialReplyError as exc:
        # The model was cut off at `max_tokens` AFTER writing real prose
        # (`nora.agent.factory.invoke` catches Strands' exception and carries
        # the words up as this). NOT a silent failure: the words are
        # recoverable and the pipeline delivers them. `stop_reason` is set to
        # "max_tokens" so the pipeline can distinguish this from a generic
        # `llm_error` — the same reason R-23 threads stop reasons at all.
        log.warning(
            "max_tokens with partial reply (tag=%s, %d chars)",
            ctx.tag_id, len(exc.partial_text),
        )
        ok = False
        stop_reason = "max_tokens"
        final_text = exc.partial_text
        trace = _blank_trace(ctx=ctx, outcome="llm_error")
    except Exception:
        log.exception("llm_error (tag=%s); staying silent", ctx.tag_id)
        metrics.inc(
            "nora_silent_failures_total", reason="llm_error",
            platform=ctx.message.platform, audience=audience,
        )
        ok = False
        trace = _blank_trace(ctx=ctx, outcome="llm_error")
    finally:
        elapsed = time.perf_counter() - started
        metrics.observe("nora_llm_latency_seconds", elapsed, audience=audience)
    # Flush after cleanup so completed turns record the strip; `flush` bounds
    # its write and tolerates cancellation, errors, and single-turn runs.
    if reasoning_watch is not None:
        await reasoning_watch.flush()
    if stop_reason is not None:
        # Every completed invocation, not just the ones that ran out of
        # budget: a series that only ever carries `limit_*` cannot say what
        # fraction of turns are being cut off, and `end_turn` being the
        # overwhelming majority is the thing that makes a `limit_*` legible.
        metrics.inc("nora_llm_stop_reason_total", reason=stop_reason, audience=audience)
    if captured.trace is not None:
        trace = dataclasses.replace(
            captured.trace, outcome=trace.outcome, transcript=ctx.transcript,
        )
    return ok, elapsed, stop_reason, final_text, trace
