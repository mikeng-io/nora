"""Envelope entry for guarded delivery and deterministic progress."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Protocol, TypeVar

from nora.domain.lineage import room_key
from nora.domain.models import ConversationTarget, TagContext
from nora.domain.spoken import said_in_call
from nora.memory import (
    NEVER_LEFT,
    Act,
    ActAuthority,
    ActEnvelope,
    ActInvocation,
    Occasion,
    Outcome,
    PassContext,
    act_pass,
    declare_act,
    note_rooms,
    note_sources,
)
from nora.obs.tracing import current_trace_id


def note_context(ctx: TagContext) -> None:
    """Note where the context a pass starts with is from, beside the talk of its own room."""
    note_sources(*(ctx.documents.sources if ctx.documents is not None else ()))
    told = ctx.subagents.lines if ctx.subagents is not None else ()
    # What a job says of its work, what lies on the computer and what a message asks about keep no
    # sources that are read here.
    if ctx.computer is not None:
        note_rooms(ctx.computer.rooms)
    if any(line.report or line.documents or line.checkpoint for line in told) or (
            ctx.asked_about is not None and ctx.asked_about.missing is None):
        note_sources(None)


class _TargetScope(Protocol):
    def room_unit(self, platform: str, room: str) -> str | None: ...

    async def person_id(self, platform: str, account: str | None) -> str | None: ...


class _DeliveryResult(Protocol):
    @property
    def ok(self) -> bool: ...


_Result = TypeVar("_Result", bound=_DeliveryResult)


class DeliveryActs:
    def __init__(
        self, envelope: ActEnvelope, scope: _TargetScope,
        revisions: Callable[[], Mapping[str, str | None]],
    ) -> None:
        self._envelope = envelope
        self._scope = scope
        self._revisions = revisions

    @contextmanager
    def pass_scope(
        self, ctx: TagContext, occasion: Occasion, model: str, doctrine: str,
        *, intention: str | None = None,
    ) -> Iterator[None]:
        message = ctx.message
        unit = message.admitted_unit or self._scope.room_unit(
            message.platform, message.conversation_id,
        )
        if unit is None:
            yield
            return
        revisions = self._revisions()
        room = room_key(message.platform, message.conversation_id)
        context = PassContext(
            unit, room, message.conversation_type == "dm",
            occasion, "engagement", ctx.tag_id, current_trace_id() or "", model,
            revisions.get("rev_code") or "", doctrine, "",
            revisions.get("rev_config") or "", revisions.get("rev_identity") or "",
            revisions.get("rev_policy") or "", spoken=said_in_call(message.raw),
        )
        with act_pass(
            ActAuthority(
                unit, ctx.tagger.person_id if ctx.tagger else None, intention, room, context,
            ),
            self._envelope,
        ) as active:
            note_context(ctx)
            if occasion == "called":
                active.woken_by = {"message": 1}
            yield

    async def run(
        self, executor: str, target: ConversationTarget, event: str, ordinal: int,
        invoke: Callable[[], Awaitable[_Result]], *, author: str | None = None,
        from_pass: bool = True, fulfils: bool = False, identity_key: str | None = None,
    ) -> _Result | None:
        act = await self._declare(
            executor, target, event, ordinal, author=author, from_pass=from_pass,
            fulfils=fulfils, identity_key=identity_key,
        )
        result: _Result | None = None

        async def attempt(_key: str | None) -> ActInvocation[_Result]:
            nonlocal result
            result = await invoke()
            if getattr(result, "never_left", False):
                return ActInvocation(result, Outcome("failed", NEVER_LEFT))
            return ActInvocation(result, Outcome(
                "done" if result.ok else "uncertain" if getattr(result, "uncertain", False)
                else "failed"
            ))

        if await self._envelope.invoke(act, attempt) is None and identity_key is not None:
            # Reserved by a process that died before it said how the act ended.
            await self._envelope.settle(act, replay=attempt)
        return result

    async def settle_done(self, target: ConversationTarget, event: str, identity_key: str) -> None:
        """Record as done a reply whose line is certain: a turn reclaimed after writing it ends
        here, so its act is never left open. Recorded once; a settled act keeps its outcome."""
        act = await self._declare(
            "platform.reply", target, event, 0, from_pass=False, identity_key=identity_key,
        )
        await self._envelope.record_act_outcome(act, Outcome("done"))

    async def _declare(
        self, executor: str, target: ConversationTarget, event: str, ordinal: int, *,
        author: str | None = None, from_pass: bool = True, fulfils: bool = False,
        identity_key: str | None = None,
    ) -> Act:
        """Its destination holds an `identity_key` once: repeating the act has no second effect."""
        unit = self._scope.room_unit(target.platform, target.conversation_id)
        person = await self._scope.person_id(target.platform, author)
        room = room_key(target.platform, target.conversation_id)
        return declare_act(
            executor, room, event=event, ordinal=ordinal,
            authority=ActAuthority(unit, person, room=room),
            from_pass=from_pass, fulfils=fulfils, identity_key=identity_key, key=identity_key,
            guarantee="idempotent_effect" if identity_key is not None else None,
        )
