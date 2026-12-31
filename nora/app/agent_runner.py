"""Run production turns through the engagement interface. Build a model per tag because tool choice
changes within a turn."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Callable
from typing import Any

from nora.agent import factory
from nora.agent.egress import holds_nothing_barred
from nora.agent.finished_answer import send_finished_answer
from nora.agent.guards import ReplyGuard
from nora.agent.model_watch import ModelWatch
from nora.agent.skill_tool import offered_tool_names
from nora.agent.tag_trace_extract import extract_tag_trace
from nora.agent.turn_recording import TurnRecording
from nora.doctrine.loader import Doctrine
from nora.domain.learned_skills import SkillScope
from nora.domain.lineage import LiveRoom
from nora.domain.model_answers import ModelAnswers
from nora.domain.models import TagContext
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace
from nora.domain.turn_deadline import seconds_left
from nora.domain.turn_record import retain_exchange
from nora.memory import record_interrupted_pass_tools, record_pass_expression
from nora.obs.metrics import Metrics
from nora.obs.tracing import annotate
from nora.skills.catalogue import SkillCatalogueSource

log = logging.getLogger(__name__)

# The default cap on how many characters of `agent.messages` a `TagTrace`
# captures (`nora.agent.tag_trace_extract.cap_messages`'s `max_chars`).
DEFAULT_MAX_TRACE_CHARS = 10_000

# Give recovery its own deadline because the main loop has already spent its budget.
DEFAULT_DRAFT_TIMEOUT_SECONDS = 45.0
# One cycle prevents the recovery draft from entering another loop.
DEFAULT_DRAFT_LIMITS: dict[str, int] = {
    "turns": 1, "output_tokens": 4_000, "total_tokens": 1_100_000,
}

# What a send made by code needs, and what it must leave of the turn's time: the end of the turn
# would take the words with it, while a call ended before that leaves them to recovery.
SEND_SECONDS = 5.0

# Keep these cap reasons aligned with engagement delivery without importing across layers.
_BUDGET_STOP_REASONS = frozenset({
    "limit_turns", "limit_total_tokens", "limit_output_tokens",
})


def _stop_reason_of(result: Any) -> str | None:
    # `isinstance`, not a cast: `factory` results are typed `Any` to keep
    # `strands` out of this module, and a non-string is not a stop reason.
    reason = getattr(result, "stop_reason", None)
    return reason if isinstance(reason, str) else None


def _ended(result: Any, guard: ReplyGuard) -> tuple[str | None, str]:
    """How the loop stopped, and its prose; where the guard gave up, as at the limit of calls."""
    if guard.gave_up:
        return "limit_turns", ""
    return _stop_reason_of(result), factory.final_text(result)


async def _record_pass_output(messages: object, tag_id: str) -> None:
    try:
        await record_interrupted_pass_tools()
    except Exception:
        log.exception("engagement interrupted tool write failed (tag=%s)", tag_id)
    try:
        await record_pass_expression(messages, clean=holds_nothing_barred)
    except Exception:
        log.exception("engagement expression write failed (tag=%s)", tag_id)


def skill_scope(ctx: TagContext) -> SkillScope | None:
    """The pass's unit and room, or None when admission found no unit: authored skills only."""
    unit = ctx.message.admitted_unit
    if not unit:
        return None
    alone = ctx.message.conversation_type == "dm" and ctx.tagger is not None
    return SkillScope(
        unit=unit, platform=ctx.message.platform, conversation_id=ctx.message.conversation_id,
        live=LiveRoom(frozenset({ctx.tagger.person_id})) if alone and ctx.tagger else None,
    )


