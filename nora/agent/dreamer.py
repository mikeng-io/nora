"""Bounded model invocation and scoped read tools for Cognition, Wake and Review."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ..domain.models import TranscriptRow
from ..domain.ports import (
    RosterSource,
)
from ..domain.reasoning_strip import dreamer_path
from ..domain.turn_deadline import turn_deadline
from ..infra.social.policy import LiveReadBudget
from ..obs.metrics import Metrics
from . import factory
from .dream_guard import DreamGuard
from .home_room import HomeRoom as HomeRoom
from .ports import ToolSpec, adapt
from .reasoning_strip import ReasoningStripWatch
from .registry import ToolRegistry
from .tag_trace_extract import extract_tag_trace
from .turn_recording import TurnRecording

log = logging.getLogger("nora.dreamer")

MAX_TOOL_RESULT_CHARS = 8000
_TOOL_RESULT_CAPS: Mapping[str, int] = {
    "web_fetch": MAX_TOOL_RESULT_CHARS,
    "web_search": MAX_TOOL_RESULT_CHARS,
}

#: The same table under a public name, for the wake and review guards: one table,
#: never a second copy.
TOOL_RESULT_CAPS: Mapping[str, int] = _TOOL_RESULT_CAPS

@dataclass(frozen=True)
class AdaptorBudget:
    """The model loop's token, turn and wall-clock limits."""

    turns: int
    total_tokens: int
    output_tokens: int
    timeout_seconds: float


@dataclass(frozen=True)
class AgentRunResult:
    """Model stop reason, reported usage and trace evidence from one invocation."""

    stop_reason: str | None = None
    total_tokens: int | None = None
    messages: tuple[dict[str, Any], ...] = ()
    requirements: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AdaptorGrant:
    """Permission to bind read tools to the agenda room, and the private acts named here."""

    home_room: bool = False
    acts: frozenset[str] = frozenset()
    social_budget: LiveReadBudget | None = None


class DreamToolSource(Protocol):
    """Build read-only tools against the scope of the session."""

    def read_only(self) -> frozenset[str]: ...

    def build(
        self, *, key: str, names: frozenset[str],
        adaptor: str = "", grant: AdaptorGrant | None = None,
        on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
        clock: Callable[[], datetime] | None = None,
        conversation_type: str | None = None,
    ) -> list[Any]: ...

    async def proactive_room_tools(
        self, *, platform: str, conversation_id: str, conversation_type: str,
        proactive: bool, now: datetime,
    ) -> tuple[str, ...]: ...

    async def members_to_follow(self, unit: str) -> tuple[str, ...]: ...

    async def names_in_room(
        self, *, platform: str, conversation_id: str, people: Collection[str],
    ) -> tuple[str, ...]: ...

    def tool_param_names(self) -> Mapping[str, frozenset[str]]: ...


class _ModelSource(Protocol):
    """One model provider per run, for the same reason there is one per tag:
    `tool_choice` is per-invocation state and two runs overlap."""

    def create(self) -> Any: ...


