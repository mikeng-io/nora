"""Reuse a single elapsed reading so overhead calculations agree. Preserve stop reasons because a
limit can return normally. Keep the real transcript on failure even without a completed model
trace."""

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
        force_reply_send: bool = False,
    ) -> tuple[str | None, str, TagTrace]: ...


def _blank_trace(*, ctx: TagContext, outcome: str) -> TagTrace:
    """Keep the real transcript when invocation fails before an agent trace exists."""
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
    force_reply_send: bool = False,
) -> tuple[bool, float, str | None, str, TagTrace]:
    """A failed invocation has no stop reason and must never proceed to delivery. Otherwise
    distinguish a cap from voluntary silence. Require audience because an empty label disappears
    from tag metrics."""
    started = time.perf_counter()
    ok = True
    stop_reason: str | None = None
    # The model's FINAL prose, when it ended a turn without calling the tool.
    # Empty on every healthy turn, because a turn that called `reply_send` has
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
                    follow_up=follow_up, force_reply_send=force_reply_send,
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
        # Preserve authored partial prose when the SDK raises at the token limit.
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
    # Record after cleanup so timeouts and failures retain work already performed. Not inside the
    # finally: an await there on a cancelled task re-raises, so a cancelled turn writes nothing.
    if reasoning_watch is not None:
        await reasoning_watch.flush()
    if stop_reason is not None:
        # Count all completions to supply the denominator for budget stops.
        metrics.inc("nora_llm_stop_reason_total", reason=stop_reason, audience=audience)
    if captured.trace is not None:
        trace = dataclasses.replace(
            captured.trace, outcome=trace.outcome, transcript=ctx.transcript,
        )
    return ok, elapsed, stop_reason, final_text, trace
