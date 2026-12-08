"""`LiveAgentRunner` — the real `nora.engagement.stages.invoke.AgentRunner`."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nora.agent import factory, tool_choice
from nora.agent.guards import ReplyGuard
from nora.agent.tag_trace_extract import extract_tag_trace
from nora.agent.turn_recording import TurnRecording
from nora.doctrine.loader import Doctrine
from nora.domain.models import TagContext
from nora.domain.tag_trace import TagTrace
from nora.domain.turn_deadline import seconds_left
from nora.domain.turn_record import retain_exchange
from nora.memory import record_interrupted_pass_tools, record_pass_expression
from nora.obs.metrics import Metrics

log = logging.getLogger(__name__)

# The default cap on how many characters of `agent.messages` a `TagTrace`
# captures (`nora.agent.tag_trace_extract.cap_messages`'s `max_chars`).
DEFAULT_MAX_TRACE_CHARS = 10_000

# How long the budget-exhaustion draft may take, and the budget it runs under.
# ITS OWN timeout, not the tier's: this call happens on a turn that has ALREADY
# spent its whole budget, so inheriting the tier's timeout would let one
# cut-off turn hold a conversation slot for minutes. It is a single completion
# over context already in hand — no tools, no round trips — and expiring costs
# the canned line.
DEFAULT_DRAFT_TIMEOUT_SECONDS = 45.0
# One cycle, and enough output for a real answer. `turns=1` is the load-bearing
# one: it makes the draft structurally incapable of becoming another agent loop
# even if `tool_choice="none"` is ignored by the provider. `total_tokens` only
# has to cover the context being re-read, which is bounded by the cap that just
# bound.
DEFAULT_DRAFT_LIMITS: dict[str, int] = {
    "turns": 1, "output_tokens": 4_000, "total_tokens": 1_100_000,
}

# The unwinding slack a repair must leave inside the turn's `wait_for`: a
# repair allowed the whole remainder cancels the prose it was meant to send.
REPAIR_UNWIND_SECONDS = 5.0

# The caps that mean "cut off mid-work", as opposed to a turn that finished or
# one that died. Duplicated from `nora.engagement.stages.deliver` rather than
# imported: `nora.app` must not import `nora.engagement` (the layering
# `lint-imports` enforces).
_BUDGET_STOP_REASONS = frozenset({
    "limit_turns", "limit_total_tokens", "limit_output_tokens",
})


def _stop_reason_of(result: Any) -> str | None:
    # `isinstance`, not a cast: `factory` results are typed `Any` to keep
    # `strands` out of this module, and a non-string is not a stop reason.
    reason = getattr(result, "stop_reason", None)
    return reason if isinstance(reason, str) else None


_REPLY_REPAIR_INSTRUCTION = (
    "You wrote your answer as prose instead of sending it. Call send_reply now "
    "with that same answer, preserving its wording and meaning. Do not do more work."
)

#: The one `tool_choice` a repair may run under — nothing else counts, not
#: even a pin already installed for a different tool.
_SEND_REPLY_CHOICE = {"type": "function", "function": {"name": "send_reply"}}


async def repair_unsent_reply(
    agent: Any, *, limits: dict[str, Any], timeout_seconds: float,
) -> Any | None:
    """Send an already-written answer through send_reply, within the remaining budget."""
    model = getattr(agent, "model", None)
    if model is None:
        return None
    try:
        previous = dict(model.get_config().get("params") or {})
    except Exception:  # noqa: BLE001 — a config the model will not take is not worth losing the prose over
        return None
    try:
        tool_choice.force(model, "send_reply")
        # A pin may already be installed for a DIFFERENT tool (`force`'s own
        # return only says whether it changed anything): run under exactly the
        # named `send_reply` choice or not at all.
        if (model.get_config().get("params") or {}).get("tool_choice") != _SEND_REPLY_CHOICE:
            return None
        return await asyncio.wait_for(
            agent.invoke_async(
                _REPLY_REPAIR_INSTRUCTION, invocation_state={},
                limits={**limits, "turns": min(2, limits.get("turns", 2))},
            ),
            timeout=timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 — incl. TimeoutError; fail-closed, see docstring
        # Never re-raise into a turn that has authored prose to deliver.
        log.warning("reply repair: repair call failed (%s)", type(exc).__name__)
        return None
    finally:
        try:
            model.update_config(params=previous)
        except Exception:  # noqa: BLE001 — the agent is discarded with this turn anyway
            log.warning("reply repair: could not restore tool_choice")


async def _record_pass_output(messages: object, tag_id: str) -> None:
    try:
        await record_interrupted_pass_tools()
    except Exception:
        log.exception("engagement interrupted tool write failed (tag=%s)", tag_id)
    try:
        await record_pass_expression(messages)
    except Exception:
        log.exception("engagement expression write failed (tag=%s)", tag_id)


class LiveAgentRunner:
    """Satisfies `nora.engagement.stages.invoke.AgentRunner`."""

    def __init__(
        self, *, models: Any, retry: factory.RetryPolicy,
        skills_dir: Path | None = None,
        agent_name: str = factory.DEFAULT_AGENT_NAME,
        max_trace_chars: int = DEFAULT_MAX_TRACE_CHARS,
        metrics: Metrics | None = None,
        draft_timeout_seconds: float = DEFAULT_DRAFT_TIMEOUT_SECONDS,
    ) -> None:
        self._models = models
        # The agent's machine name (cfg.agent.name) — its Strands agent_id and
        # Langfuse trace span. Held per-runner so a cloned agent traces under its
        # own name.
        self._agent_name = agent_name
        # Resolved once, from the tier's invocation timeout, and reused for
        # every tag — the numbers are immutable, the strategy built from them
        # is not (see `factory.RetryPolicy`).
        self._retry = retry
        # The on-demand skill layer (DEC-50). None leaves it INERT — the
        # offline/eval runners never set it. When the composition root wires
        # it, `factory.create_agent` builds one `AgentSkills` plugin per tag
        # over this operator directory. Held as the resolved path so the
        # per-tag construction stays a pure hand-off.
        self._skills_dir = skills_dir
        # `TagTrace` extraction — cap and metrics sink for
        # `nora.agent.tag_trace_extract.extract_tag_trace`.
        self._max_trace_chars = max_trace_chars
        # Falls back to a private registry when the caller has none to share.
        # Every production caller (the composition root) passes the process
        # metrics so `nora_tagtrace_truncations_total` lands where `/metrics`
        # actually reads it; a fallback instance is only ever read by tests
        # and evals that do not assert on that counter.
        self._metrics = metrics if metrics is not None else Metrics()
        # See DEFAULT_DRAFT_TIMEOUT_SECONDS. Injected through __init__ like
        # every other collaborator (no `*_fn` hooks, no `_for_test` params), so
        # a test can drive the timeout without a clock.
        self._draft_timeout_seconds = draft_timeout_seconds

    @property
    def model_id(self) -> str:
        return str(self._models.model_id)

    async def invoke(
        self,
        *,
        doctrine: Doctrine,
        tools: list[Any],
        pre_fill: list[dict[str, Any]],
        guard: ReplyGuard,
        tool_call_log: Any = None,
        reasoning_watch: Any = None,
        tool_hooks: tuple[Any, ...] = (),
        tag_message: str,
        limits: dict[str, Any],
        ctx: TagContext,
        trace_attributes: dict[str, Any],
        follow_up: Callable[[str], str | None] | None = None,
        force_send_reply: bool = False,
    ) -> tuple[str | None, str, TagTrace]:
        """Run the turn and return Strands' `stop_reason` (R-23) plus a `TagTrace` of what
        happened."""
        recording = TurnRecording()
        started_at = int(time.time() * 1000)
        agent = factory.create_agent(
            # ONE MODEL PER TAG. See this module's docstring: `tool_choice` is
            # per-turn state and two tags overlap.
            model=self._models.create(),
            system_prompt=doctrine.text,
            tools=tools,
            pre_fill=pre_fill,
            guard=guard,
            tool_call_log=tool_call_log,
            # Typed `Any` and threaded rather than built here for
            # `tool_call_log`'s reason: this module may not import `strands`,
            # and the watch is a `HookProvider`. `None` is the inert default
            # every offline/eval composition keeps.
            reasoning_watch=reasoning_watch,
            # The tool surface's own hooks (`ToolSurface.hooks` — today the
            # `ShelfLoader` when anything is deferred). Threaded, not built
            # here, for `tool_call_log`'s reason: this module may not import
            # `strands`.
            tool_hooks=(*tool_hooks, recording),
            trace_attributes=trace_attributes,
            retry=self._retry,
            skills_dir=self._skills_dir,
            agent_name=self._agent_name,
        )
        baseline = len(agent.messages)
        try:
            result = await factory.invoke(agent, tag_message, invocation_state={}, limits=limits)
            stop_reason = _stop_reason_of(result)
            text = factory.final_text(result)
            followed_up = False
            # `end_turn` ONLY: the one stop that means she finished on her own. A
            # cap, a guardrail, a stop sequence or an unreadable reason is not a
            # turn she chose to end in prose, and is never continued.
            if follow_up is not None and stop_reason == "end_turn":
                remaining = factory.remaining_limits(agent, limits)
                message = follow_up(text) if remaining is not None else None
                if message:
                    followed_up = True
                    result = await factory.invoke(
                        agent, message, invocation_state={}, limits=remaining or {},
                    )
                    stop_reason = _stop_reason_of(result)
                    text = factory.final_text(result)
            repaired = await self._repair_owed_reply(
                agent, guard, limits, force_send_reply, followed_up, stop_reason, text)
            if repaired is not None:
                result, stop_reason = repaired, _stop_reason_of(repaired)
            # If a budget cap leaves no prose, draft once from the agent's context;
            # the pipeline delivers it as recovered prose. Skip when text exists.
            drafted = False
            if not followed_up and stop_reason in _BUDGET_STOP_REASONS and not text.strip():
                text = await factory.draft_from_exhausted_loop(
                    agent,
                    timeout_seconds=self._draft_timeout_seconds,
                    limits=DEFAULT_DRAFT_LIMITS,
                )
                drafted = bool(text.strip())
                self._metrics.inc(
                    "nora_budget_drafts_total",
                    outcome="drafted" if drafted else "empty",
                    reason=stop_reason,
                )
        finally:
            await _record_pass_output(agent.messages[baseline:], ctx.tag_id)
            trace = extract_tag_trace(
                agent, baseline=baseline, tag_id=ctx.tag_id,
                conversation_id=ctx.message.conversation_id, transcript=(),
                outcome="send_reply", max_chars=self._max_trace_chars,
                metrics=self._metrics,
            )
            trace = dataclasses.replace(
                trace, created_at=int(time.time() * 1000), started_at=started_at,
                platform=ctx.message.platform,
                requirements=recording.to_json(),
            )
            retain_exchange(trace)
        if drafted:
            log.info(
                "drafted a reply from an exhausted loop (tag=%s, reason=%s, %d chars)",
                ctx.tag_id, stop_reason, len(text),
            )
        return (
            stop_reason,
            text,
            trace,
        )

    async def _repair_owed_reply(
        self, agent: Any, guard: ReplyGuard, limits: dict[str, Any],
        force_send_reply: bool, followed_up: bool, stop_reason: str | None,
        text: str,
    ) -> Any | None:
        # A tag turn that ended on authored prose without a send gets one
        # bounded call forcing the named send_reply choice; any refusal
        # leaves the prose for the recovery path.
        if not (
            force_send_reply and not followed_up and stop_reason == "end_turn"
            and text.strip() and not guard.cancelled_model_call
            and guard.answer_still_owed
        ):
            return None
        remaining = factory.remaining_limits(agent, limits)
        left = seconds_left()
        budget = self._draft_timeout_seconds if left is None else min(
            self._draft_timeout_seconds, left - REPAIR_UNWIND_SECONDS)
        if remaining is None or budget <= 0:
            return None
        return await repair_unsent_reply(
            agent, limits=remaining, timeout_seconds=budget)