class RegistryToolSource:
    """Bind read-only registry tools to a policy room and its roster."""

    def __init__(
        self, *, registry: ToolRegistry, store: Any, persons: Any,
        metrics: Metrics, ai_peer: str = "nora", access: Any = None,
        scope_rooms: Mapping[str, HomeRoom] | None = None,
        rosters: Mapping[str, RosterSource] | None = None,
        self_ids: Set[str] = frozenset(),
    ) -> None:
        self._registry = registry
        self._store = store
        self._access = access
        self._persons = access.persons_view() if access is not None else persons
        self._metrics = metrics
        self._ai_peer = ai_peer
        self._scope_rooms = scope_rooms if scope_rooms is not None else {}
        # Platform -> roster source, the same map `FirePath` holds: a home
        # room on a platform with no roster answers `available=False`, the
        # honest state, never an empty room.
        self._rosters = dict(rosters or {})
        self._self_ids = self_ids  # the live view, never a copy
        self._home_room_reported: set[tuple[str, str]] = set()

    def read_only(self) -> frozenset[str]:
        return self._registry.read_only_tools()

    def tool_param_names(self) -> Mapping[str, frozenset[str]]:
        return self._registry.tool_param_names()

    def build(
        self, *, key: str, names: frozenset[str],
        adaptor: str = "", grant: AdaptorGrant | None = None,
        on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
        clock: Callable[[], datetime] | None = None,
        conversation_type: str | None = None,
    ) -> list[Any]:
        from .room import Room

        allowance = grant if grant is not None else AdaptorGrant()
        home = self._scope_rooms.get(key) if allowance.home_room else None
        if allowance.home_room and home is None:
            self._metrics.inc("nora_dream_home_room_missing_total", adaptor=adaptor, unit="")
            seen = (adaptor, key)
            if seen not in self._home_room_reported:
                self._home_room_reported.add(seen)
                log.error(
                    "dream adaptor %r is granted a home room but scope %r "
                    "is not a conversation in policy.toml; building without a room",
                    adaptor, key,
                )
        wanted = frozenset(names) & (self.read_only() | allowance.acts)
        if not wanted:
            return []
        if home is not None:
            room = Room(
                platform=home.platform, conversation_id=home.conversation_id,
                roster_source=self._rosters.get(home.platform),
                persons=self._persons, access=self._access,
                # No tagger: the run is owed to nobody. `Room.scope()`'s degraded
                # branch therefore narrows to nothing when the roster cannot be
                # read, and `location_read` answers `unavailable` there.
                self_ids=self._self_ids,
            )
        else:
            room = Room(
                platform="", conversation_id=key, roster_source=None,
                persons=self._persons, access=self._access,
            )
        registry = (
            self._registry if clock is None else self._registry.with_clock(clock)
        )
        resolved_type = (
            conversation_type
            if conversation_type is not None
            else (home.conversation_type if home is not None else "group")
        )
        return registry.surface(
            grant=wanted,
            store=self._store,
            conversation_id=home.conversation_id if home is not None else key,
            conversation_type=resolved_type,
            persons=self._persons,
            deliverer=None,
            metrics=self._metrics,
            room=room,
            location_trusted=home.location_trusted if home is not None else False,
            dream_adaptor=adaptor, social_budget=allowance.social_budget,
            on_rows=on_rows,
        ).tools

    async def proactive_room_tools(
        self, *, platform: str, conversation_id: str, conversation_type: str,
        proactive: bool, now: datetime,
    ) -> tuple[str, ...]:
        """Resolve proactive-only acts for one room from the registry's wiring and permits."""
        return await self._registry.proactive_room_tools(
            platform=platform, conversation_id=conversation_id,
            conversation_type=conversation_type, proactive=proactive, now=now,
        )

    async def members_to_follow(self, unit: str) -> tuple[str, ...]:
        return await self._registry.members_to_follow(unit)

    async def names_in_room(
        self, *, platform: str, conversation_id: str, people: Collection[str],
    ) -> tuple[str, ...]:
        """Of `people`, those a tool in this room resolves, each by a name only theirs."""
        from .room import Room

        view = await Room(
            platform=platform, conversation_id=conversation_id,
            roster_source=self._rosters.get(platform), persons=self._persons,
            access=self._access, self_ids=self._self_ids,
        ).scope()
        return tuple(sorted(
            name for person in view.people if person.person_id in people
            if (name := next((n for n in (person.name, *person.aliases)
                              if view.find(n) == (person,)), None))
        ))


