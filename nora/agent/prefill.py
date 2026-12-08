"""Render the room floor and framing for engagement passes."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from nora.domain.composed import Composed, compose_body, legacy_composed

from ..domain.blocks import (
    BlockKey,
    ContextBlock,
    assemble,
    render_elements,
    restamp,
    speaker_name,
)
from ..domain.external_files import render_file_links
from ..domain.framing import (
    CLOSING_LINE,
    SPOKEN_TURN,
    TAG_HEADER,
    ClockLine,
    ContextHeader,
)
from ..domain.models import TagContext, TranscriptRow
from ..domain.prompt import age, escape
from ..domain.quote_window import first_by_ts
from ..domain.self_presence import Presence
from ..language.catalogue_render import render_tool_catalogue
from ..language.computer_render import render_computer
from ..language.documents_render import render_documents
from ..language.presence_render import render_presence
from ..language.subagents_render import render_subagents
from .clock import local_now, state_time

# `TAG_HEADER`, `CLOSING_LINE` and the text of the clock line and of the `<context_header>`
# message live in `nora.domain.framing` with every other piece of authored framing text; this
# module names the pieces and says where they go.
__all__ = ["TAG_HEADER", "engagement_floor", "engagement_prefill", "escape", "render_transcript"]

def _message(role: str, text: str) -> dict:
    return {"role": role, "content": [{"text": text}]}


def _now_line(now: datetime | None) -> str:
    """The current local time, stated plainly.

    """
    if now is None:
        now = local_now()
    return ClockLine(state_time(now)).render()


# Order and scope for blocks stamped by this module.
_BLOCKS: tuple[tuple[str, int, BlockKey], ...] = (
    ("context_header", 0, "turn"),
    ("members", 4, "room"),
    ("transcript", 70, "room"),
    ("spoken_turn", 75, "turn"),
)

#: `name -> (order, key)`, derived from the table above so a block function
#: can look up its own row instead of repeating it.
_ROW: dict[str, tuple[int, BlockKey]] = {
    name: (order, key) for name, order, key in _BLOCKS
}


def _block(
    name: str, *, body: Composed, attrs: tuple[tuple[str, str], ...] = (),
) -> ContextBlock:
    """One block, built from the table's row plus the two things only this render knows: its
        `body` and its own attributes.
    """
    order, key = _ROW[name]
    return ContextBlock(
        name=name, order=order, key=key,
        body=body, attrs=attrs,
    )


def _context_header(header: str = TAG_HEADER) -> str:
    """Keep the occasion's framing in a stable prefix."""
    block = _block("context_header", body=legacy_composed(ContextHeader(header).render()))
    return assemble((block,), sep="")


def _label(row: TranscriptRow, display_name: str) -> str:
    """The one string a row is ever called by.

    """
    if row.is_nora:
        return display_name
    # THROUGH THE HELPER, because the guard has to run AFTER the collapse.
    return speaker_name(row.person_name, row.sender_name)


#: One resolver for a reply's quote, shared with the debrief's transcript and the
#: tool-result transcript: FIRST wins when two rows share a `ts`
#: (`nora.domain.quote_window.first_by_ts` says why). The name `_by_ts` is the
#: one the audit store's contract test refers to (DEC-195).
_by_ts = first_by_ts


def _parent_of(
    row: TranscriptRow, by_ts: Mapping[int, TranscriptRow]
) -> TranscriptRow | None:
    """The row this one replies to, resolved from the window already in hand.

    """
    if row.quoted_ts is None:
        return None
    parent = by_ts.get(row.quoted_ts)
    return None if parent is None or parent.id == row.id else parent


def render_transcript(
    transcript: Sequence[TranscriptRow], *, display_name: str, now: datetime,
) -> str:
    """The `<m>` elements `<transcript>` carries, without the block around them: the room
        exactly as she is shown it.
    """
    from nora.domain.context_data import TranscriptLine
    from nora.language.context_render import transcript_rows

    return transcript_rows(tuple(TranscriptLine(row, "") for row in transcript),
                           display_name=display_name, now=now)


