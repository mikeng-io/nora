"""Assemble the room floor and graph presentations for an engagement pass."""

import asyncio
import logging
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, Literal, Protocol

from nora.access import IdentityAccess
from nora.agent.prefill import engagement_prefill
from nora.agent.room import Room, trigger_message_ids
from nora.domain.blocks import ContextBlock, engagement_order
from nora.domain.composed import compose_body
from nora.domain.lineage import LiveRoom
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import TagContext
from nora.domain.quote_window import first_by_ts
from nora.memory import (
    AnchorItem,
    AssembledPass,
    CalledInput,
    PassInput,
    PassName,
    PassScope,
    ProactiveInput,
    ReadingRoom,
    record_pass_started_by,
)
from nora.obs.tracing import annotate, span

log = logging.getLogger(__name__)

EngagementPass = Literal["called", "proactive", "live"]
_PROACTIVE: EngagementPass = "proactive"
_LIVE: EngagementPass = "live"


class MessageIds(Protocol):
    async def read(
        self, room: ReadingRoom, unit: str, ids: Collection[int],
    ) -> dict[int, str]: ...


class Assembler(Protocol):
    async def assemble(
        self, pass_name: PassName, data: PassInput, floor: Sequence[ContextBlock],
        scope: PassScope, now: datetime,
    ) -> AssembledPass: ...


class EngagementGraph:
    def __init__(
        self, access: IdentityAccess, ids: MessageIds | None = None,
        assembler: Assembler | None = None,
        *, timeout_seconds: float = 12,
        timeout: Callable[[float], Any] = asyncio.timeout,
    ) -> None:
        self._access = access
        self._ids = ids
        self._assembler = assembler
        self._timeout_seconds = timeout_seconds
        self._timeout = timeout

    async def prompt(
        self, pass_name: EngagementPass, ctx: TagContext, *, floor: Sequence[ContextBlock],
        unit: str | None, display_name: str, now: datetime, header: str,
        row_id: int | None = None, room: Room | None = None,
        show_nora_profile: bool = True,
    ) -> tuple[list[dict[str, Any]], str, frozenset[str]]:
        msg = ctx.message
        scope = PassScope(ReadingRoom(msg.platform, msg.conversation_id), unit or "",
                          nora_name=display_name, show_nora_profile=show_nora_profile)
        with span("agent.prefill", **{"nora.tag_id": ctx.tag_id}):
            assembled = await self._assemble(pass_name, ctx, floor, scope, now, row_id, room)
            annotate(**{
                "nora.prefill.blocks_declared": len(assembled.blocks),
                "nora.prefill.blocks_rendered": ",".join(
                    block.name for block in assembled.blocks
                    if block.body or block.when_empty != "drop"
                ),
                "nora.prefill.blocks_empty": ",".join(
                    block.name for block in assembled.blocks if not block.body
                ),
                "nora.prefill.size_chars": sum(len(block.body.text) for block in assembled.blocks),
            })
            *context, stimulus = assembled.blocks
            if stimulus.name != "message_to_consider":
                raise ValueError("Engagement must end with the addressing message")
            prefix = replace(assembled, blocks=tuple(context)).render()
            shown = assembled.shown
            # Its own block shows it, whatever room it is from; admission decides whether this
            # turn may cite or change it.
            if (asked := _asked_row(ctx)) is not None:
                shown |= {asked}
            return engagement_prefill(header, context=prefix), stimulus.render(), shown

    async def _assemble(
        self, pass_name: EngagementPass, ctx: TagContext, floor: Sequence[ContextBlock],
        scope: PassScope, now: datetime, row_id: int | None, room: Room | None,
    ) -> AssembledPass:
        if self._assembler is None:
            return _unavailable(pass_name, floor, "graph_reader_unavailable")
        deadline = asyncio.get_running_loop().time() + self._timeout_seconds
        scope = replace(scope, read_deadline=deadline)
        try:
            async with self._timeout(self._timeout_seconds):
                try:
                    # Most of what she holds about a person was said in another room: only who is
                    # here now lets the pass show it.
                    if scope.unit and room is not None:
                        view = await room.scope()
                        live = LiveRoom(frozenset(person.person_id for person in view.people),
                                        view.unnamed, view.available, view.degraded)
                        scope = replace(scope, room=replace(scope.room, live=live))
                    data = await self._inputs(pass_name, ctx, scope, row_id)
                except Exception:
                    log.warning("Engagement anchors unavailable", exc_info=True)
                    scope = replace(scope, anchor_failure="message_anchor_read_failed")
                    event = AnchorItem(None, ctx.message.body)
                    if pass_name == _PROACTIVE:
                        data = ProactiveInput(None, event)
                    else:
                        data = CalledInput(event)
                return await self._assembler.assemble(pass_name, data, floor, scope, now)
        except TimeoutError:
            return _unavailable(pass_name, floor, "graph_read_timeout")

    async def _inputs(
        self, pass_name: EngagementPass, ctx: TagContext, scope: PassScope, row_id: int | None,
    ) -> CalledInput | ProactiveInput:
        msg = ctx.message
        if pass_name == _PROACTIVE:
            actor = (ctx.tagger.person_id,) if ctx.tagger is not None else ()
            return ProactiveInput(None, AnchorItem(None, msg.body, actor))
        if row_id is None:
            candidates = trigger_message_ids(
                ctx.transcript, sender_id=msg.sender_id, timestamp=msg.timestamp,
            )
            row_id = candidates[0] if len(candidates) == 1 else None
        quote = first_by_ts(ctx.transcript).get(msg.quote.quoted_ts) if msg.quote else None
        # A portal message's line is the row read by its id when the turn ran, or none.
        if msg.quote is not None and msg.quote.row_id is not None:
            quote = ctx.quoted
        quote_id = quote.id if quote is not None else None
        ids = await self._read_ids(scope, tuple(i for i in (row_id, quote_id) if i is not None))
        identity_scope = Scope(ScopeKind.ROOM, room_scope_id(msg.platform, msg.conversation_id))
        people = [ctx.tagger.person_id] if ctx.tagger else []
        for account in sorted(msg.mentions):
            ref = await self._access.resolve_ref(msg.platform, account, scope=identity_scope)
            if ref is not None:
                people.append(ref.person_id)
        trigger_graph_id = ids.get(row_id) if row_id is not None else None
        await record_pass_started_by(trigger_graph_id)
        return CalledInput(
            AnchorItem(trigger_graph_id, msg.body,
                       tuple(dict.fromkeys(people))),
            ids.get(quote_id) if quote_id is not None else None,
            _asked_row(ctx),
        )

    async def _read_ids(self, scope: PassScope, ids: tuple[int, ...]) -> dict[int, str]:
        if not scope.unit or self._ids is None:
            return {}
        return await self._ids.read(scope.room, scope.unit, ids)


def _asked_row(ctx: TagContext) -> str | None:
    """The graph's row a portal message was asked about, when it resolved to one."""
    return ctx.asked_about.graph_id if ctx.asked_about is not None else None


def _unavailable(
    pass_name: EngagementPass, floor: Sequence[ContextBlock], cause: str,
) -> AssembledPass:
    attrs = (("status", "unavailable"), ("cause", cause))
    blocks = tuple(ContextBlock(
        name, compose_body(""), attrs=attrs, when_empty="self_close",
    ) for name in ("lessons", "profiles", "intentions_and_situations", "connected_records",
                   *(("since_yesterday",) if pass_name == _LIVE else ())))
    return AssembledPass(engagement_order((*blocks, *floor)), "unavailable", cause)