class DreamerRuntime:
    """Runs a session's agent inside its model and wall-clock limits."""

    def __init__(
        self,
        *,
        models: _ModelSource,
        tools: DreamToolSource,
        retry: factory.RetryPolicy,
        metrics: Metrics,
        reasoning_strip_store: Any = None,
    ) -> None:
        self._models = models
        self._tools = tools
        self._retry = retry
        self._metrics = metrics
        self._reasoning_strip_store = reasoning_strip_store

    async def run_agent(
        self, *, system_prompt: str, prompt: str,
        tools: Sequence[Any] = (), strands_tools: Sequence[Any] = (),
        budget: AdaptorBudget, guard: DreamGuard | None = None,
        trace_attributes: Mapping[str, str] | None = None,
        agent_name: str = "session", spend: Any = None,
        max_trace_chars: int = 10_000,
        tool_hooks: Sequence[Any] = (),
    ) -> AgentRunResult:
        """Record spend, messages and requirements even on cancellation or failure. Unreadable usage
        stays None because a failed session can still cost tokens."""
        # Session budgets bound rounds, tokens and time while membership, arguments and result caps
        # still apply.
        g = guard or DreamGuard(
            adaptor=agent_name,
            budgets=dict.fromkeys(
                (n for t in (*tools, *strands_tools)
                 if (n := str(
                     getattr(t, "tool_name", None) or getattr(t, "__name__", "")
                 ))),
                0,
            ),
            metrics=self._metrics, result_caps=_TOOL_RESULT_CAPS,
            param_names=self._tools.tool_param_names(), per_tool_ceilings=False,
        )
        attributes = dict(trace_attributes or {})
        return await self._invoke_agent(
            system_prompt=system_prompt, prompt=prompt,
            tools=as_strands_tools(tools, strands_tools),
            guard=g, budget=budget,
            trace_attributes=attributes, agent_name=agent_name,
            max_trace_chars=max_trace_chars,
            spend=spend, tool_hooks=tool_hooks,
        )

    async def _invoke_agent(
        self, *, system_prompt: str, prompt: str, tools: list[Any],
        guard: DreamGuard, budget: AdaptorBudget,
        trace_attributes: Mapping[str, str], agent_name: str,
        max_trace_chars: int,
        spend: Any, tool_hooks: Sequence[Any] = (),
    ) -> AgentRunResult:
        """Capture usage and trace on every exit and propagate failures."""
        recording = TurnRecording()
        created: dict[str, Any] = {}
        result: Any = None
        try:
            _agent, _baseline, result = await self._invoke_once(
                system_prompt=system_prompt, prompt=prompt, tools=tools,
                guard=guard, budget=budget, trace_attributes=trace_attributes,
                agent_name=agent_name,
                tool_hooks=(*tool_hooks, recording),
                agent_out=created,
            )
            stop_reason = getattr(result, "stop_reason", None)
            if stop_reason is not None:
                self._metrics.inc(
                    "nora_dream_stop_reason_total",
                    adaptor=agent_name, reason=str(stop_reason),
                )
        finally:
            # Collect synchronously on every exit because cancellation can interrupt awaited cleanup
            # and lose spend.
            agent = created.get("agent")
            baseline = created.get("baseline", 0)
            trace = (
                extract_tag_trace(
                    agent, baseline=baseline,
                    tag_id=str(
                        trace_attributes.get("pass_id")
                        or trace_attributes.get("wake.pass_id")
                        or trace_attributes.get("review.pass_id")
                        or trace_attributes.get("cognition.session_id", ""),
                    ),
                    conversation_id="", transcript=(), outcome="silent",
                    max_chars=max_trace_chars, metrics=self._metrics,
                )
                if agent is not None else None
            )
            requirements = recording.to_json()
            total = (
                _total_tokens(result) if result is not None
                else _usage(_agent_usage(agent)) if agent is not None
                else None
            )
            _fill_spend(
                spend, total,
                () if trace is None else tuple(trace.messages), requirements,
            )
        return AgentRunResult(
            stop_reason=stop_reason, total_tokens=total,
            messages=() if trace is None else tuple(trace.messages),
            requirements=requirements,
        )

    async def _invoke_once(
        self, *, system_prompt: str, prompt: str, tools: list[Any],
        guard: DreamGuard, budget: AdaptorBudget,
        trace_attributes: Mapping[str, str], agent_name: str,
        tool_hooks: Sequence[Any] = (),
        agent_out: dict[str, Any] | None = None,
    ) -> tuple[Any, int, Any]:
        """Invoke under guard and deadline; fill `agent_out` once the agent exists, for finally."""
        watch = ReasoningStripWatch(
            path=dreamer_path(agent_name), store=self._reasoning_strip_store,
            metrics=self._metrics,
        )
        agent = factory.create_dream_agent(
            model=self._models.create(), system_prompt=system_prompt,
            tools=tools, guard=guard, reasoning_watch=watch,
            trace_attributes=dict(trace_attributes), retry=self._retry,
            agent_name=dreamer_path(agent_name), tool_hooks=tuple(tool_hooks),
        )
        baseline = len(getattr(agent, "messages", ()))
        if agent_out is not None:
            agent_out["agent"] = agent
            agent_out["baseline"] = baseline
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget.timeout_seconds
        try:
            with turn_deadline(budget.timeout_seconds):
                # `asyncio.timeout` raises TimeoutError only after the
                # deadline callback fired; an external task.cancel()
                # propagates as CancelledError.
                async with asyncio.timeout_at(deadline):
                    result = await factory.invoke(
                        agent, prompt, invocation_state={},
                        limits=factory.build_limits(
                            output_tokens=budget.output_tokens,
                            turns=budget.turns,
                            total_tokens=budget.total_tokens,
                        ),
                    )
        except BaseException:
            # Flush before cancellation can interrupt an await in cleanup and lose an existing
            # record.
            await watch.flush()
            raise
        await watch.flush()
        return agent, baseline, result


