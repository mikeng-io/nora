"""Run one bounded reflection pass for one claimed set of graph stimuli."""

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, Protocol

from nora.agent.dreamer import AdaptorBudget, as_strands_tools
from nora.agent.surface import deferred_surface
from nora.app.cognition_agent_runner import CognitionAgentRunner
from nora.domain.blocks import BlockDeclaration, ContextBlock, assemble
from nora.domain.lineage import room_key
from nora.domain.stimuli import LIMIT_STOP_REASONS
from nora.instructions.dreamer import DreamerInstructions
from nora.language.catalogue_render import render_tool_catalogue
from nora.memory import (
    ActAuthority,
    AssembledPass,
    PassContext,
    PassName,
    PassScope,
    WakeClaim,
    WakeClosed,
    WakeFailed,
    WakeInput,
    WakeOutcome,
    act_pass,
    seed_pass_shown,
)
from nora.obs.tracing import current_trace_id

log = logging.getLogger(__name__)

# Read in this order: who is here and what is known of them, what she already holds,
# what changed and what it connects to, then what she can use.
_BLOCKS: tuple[BlockDeclaration, ...] = (
    BlockDeclaration("clock", 0, "Interpret evidence at the pass instant."),
    BlockDeclaration("presence", 1, "Know which rooms this pass covers."),
    BlockDeclaration("rooms", 2, "Know what each room is for."),
    BlockDeclaration("members", 3, "Identify the people in each room."),
    BlockDeclaration("lesson_evidence", 7, "Read claimed verdicts and corrections."),
    BlockDeclaration("agenda", 8, "Orient around the changes and open intentions."),
    BlockDeclaration("transcript", 9, "Read each room's recent conversation."),
    BlockDeclaration("documents", 11, "Find documents available in each room."),
    BlockDeclaration("reads", 12, "Know where the read tools look."),
    BlockDeclaration("tool_catalogue", 13, "Choose from the offered tools."),
)
# The assembler's own blocks take the places left free above.
_ORDER = {block.name: block.order for block in _BLOCKS} | {
    "profiles": 4, "standing": 5, "lessons": 6, "related": 10,
}


def wake_lane(unit: str) -> str:
    return f"wake:{unit}"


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


class WakePassRunner:
    def __init__(
        self, *, rooms: WakeRooms, assembler: WakeAssembler, surface: WakeSurface,
        agent: CognitionAgentRunner, instructions: DreamerInstructions, budget: AdaptorBudget,
        model: str, revisions: Callable[[], Mapping[str, str | None]],
        occasion: PassName = "wake", clock: Callable[[], datetime] | None = None,
        lookups: WakeLookupTools | None = None, replaying: bool = False,
    ) -> None:
        self._rooms = rooms
        self._assembler = assembler
        self._surface = surface
        self._agent = agent
        self._instructions = instructions
        self._budget = budget
        self._model = model
        self._revisions = revisions
        self._occasion = occasion
        self._clock = clock
        self._lookups = lookups
        self._replaying = replaying  # a replay clock: the store holds rows after it

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        try:
            return await self._run(claimed)
        except TimeoutError:
            return WakeFailed("timeout")
        except Exception:
            log.exception("Wake agent failed")
            return WakeFailed("error")

    async def _run(self, claimed: WakeClaim) -> WakeOutcome:
        now = claimed.claimed
        if self._clock is not None:
            now = now.astimezone(self._clock().tzinfo)
        scope, direct = await self._rooms.scope(claimed)
        instruction = self._instructions.for_objective(self._occasion.replace("_", "-"))
        revs = self._revisions()
        reading = scope.room
        room = None if reading.whole_unit else room_key(reading.platform, reading.conversation_id)
        context = PassContext(
            scope.unit, room, direct, self._occasion, "reflection", claimed.pass_id,
            current_trace_id() or "", self._model, revs.get("rev_code") or "",
            instruction.sha256, revs.get("rev_skill") or "", revs.get("rev_config") or "",
            revs.get("rev_identity") or "", revs.get("rev_policy") or "",
            clock=now if self._occasion == "wake_history" else None,
            ceiling=now if self._replaying or self._occasion == "wake_history" else None,
        )
        authority = ActAuthority(context.unit, room=context.room, pass_context=context)
        busy = False

        def room_busy() -> None:
            nonlocal busy
            busy = True

        with act_pass(authority) as active:
            room_blocks, transcript_claims = await self._rooms.floor(claimed, scope, now)
            room_inputs = {block.name: block for block in room_blocks}
            floor = tuple(room_inputs[spec.name] for spec in _BLOCKS if spec.name in room_inputs)
            assembled = await self._assembler.assemble(
                self._occasion, WakeInput(claimed.stimuli, transcript_claims), floor, scope, now,
            )
            if assembled.status == "unavailable":
                log.warning("Wake context unavailable: %s", assembled.cause)
                return WakeFailed("error")
            claimed_ids = tuple(stimulus.graph_id for stimulus in claimed.stimuli)
            if assembled.agenda_stimuli != claimed_ids:
                left_out = sorted(
                    f"{stimulus.source}:{stimulus.kind}" for stimulus in claimed.stimuli
                    if stimulus.graph_id not in assembled.agenda_stimuli
                )
                log.warning("Wake agenda left out %d of %d claimed stimuli (%s; read %s)",
                            len(left_out), len(claimed_ids), ", ".join(left_out),
                            assembled.status)
                return WakeFailed("error")
            if context.clock is not None:
                observed_ids = tuple(id_ for id_, _ in assembled.observed)
                if observed_ids != claimed_ids:
                    log.warning("Wake observed %d of %d claimed stimuli",
                                len(observed_ids), len(claimed_ids))
                    return WakeFailed("error")
            seed_pass_shown(assembled.shown, assembled.shown_exclusions)
            tools = as_strands_tools(self._surface.bind(scope, now, room_busy))
            lookups = await self._lookups.bind(scope, now) if self._lookups is not None else ()
            surface = deferred_surface(
                (*tools, *lookups), resident=(tool.tool_name for tool in tools),
            )
            blocks = (*assembled.blocks, render_tool_catalogue(surface.catalogue))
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
                            return WakeClosed(observed=assembled.observed)
                        return WakeFailed("error")
            except TimeoutError:
                if busy:
                    return WakeFailed("room_busy")
                return WakeFailed("bound" if deadline.expired() else "timeout")
            except Exception:
                if busy:
                    return WakeFailed("room_busy")
                raise
        if busy:
            return WakeFailed("room_busy")
        if result.stop_reason in LIMIT_STOP_REASONS:
            return WakeFailed("bound")
        return WakeFailed("error")