class LiveAgentRunner:
    """Satisfies `nora.engagement.stages.invoke.AgentRunner`."""

    def __init__(
        self, *, models: Any, retry: factory.RetryPolicy,
        skills: SkillCatalogueSource | None = None,
        agent_name: str = factory.DEFAULT_AGENT_NAME,
        max_trace_chars: int = DEFAULT_MAX_TRACE_CHARS,
        metrics: Metrics | None = None,
        draft_timeout_seconds: float = DEFAULT_DRAFT_TIMEOUT_SECONDS,
        answers: ModelAnswers | None = None,
    ) -> None:
        self._models = models
        # Told whether the model answers; one of its own for a runner that nobody asks.
        self._answers = answers or ModelAnswers()
        # The agent's machine name (cfg.agent.name) — its Strands agent_id and
        # Langfuse trace span. Held per-runner so a cloned agent traces under its
        # own name.
        self._agent_name = agent_name
        # Resolved once, from the tier's invocation timeout, and reused for
        # every tag — the numbers are immutable, the strategy built from them
        # is not (see `factory.RetryPolicy`).
        self._retry = retry
        # None keeps on-demand skills disabled for offline and evaluation runners.
        self._skills = skills
        # `TagTrace` extraction — cap and metrics sink for
        # `nora.agent.tag_trace_extract.extract_tag_trace`.
        self._max_trace_chars = max_trace_chars
        # Use the shared production registry so truncation counters reach the metrics endpoint. Fall
        # back to a private registry only when none is supplied.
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
        answer_owed: bool = False,
    ) -> tuple[str | None, str, TagTrace]:
        """Allow one continuation only after end_turn. Reuse the agent, trace, guard and remaining
        limits to prevent regranting budgets. Return the final stop reason and trace."""
        asked = ctx.message  # the same when its turn is tried again
        recording, watch = TurnRecording(), ModelWatch(self._answers, (
            asked.platform, asked.conversation_id, asked.sender_id, asked.timestamp,
            asked.message_id))
        started_at = int(time.time() * 1000)
        skills = None
        if self._skills is not None:
            skills = await self._skills.for_pass(
                offered=offered_tool_names(tools, tool_hooks), scope=skill_scope(ctx),
            )
        agent = factory.create_agent(
            # ONE MODEL PER TAG. See this module's docstring: `tool_choice` is
            # per-turn state and two tags overlap.
            model=self._models.create(),
            system_prompt=doctrine.text,
            tools=tools,
            pre_fill=pre_fill,
            guard=guard,
            tool_call_log=tool_call_log,
            # Pass the watch opaquely because the app cannot import Strands. None disables it
            # offline.
            reasoning_watch=reasoning_watch,
            # Forward surface hooks without importing their SDK types.
            tool_hooks=(*tool_hooks, recording, watch),
            trace_attributes=trace_attributes,
            retry=self._retry,
            skills=skills,
            agent_name=self._agent_name,
        )
        baseline = len(agent.messages)
        try:
            result = await factory.invoke(agent, tag_message, invocation_state={}, limits=limits)
            stop_reason, text = _ended(result, guard)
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
                    stop_reason, text = _ended(result, guard)
            if answer_owed and not followed_up and stop_reason == "end_turn":
                text = await self._send_owed_answer(agent, guard, ctx.message.platform, text)
            # Recover a draft only when a loop cap interrupted the work without leaving prose.
            drafted = False
            if (not followed_up and stop_reason in _BUDGET_STOP_REASONS and not text.strip()
                    and not guard.words_unsent):
                guard.loop_ended()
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
        except BaseException as exc:
            if guard.answer_still_owed:
                watch.unanswered(exc)
            raise
        finally:
            await _record_pass_output(agent.messages[baseline:], ctx.tag_id)
            trace = extract_tag_trace(
                agent, baseline=baseline, tag_id=ctx.tag_id,
                conversation_id=ctx.message.conversation_id, transcript=(),
                outcome=TOOL_DELIVERY_OUTCOME, max_chars=self._max_trace_chars,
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

    async def _send_owed_answer(
        self, agent: Any, guard: ReplyGuard, platform: str, text: str,
    ) -> str:
        """Send the answer she finished; return the text that recovery may still deliver."""
        left = seconds_left()
        limit = None if left is None else left - SEND_SECONDS
        if (not text.strip() or guard.cancelled_model_call or not guard.answer_still_owed
                or guard.words_unsent or guard.send_in_doubt
                or (limit is not None and limit < SEND_SECONDS)):
            return text
        try:
            status = await asyncio.wait_for(send_finished_answer(agent, text), limit)
        except Exception as exc:  # noqa: BLE001 — with TimeoutError; her words must outlive it
            log.warning("a finished answer was not sent by code (%s)", type(exc).__name__)
            status = None
        owed = guard.answer_still_owed
        self._metrics.inc(
            "nora_finished_answers_total", platform=platform,
            outcome="in_doubt" if guard.send_in_doubt else "not_sent" if owed else "sent",
        )
        annotate(**{"nora.message_send_made_by_code": True})
        # Only these judged the words or were a person's stop: recovery gets them otherwise.
        return "" if owed and status in ("refused", "held_for_review") else text