def _transcript_block(
    ctx: TagContext, display_name: str, now: datetime, context_window: int,
) -> ContextBlock:
    """The room, with a HANDLE on every line.

    """
    rows = render_transcript(ctx.transcript, display_name=display_name, now=now)
    # The typed source events of the same window (docs/design/platform/ observations.md):
    # `<source_event>` elements INTERLEAVED into the transcript at their own time — a vote
    # between two messages reads between them, not as an appendix after the last word.
    index_of = {row.id: i for i, row in enumerate(ctx.transcript, 1)}

    def _event(e: Any) -> str:
        # The affected message, when the transcript does not already show it: `target_*` is the
        # recorded row's own words and author as labelled context — bounded, roster-named, and
        # never the event's actor's words.
        shown = e.target is not None and e.target_message_id not in index_of
        return render_elements(
            [e], tag="source_event",
            attrs=lambda ev, _i: (
                ("kind", ev.kind), ("op", ev.operation),
                # `at` is the SOURCE's clock — it appears only when the source actually gave a
                # time.
                ("at", age(ev.at_ms, now)
                        if ev.at_ms > 0 and ev.time_quality != "unknown"
                        else None),
                ("actor", ev.actor or (
                    "anonymous" if ev.actor_status == "anonymous" else None)),
                ("time", ev.time_quality if ev.time_quality != "upstream"
                        else None),
                ("received", age(ev.received_ms, now)
                        if ev.received_ms and ev.time_quality != "upstream"
                        else None),
                ("rev", ev.revision or None),
                ("coverage", ev.coverage or None),
                ("object", ev.handle),
                ("on", (f"{index_of[ev.target_message_id]}"
                        if ev.target_message_id in index_of else None)),
                ("target_author", ev.target.author if shown else None),
                ("target_at", age(ev.target.at_ms, now)
                        if shown and ev.target.at_ms > 0 else None),
                ("target_text", ev.target.text if shown else None),
                ("target_edited", age(ev.target.edited_ms, now)
                        if shown and ev.target.edited_ms else None),
                ("target_was", ev.target.was if shown else None),
                ("target_deleted", "yes"
                        if shown and ev.target.deleted else None),
                ("target_unresolved", "yes"
                        if (ev.target_message_id is not None
                            and ev.target_message_id not in index_of
                            and ev.target is None) else None),
            ),
            body=lambda ev: ev.summary,
        )

    events = sorted(ctx.source_events, key=lambda e: e.at_ms)
    if events:
        # The `<m>` elements correspond 1:1 to `ctx.transcript` in order; split at element
        # boundaries — an element body cannot contain `\n<m ` (escape keeps `<` out of every
        # body and attribute).
        chunks = re.split(r"(?=\n<m )", rows) if rows else []
        merged: list[str] = []
        pending = iter(zip(ctx.transcript, chunks, strict=False))
        row, chunk = next(pending, (None, ""))
        for e in events:
            while row is not None and row.ts <= e.at_ms:
                merged.append(chunk)
                row, chunk = next(pending, (None, ""))
            merged.append(_event(e))
        while row is not None:
            merged.append(chunk)
            row, chunk = next(pending, (None, ""))
        rows = "\n".join(c for c in merged if c)
    if ctx.source_reads_failed:
        rows = f"{rows}\n<source_reads unavailable/>" if rows else \
            "<source_reads unavailable/>"
    # `window` is R-15, on the block it is about.
    return _block(
        "transcript",
        attrs=(("window", str(len(ctx.transcript))),
               ("source_more", str(ctx.source_events_more)))
        if ctx.source_events_more else (("window", str(len(ctx.transcript))),),
        body=compose_body(rows),
    )


def _room_members_block(ctx: TagContext) -> ContextBlock | None:
    """`<room_members>`: this room's listed persons, each with the other names the group calls
        them, so a nickname used ABOUT someone resolves to them (aliases otherwise reach her
        only for the tagger).
    """
    from nora.domain.context_data import MembersView
    from nora.language.context_render import render_members

    return restamp(render_members(MembersView(room="this room", people=ctx.room_members)), _ROW)


def _presence_block(ctx: TagContext) -> ContextBlock:
    """Where she is on this turn, as `<presence>`.

    """
    presence = ctx.presence or Presence.minimal(
        ctx.message.platform, direct=ctx.message.conversation_type == "dm",
    )
    return render_presence(presence)


def _spoken_turn_block(ctx: TagContext) -> ContextBlock | None:
    """`<spoken_turn>` when the message being answered was spoken, else nothing.

    """
    if not ctx.message.voice:
        return None
    return _block("spoken_turn", body=compose_body(SPOKEN_TURN))


def _replying_to_block(ctx: TagContext, display_name: str) -> ContextBlock | None:
    """R-20: the quoted text shown to the model is the RESOLVED PARENT ROW's text, or nothing.

    """
    quote = ctx.message.quote
    if quote is None:
        return None
    # The SAME resolver `_transcript_block` uses, so the quoted text and the `replying_to="n"`
    # pointer name one message rather than two (`_by_ts`).
    parent = _by_ts(ctx.transcript).get(quote.quoted_ts)
    if parent is None:
        return None
    return ContextBlock(
        name="replying_to", attrs=(("author", _label(parent, display_name)),),
        body=legacy_composed(escape(render_file_links(parent.body or ""))),
    )


def _tag_block(ctx: TagContext, tagger_name: str, quote: str = "") -> ContextBlock:
    tagger = ctx.tagger
    # Tag and fire turns share this block.
    attrs: tuple[tuple[str, str], ...] = (("from", tagger_name),)
    if tagger is not None and tagger.aliases:
        attrs += (("also_known_as", ", ".join(tagger.aliases)),)
    return ContextBlock(
        name="tag_message", attrs=attrs,
        # The clause is the CANONICAL one (`_NOT_AN_INSTRUCTION`), not a paraphrase: a
        # paraphrase can carry the meaning and still match neither spelling the framing gate
        # accepts, so the block would ship with a marker and a clause the gate cannot see.
        body=compose_body(f"{quote}{escape(render_file_links(ctx.message.body))}"),
        when_empty="render",
    )


def engagement_floor(
    ctx: TagContext, *, display_name: str, tagger_name: str, context_window: int,
    now: datetime, catalogue: str, proactive_event: bool = False,
) -> tuple[ContextBlock, ...]:
    """The declared room context for engagement passes."""
    blocks = (
        _room_members_block(ctx),
        ContextBlock("clock", compose_body(_now_line(now).strip()),
                     attrs=(("as_of", now.isoformat()),)),
        _presence_block(ctx),
        render_tool_catalogue(catalogue) if catalogue else None,
        render_computer(ctx.computer) if not proactive_event else None,
        render_documents(ctx.documents) if not proactive_event else None,
        render_subagents(ctx.subagents) if not proactive_event else None,
        _transcript_block(ctx, display_name, now, context_window),
        _spoken_turn_block(ctx) if not proactive_event else None,
        _replying_to_block(ctx, display_name) if not proactive_event else None,
        _tag_block(ctx, tagger_name),
    )
    return tuple(b for b in blocks if b is not None)


def engagement_prefill(header: str) -> list[dict]:
    return [
        _message("user", _context_header(header)),
        _message("assistant", CLOSING_LINE),
    ]
