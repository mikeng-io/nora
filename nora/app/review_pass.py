"""Schedule bounded, independent grades of due claims in each unit."""

import asyncio
import logging
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from time import monotonic
from typing import Any, Protocol
from uuid import uuid4

from nora.agent.dreamer import AdaptorBudget, as_strands_tools
from nora.agent.surface import deferred_surface
from nora.app.cognition_agent_runner import CognitionAgentRunner
from nora.domain.blocks import BlockDeclaration, ContextBlock, assemble
from nora.domain.lineage import room_key
from nora.instructions.dreamer import DreamerInstructions
from nora.language.catalogue_render import render_tool_catalogue
from nora.memory import (
    LEARNED_PARTS,
    ActAuthority,
    AdmissionResult,
    AssembledPass,
    CreateClaim,
    PassContext,
    PassName,
    PassScope,
    Proposal,
    Refusal,
    ReviewCursor,
    ReviewInput,
    ReviewTarget,
    Unavailable,
    act_event,
    act_pass,
    grade_target,
    pass_shown,
    seed_pass_shown,
)
from nora.obs.logging import bind_tag_id, clear_tag_id
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, annotate, current_trace_id, root_span
from nora.policy import Policy

log = logging.getLogger(__name__)
REVIEW_RETRY_SECONDS = 300

_BLOCKS: tuple[BlockDeclaration, ...] = (
    BlockDeclaration("due_for_review", 0, "Grade the due rows against later evidence."),
    BlockDeclaration("tool_catalogue", 1, "Choose from the review tools."),
)


class ReviewTargets(Protocol):
    async def due_review_targets(self, unit: str, now: datetime) -> tuple[ReviewTarget, ...]: ...


class ReviewRooms(Protocol):
    async def room_keys(self, unit: str) -> tuple[dict[str, str], frozenset[str]]: ...

    async def scope_for(self, unit: str, reading_room: str | None) -> tuple[PassScope, bool]: ...


class ReviewAssembler(Protocol):
    async def assemble(
        self, pass_name: PassName, data: ReviewInput, floor: tuple[ContextBlock, ...],
        scope: PassScope, now: datetime,
    ) -> AssembledPass: ...


class ReviewSurface(Protocol):
    def bind(
        self, scope: PassScope, now: datetime, room_busy: Callable[[], None], *,
        stage: Callable[[list[Proposal | Refusal], set[str]], bool],
    ) -> list[Any]: ...


class ReviewAdmission(Protocol):
    async def admit(
        self, proposals: Iterable[Proposal], context: PassContext, shown: Iterable[str],
    ) -> AdmissionResult: ...


@dataclass(frozen=True, slots=True)
class _UnitAttempt:
    room: str | None
    due: frozenset[tuple[str, datetime]]
    retry_at: datetime

    def blocks(self, due: frozenset[tuple[str, datetime]], now: datetime) -> bool:
        return due == self.due and now < self.retry_at


class _GradeBatch:
    def __init__(self, due: tuple[tuple[str, datetime], ...]) -> None:
        self.due = dict(due)
        self.grades: dict[str, CreateClaim] = {}
        self.valid = True

    def stage(self, proposals: list[Proposal | Refusal], shown: set[str]) -> bool:
        pending: dict[str, CreateClaim] = {}
        for proposal in proposals:
            if not isinstance(proposal, CreateClaim) or proposal.part != "grade":
                self.valid = False
                return False
            target = grade_target(proposal)
            if target is None or target not in self.due or not set(proposal.citations) <= shown:
                self.valid = False
                return False
            pending[target] = replace(proposal, reviewed_at=self.due[target])
        self.grades.update(pending)
        return True