def as_strands_tools(*tool_groups: Sequence[Any]) -> list[Any]:
    """Pass Strands tools through and adapt bare verbs. Keep the first occurrence of each name to
    prevent duplicate registration."""
    out: dict[str, Any] = {}
    for tools in tool_groups:
        for tool in tools:
            name = str(
                getattr(tool, "tool_name", None)
                or getattr(tool, "__name__", "") or ""
            )
            if not name:
                continue
            if hasattr(tool, "tool_spec") and hasattr(tool, "tool_name"):
                # Already a Strands tool (a registry read): through untouched.
                out.setdefault(name, tool)
            elif name not in out:
                out[name] = _as_tool(tool) if callable(tool) else tool
    return list(out.values())


def _fill_spend(
    spend: Any, total: int | None, messages: tuple[Mapping[str, Any], ...],
    requirements: Mapping[str, Any],
) -> None:
    """Fill spend on every exit without importing the app's holder type."""
    if spend is None:
        return
    spend.total = total
    spend.messages = messages
    spend.requirements = requirements


def _agent_usage(agent: Any) -> Any:
    """Read failed-loop usage without masking the original error."""
    try:
        return getattr(
            getattr(agent, "event_loop_metrics", None), "accumulated_usage", None,
        )
    except Exception:
        log.warning("agent usage unread", exc_info=True)
        return None


def _usage(usage: Any) -> int | None:
    """Treat zero as missing usage because a model call cannot be free."""
    total = usage.get("totalTokens") if isinstance(usage, Mapping) else None
    ok = isinstance(total, int) and not isinstance(total, bool) and total > 0
    return total if ok else None


def _total_tokens(result: Any) -> int | None:
    """Read cumulative tokens across all cycles or None if unavailable."""
    return _usage(getattr(getattr(result, "metrics", None), "accumulated_usage", None))


VERB_CALLS = 6


def _as_tool(verb: Callable[..., Any]) -> Any:
    """Derive the write tool's schema from its closure signature and docstring."""
    return adapt(ToolSpec(
        name=verb.__name__, description="", schema={}, call=verb, budget=VERB_CALLS,
    ))
