"""Run one bounded reflection pass for one claimed set of graph stimuli."""

import asyncio
import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, Protocol

from nora.agent.dreamer import AdaptorBudget, as_strands_tools
from nora.agent.pass_tools import PassToolRecorder
from nora.agent.surface import deferred_surface
from nora.app.cognition_agent_runner import CognitionAgentRunner
from nora.domain.blocks import BlockDeclaration, ContextBlock, assemble
from nora.domain.graph_stimuli import GraphStimulus, wake_kind
from nora.domain.lineage import room_key
from nora.domain.managed import AccessUnreadError
from nora.domain.stimuli import LIMIT_STOP_REASONS
from nora.instructions.dreamer import DreamerInstructions
from nora.language.catalogue_render import render_tool_catalogue
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    AssembledPass,
    PassContext,
    PassName,
    PassScope,
    ReadingRoom,
    WakeClaim,
    WakeClosed,
    WakeFailed,
    WakeFailure,
    WakeInput,
    WakeOutcome,
    act_pass,
    note_pass_end,
    seed_pass_shown,
    settle_pass,
    wake_lane,
)
from nora.obs.tracing import current_trace_id

log = logging.getLogger(__name__)

#: What naming the things in what came in may take of a wake. The rest waits until it comes again.
NAMING_SECONDS, NAMING_REQUESTS = 30.0, 3

# Read in this order: who is here and what is known of them, what she already holds,
# what changed and what it connects to, then what she can use.
_BLOCKS: tuple[BlockDeclaration, ...] = (
    BlockDeclaration("clock", 0, "Use this local time when reading evidence."),
    BlockDeclaration("presence", 1, "See your current connections."),
    BlockDeclaration("rooms", 2, "Know what each room is for."),
    BlockDeclaration("members", 3, "Identify the people in each room."),
    BlockDeclaration("outcomes_and_corrections", 7, "Check what happened after you acted."),
    BlockDeclaration("changes", 8, "Consider new records and affected intentions."),
    BlockDeclaration("transcript", 9, "Read each room's recent conversation."),
    BlockDeclaration("documents", 11, "Find documents available in each room."),
    BlockDeclaration("what_you_can_read", 12, "Check which conversations you can read."),
    BlockDeclaration("tool_catalogue", 13, "Choose from the offered tools."),
)
# The assembler's own blocks take the places left free above.
_ORDER = {block.name: block.order for block in _BLOCKS} | {
    "profiles": 4, "open_matters": 5, "intentions_and_situations": 5, "lessons": 6,
    "connected_records": 10,
}


def _access_unread(exc: BaseException) -> bool:
    """Whether every cause is access that could not be read; the floor's reads run in groups."""
    if isinstance(exc, BaseExceptionGroup):
        return all(_access_unread(inner) for inner in exc.exceptions)
    return isinstance(exc, AccessUnreadError)


def _not_shown(
    claimed: WakeClaim, assembled: AssembledPass,
) -> tuple[tuple[GraphStimulus, ...], tuple[GraphStimulus, ...]]:
    """The claimed stimuli the agenda lacks: those to give back, and those outside the scope."""
    unreadable = assembled.unreadable_stimuli
    left_out = tuple(s for s in claimed.stimuli
                     if s not in assembled.agenda_stimuli and s not in unreadable)
    for stimuli, fate in ((left_out, "left out"), (unreadable, "closed as outside its scope")):
        if stimuli:
            log.warning("Wake agenda %s %d of %d claimed stimuli (%s; read %s)",
                        fate, len(stimuli), len(claimed.stimuli),
                        ", ".join(sorted(f"{s.source}:{s.kind}" for s in stimuli)),
                        assembled.status)
    return left_out, unreadable


class WakeAssembler(Protocol):
    async def assemble(
        self, pass_name: PassName, data: WakeInput, floor: Sequence[ContextBlock],
        scope: PassScope, now: datetime,
    ) -> AssembledPass: ...


class WakeRooms(Protocol):
    async def scope(self, claim: WakeClaim) -> tuple[PassScope, bool]: ...

    async def floor(
        self, claim: WakeClaim, scope: PassScope, now: datetime,
    ) -> tuple[Sequence[ContextBlock], frozenset[str]]: ...


class WakeSurface(Protocol):
    def bind(
        self, scope: PassScope, now: datetime, room_busy: Callable[[], None],
    ) -> Sequence[Any]: ...


class WakeLookupTools(Protocol):
    async def bind(self, scope: PassScope, now: datetime) -> Sequence[Any]: ...

    async def proactive_summary(self, scope: PassScope, now: datetime) -> str: ...


class NamesThings(Protocol):
    async def name(
        self, context: PassContext, room: ReadingRoom, came_in: Sequence[str], *, now: datetime,
        most: int, seconds: float,
    ) -> None: ...