class ReviewPass:
    def __init__(
        self, *, targets: ReviewTargets, rooms: ReviewRooms, assembler: ReviewAssembler,
        surface: ReviewSurface, admission: ReviewAdmission, agent: CognitionAgentRunner,
        instructions: DreamerInstructions, budget: AdaptorBudget, model: str,
        revisions: Callable[[], Mapping[str, str | None]], policy: Policy,
        clock: Callable[[], datetime], metrics: Metrics | None = None,
    ) -> None:
        self._targets, self._rooms, self._assembler = targets, rooms, assembler
        self._surface, self._admission, self._agent = surface, admission, agent
        self._instructions, self._budget, self._model = instructions, budget, model
        self._revisions, self._policy, self._clock = revisions, policy, clock
        self._metrics = metrics
        # ponytail: retry and rotation state is in memory, so a restart resets both.
        self._attempts: dict[str, _UnitAttempt] = {}
        self._failed: set[str] = set()
        self._cursors: dict[tuple[str, str | None], ReviewCursor] = {}
        self._running: dict[str, asyncio.Task[None]] = {}

    def poll(self, now: datetime, only: str | None = None) -> None:
        for unit in {room.unit for room in self._policy.rooms() if room.absorbed}:
            if only is not None and unit != only:
                continue
            if unit not in self._running:
                self._running[unit] = asyncio.create_task(self._tick(unit, now))

    async def drain(self) -> None:
        await asyncio.gather(*self._running.values(), return_exceptions=True)

    async def next_admission(
        self, unit: str, now: datetime, until: datetime,
    ) -> tuple[datetime, str] | None:
        """Earliest scheduled review instant in `[now, until]` for `unit`."""
        allowed = {
            room_key(room.platform, room.primary_id)
            for room in self._policy.rooms()
            if room.unit == unit and room.absorbed
        }
        if not allowed:
            return None
        targets = await self._due_scopes(unit, now)
        due = frozenset(
            (target.graph_id, target.revision)
            for entries in targets.values() for target in entries
        )
        previous = self._attempts.get(unit)
        candidates: list[tuple[datetime, str]] = []
        if due:
            if previous is None or not previous.blocks(due, now):
                return now, "review_due"
            if previous.retry_at <= until:
                candidates.append((previous.retry_at, "review_retry"))
            elif unit in self._failed:
                return previous.retry_at, "review_stranded"
        upcoming_fn = getattr(self._targets, "upcoming_guesses", None)
        if upcoming_fn is not None and now < until:
            keys, _direct = await self._rooms.room_keys(unit)
            for window_end, origin in await upcoming_fn(unit, now, until):
                if origin is not None and keys.get(origin) not in allowed:
                    continue
                if window_end <= until:
                    candidates.append((window_end, "review_due"))
                    break
        return min(candidates, key=lambda v: v[0]) if candidates else None

    def cancel(self) -> None:
        for task in self._running.values():
            task.cancel()

    async def _tick(self, unit: str, now: datetime) -> None:
        try:
            targets = await self._due_scopes(unit, now)
            due = frozenset((target.graph_id, target.revision)
                            for entries in targets.values() for target in entries)
            previous = self._attempts.get(unit)
            if not due:
                self._failed.discard(unit)
                if previous is not None:
                    self._attempts[unit] = replace(previous, due=due)
                return
            if previous is not None and previous.blocks(due, now):
                return
            rooms = sorted(targets, key=lambda room: room or "")
            start = (
                bisect_right(rooms, previous.room or "", key=lambda room: room or "")
                if previous is not None else 0
            )
            for room in (*rooms[start:], *rooms[:start]):
                if await self._review_scope(unit, room, now, targets[room], due):
                    return
        except Exception:
            self._failed.add(unit)
            log.exception("Review pass failed")
        finally:
            self._running.pop(unit)

    async def _due_scopes(self, unit: str, now: datetime) -> dict[str | None, list[ReviewTarget]]:
        targets = await self._targets.due_review_targets(unit, now)
        if not targets:
            return {}
        keys, direct = await self._rooms.room_keys(unit)
        allowed = {room_key(room.platform, room.primary_id) for room in self._policy.rooms()
                   if room.unit == unit and room.absorbed}
        groups: dict[str | None, list[ReviewTarget]] = {}
        for target in targets:
            origin = target.origin_room
            if origin is not None and keys.get(origin) not in allowed:
                continue
            room = keys[origin] if origin is not None and origin in direct else None
            groups.setdefault(room, []).append(target)
        return groups

    async def _review_scope(
        self, unit: str, room: str | None, now: datetime, targets: list[ReviewTarget],
        due: frozenset[tuple[str, datetime]],
    ) -> bool:
        """Return whether to stop scanning scopes this tick."""
        try:
            scope, direct = await self._rooms.scope_for(unit, room)
        except LookupError:
            return False
        if room is not None and not direct:
            return False
        key = unit, room
        data = ReviewInput(
            tuple(target.graph_id for target in targets if target.part in LEARNED_PARTS),
            after=self._cursors.get(key),
            guesses=tuple(target.graph_id for target in targets if target.part == "guess"),
        )
        pass_id = f"review:{uuid4().hex}"
        t0 = monotonic()
        bind_tag_id(pass_id)
        try:
            with root_span("review", links=(), parent=None, **{
                TRACE_KIND: "generation", "nora.loop": "reflection",
                "nora.pass_kind": "review", "nora.pass_id": pass_id,
                "nora.tag_id": pass_id, "nora.unit": unit,
            }):
                with act_event("review-prefill", ActAuthority(unit)) as prefill:
                    assembled = await self._assembler.assemble("review", data, (), scope, now)
                if assembled.status == "unavailable":
                    annotate(**{"nora.outcome": "unavailable"})
                    self._record_review("unavailable")
                    return False
                if assembled.review_next is None:
                    self._cursors.pop(key, None)
                    annotate(**{"nora.outcome": "nothing_found"})
                    return False
                if not assembled.review_due:
                    self._cursors[key] = assembled.review_next
                    annotate(**{"nora.outcome": "nothing_found"})
                    return False
                # Replace only the revisions the judge can see on this page.
                revisions = dict(due)
                revisions.update(assembled.review_due)
                reviewed = frozenset(revisions.items())
                started = self._clock()
                self._cursors[key] = assembled.review_next
                outcome = "failed"
                try:
                    self._failed.add(unit)
                    self._attempts[unit] = _UnitAttempt(
                        room, reviewed, started + timedelta(seconds=REVIEW_RETRY_SECONDS),
                    )
                    if await self._judge(scope, direct, assembled, now, prefill.handles, pass_id):
                        self._failed.discard(unit)
                        outcome = "closed"
                finally:
                    annotate(**{"nora.outcome": outcome})
                    self._record_review(outcome, monotonic() - t0)
                return True
        finally:
            clear_tag_id()

    def _record_review(self, outcome: str, elapsed: float | None = None) -> None:
        if self._metrics is None:
            return
        self._metrics.inc("nora_cognition_review_total", outcome=outcome)
        if elapsed is not None:
            self._metrics.observe("nora_cognition_review_seconds", elapsed)

    async def _judge(
        self, scope: PassScope, direct: bool, assembled: AssembledPass, now: datetime,
        handles: Mapping[str, str], pass_id: str,
    ) -> bool:
        instruction = self._instructions.for_objective("review")
        revs = self._revisions()
        reading = scope.room
        room = None if reading.whole_unit else room_key(reading.platform, reading.conversation_id)
        context = PassContext(
            scope.unit, room, direct,
            "review", "reflection", pass_id, current_trace_id() or "",
            self._model, revs.get("rev_code") or "", instruction.sha256,
            revs.get("rev_skill") or "", revs.get("rev_config") or "",
            revs.get("rev_identity") or "", revs.get("rev_policy") or "",
        )
        batch = _GradeBatch(assembled.review_due)
        with act_pass(
            ActAuthority(context.unit, room=context.room, pass_context=context), handles=handles,
        ):
            seed_pass_shown(assembled.shown)
            tools = as_strands_tools(
                self._surface.bind(scope, now, lambda: None, stage=batch.stage),
            )
            surface = deferred_surface(tools, resident=(tool.tool_name for tool in tools))
            blocks = {block.name: block for block in assembled.blocks}
            blocks["tool_catalogue"] = render_tool_catalogue(surface.catalogue)
            result = await self._agent.run(
                system_prompt=instruction.text,
                prompt=assemble(tuple(replace(blocks[spec.name], order=spec.order)
                                      for spec in _BLOCKS if spec.name in blocks)),
                tools=tools, budget=self._budget,
                trace_attributes={"review.unit": scope.unit, "review.pass_id": context.pass_id},
            )
            shown = pass_shown()
            if result.stop_reason == "end_turn" and batch.valid and batch.grades and shown:
                admitted = await self._admission.admit(batch.grades.values(), context, shown)
                return any(not isinstance(o, (Refusal, Unavailable)) for o in admitted.outcomes)
            return False