class WakePassRunner:
    def __init__(
        self, *, rooms: WakeRooms, assembler: WakeAssembler, surface: WakeSurface,
        agent: CognitionAgentRunner, instructions: DreamerInstructions, budget: AdaptorBudget,
        model: str, revisions: Callable[[], Mapping[str, str | None]],
        clock: Callable[[], datetime] | None = None,
        lookups: WakeLookupTools | None = None, replaying: bool = False,
        acts: ActEnvelope | None = None, naming: NamesThings | None = None,
    ) -> None:
        self._naming = naming
        self._rooms = rooms
        self._assembler = assembler
        self._surface = surface
        self._agent = agent
        self._instructions = instructions
        self._budget = budget
        self._model = model
        self._revisions = revisions
        self._clock = clock
        self._lookups = lookups
        self._replaying = replaying  # a replay clock: the store holds rows after it
        self._acts = acts  # records what the pass did outside the graph, for its deed

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        try:
            return await self._run(claimed)
        except TimeoutError:
            return WakeFailed("timeout")
        except Exception as exc:
            if _access_unread(exc):
                log.warning("Wake ended because access could not be read", exc_info=exc)
                return WakeFailed("access_unread")
            log.exception("Wake agent failed")
            return WakeFailed("error")

    async def _run(self, claimed: WakeClaim) -> WakeOutcome:
        now = claimed.claimed
        if self._clock is not None:
            now = now.astimezone(self._clock().tzinfo)
        scope, direct = await self._rooms.scope(claimed)
        instruction = self._instructions.for_objective("wake")
        revs = self._revisions()
        reading = scope.room
        room = None if reading.whole_unit else room_key(reading.platform, reading.conversation_id)
        context = PassContext(
            scope.unit, room, direct, "wake", "reflection", claimed.pass_id,
            current_trace_id() or "", self._model, revs.get("rev_code") or "",
            instruction.sha256, revs.get("rev_skill") or "", revs.get("rev_config") or "",
            revs.get("rev_identity") or "", revs.get("rev_policy") or "",
            ceiling=now if self._replaying else None,
        )
        if self._naming is not None:
            # Before it reads, so that it can walk from what came in to where else a thing is named.
            await self._naming.name(
                context, reading, [id_ for one in claimed.stimuli
                                   for id_ in (one.graph_id, *one.item_refs)],
                now=now, most=NAMING_REQUESTS, seconds=NAMING_SECONDS)
        authority = ActAuthority(context.unit, room=context.room, pass_context=context)
        busy = False

        def room_busy() -> None:
            nonlocal busy
            busy = True

        with act_pass(authority, self._acts) as active:
            try:
                room_blocks, transcript_claims = await self._rooms.floor(claimed, scope, now)
                room_inputs = {block.name: block for block in room_blocks}
                floor = tuple(
                    room_inputs[spec.name] for spec in _BLOCKS if spec.name in room_inputs
                )
                assembled = await self._assembler.assemble(
                    "wake", WakeInput(claimed.stimuli, transcript_claims), floor, scope, now,
                )
                failed: WakeFailure = "access_unread" if assembled.access_unread else "error"
                if assembled.status == "unavailable":
                    log.warning("Wake context unavailable: %s", assembled.cause)
                    return _failed(failed)
                left_out, unreadable = _not_shown(claimed, assembled)
                if not assembled.agenda_stimuli:
                    return _failed(failed) if not unreadable else WakeClosed(
                        left_out=left_out, unreadable=unreadable,
                        access_unread=assembled.access_unread)
                active.woken_by = Counter(map(wake_kind, assembled.agenda_stimuli))
                seed_pass_shown(assembled.shown)
                tools = as_strands_tools(self._surface.bind(scope, now, room_busy))
                lookups = await self._lookups.bind(scope, now) if self._lookups is not None else ()
                surface = deferred_surface(
                    (*tools, *lookups), resident=(tool.tool_name for tool in tools),
                    hooks=(PassToolRecorder(),),
                )
                proactive = (
                    await self._lookups.proactive_summary(scope, now)
                    if self._lookups is not None and not self._replaying else ""
                )
                catalogue = "\n\n".join(filter(None, (surface.catalogue, proactive)))
                blocks = (*assembled.blocks, render_tool_catalogue(catalogue))
                deadline = asyncio.timeout(self._budget.timeout_seconds)
                try:
                    async with deadline:
                        result = await self._agent.run(
                            system_prompt=instruction.text,
                            prompt=assemble(tuple(
                                replace(block, order=_ORDER[block.name]) for block in blocks
                            )),
                            tools=surface, budget=self._budget,
                            trace_attributes={
                                "wake.unit": scope.unit, "wake.pass_id": context.pass_id,
                                "wake.lane": wake_lane(scope.unit),
                            },
                        )
                        if not busy and result.stop_reason == "end_turn":
                            writes = active.wake_writes
                            if writes is not None and await writes.confirmed():
                                return WakeClosed(observed=assembled.observed, left_out=left_out,
                                                  unreadable=unreadable,
                                                  access_unread=assembled.access_unread)
                            return _failed("error")
                except TimeoutError:
                    if busy:
                        return _failed("room_busy")
                    return _failed("bound" if deadline.expired() else "timeout")
                except Exception:
                    if busy:
                        return _failed("room_busy")
                    raise
                if busy:
                    return _failed("room_busy")
                return _failed("bound" if result.stop_reason in LIMIT_STOP_REASONS else "error")
            finally:
                await settle_pass()


def _failed(reason: WakeFailure) -> WakeFailed:
    note_pass_end(reason)
    return WakeFailed(reason)
