"""Render the room floor and framing for engagement passes."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from nora.domain.composed import Composed, compose_body, legacy_composed
from nora.domain.identity import room_handle, sender_handle
from nora.domain.spoken import call_mark, said_in_call

from ..domain.asked_about import AskedAbout
from ..domain.blocks import (
    BlockKey,
    ContextBlock,
    EmptyBody,
    assemble,
    render_elements,
    render_group,
    restamp,
)
from ..domain.computer_context import ComputerView
from ..domain.context_data import RoomLine
from ..domain.external_files import render_file_links
from ..domain.framing import (
    ABOUT_MISSING,
    CALL_REQUEST_TURN,
    CLOSING_LINE,
    SPOKEN_TURN,
    TAG_HEADER,
    ClockLine,
    ContextHeader,
)
from ..domain.lineage import room_key
from ..domain.models import TagContext, TranscriptRow
from ..domain.prompt import contains_source_span, escape, event_time, evidence_time
from ..domain.quote_window import first_by_ts
from ..domain.self_presence import KnownRoom, Presence
from ..language.catalogue_render import render_tool_catalogue
from ..language.computer_render import render_computer
from ..language.context_render import render_reads, render_rooms, transcript_legend
from ..language.documents_render import render_documents
from ..language.presence_render import render_presence
from ..language.subagents_render import render_subagents
from ..memory import graph_handles
from .clock import local_now, state_time
from .egress import mask_coordinates

# Keep framing strings together in the domain so all prompts share one vocabulary.
__all__ = ["TAG_HEADER", "engagement_floor", "engagement_prefill", "escape", "render_transcript"]

def _message(role: str, text: str) -> dict:
    return {"role": role, "content": [{"text": text}]}


def _now_line(now: datetime | None, view: ComputerView | None = None) -> str:
    """Supply local time every turn so relative dates need no optional tool call."""
    if now is None:
        now = local_now()
    if view and view.instance:
        read_at = (view.state_at.astimezone(now.tzinfo).isoformat(timespec="minutes")
                   if view.state_at else "unavailable")
        return ClockLine(state_time(now), view.revision, read_at).render()
    return ClockLine(state_time(now)).render()


# Order and scope for blocks stamped by this module.
_BLOCKS: tuple[tuple[str, int, BlockKey], ...] = (
    ("why_you_are_here", 0, "turn"),
    ("members", 4, "room"),
    ("transcript", 70, "room"),
    ("voice_and_text", 75, "turn"),
)

#: `name -> (order, key)`, derived from the table above so a block function
#: can look up its own row instead of repeating it.
_ROW: dict[str, tuple[int, BlockKey]] = {
    name: (order, key) for name, order, key in _BLOCKS
}


def _block(
    name: str, *, body: Composed, attrs: tuple[tuple[str, str], ...] = (),
    when_empty: EmptyBody = "drop",
) -> ContextBlock:
    """Read block descriptions by name so renderers cannot supply their own definitions."""
    order, key = _ROW[name]
    return ContextBlock(
        name=name, order=order, key=key,
        body=body, attrs=attrs, when_empty=when_empty,
    )


def _context_header(header: str = TAG_HEADER) -> str:
    """Frame the occasion immediately before the closing line and stimulus."""
    block = _block("why_you_are_here", body=legacy_composed(ContextHeader(header).render()))
    return assemble((block,), sep="")


def shown_room(ctx: TagContext) -> str:
    """The id the prompt shows for the room she is in, whichever of its ids a message came by."""
    return room_handle(_room_key(ctx))


def _room_key(ctx: TagContext) -> str:
    if ctx.presence:
        for room in ctx.presence.directory:
            if room.here:
                return room_key(room.platform, room.conversation_id)
    return room_key(ctx.message.platform, ctx.message.conversation_id)


# Resolve duplicate quote keys to the first row consistently across transcript readers.
_by_ts = first_by_ts


def _parent_of(
    row: TranscriptRow, by_ts: Mapping[int, TranscriptRow]
) -> TranscriptRow | None:
    """Use the shared first timestamp match and omit unresolved quote arrows."""
    if row.quoted_ts is None:
        return None
    parent = by_ts.get(row.quoted_ts)
    return None if parent is None or parent.id == row.id else parent


def render_transcript(
    transcript: Sequence[TranscriptRow], *, display_name: str, now: datetime,
    stable: bool = False,
) -> str:
    """Render the same visible message elements for prompt and transcript consumers."""
    from nora.domain.context_data import TranscriptLine
    from nora.language.context_render import transcript_rows

    return transcript_rows(tuple(TranscriptLine(row, "") for row in transcript),
                           display_name=display_name, now=now, stable=stable)


def _transcript_block(
    ctx: TagContext, display_name: str, now: datetime, context_window: int, *, due: bool = False,
) -> ContextBlock:
    """Use per-render indices so replies cannot name unseen rows or expose storage IDs."""
    # Each message element keeps body newlines without letting them forge a row;
    # never collapse the body with `one_line`.
    rows = render_transcript(ctx.transcript, display_name=display_name, now=now, stable=True)
    # Interleave events by time. Give them no reply handles because they are not messages.
    index_of = {row.id: i for i, row in enumerate(ctx.transcript, 1)}

    def _event(e: Any) -> str:
        # Include the affected author's words as labelled context only when absent from the window.
        shown = e.target is not None and e.target_message_id not in index_of
        return render_elements(
            [e], tag="source_event",
            attrs=lambda ev, _i: (
                ("kind", ev.kind), ("op", ev.operation),
                # Keep receipt time separate so missing source time never becomes a fabricated
                # timestamp.
                ("at", event_time(ev.at_ms, now)
                        if ev.at_ms > 0 and ev.time_quality != "unknown"
                        else None),
                ("actor", ev.actor or (
                    "anonymous" if ev.actor_status == "anonymous" else None)),
                ("time", ev.time_quality if ev.time_quality != "upstream"
                        else None),
                ("received", event_time(ev.received_ms, now)
                        if ev.received_ms and ev.time_quality != "upstream"
                        else None),
                ("rev", ev.revision or None),
                ("coverage", ev.coverage or None),
                ("object", ev.handle),
                ("on", (f"{index_of[ev.target_message_id]}"
                        if ev.target_message_id in index_of else None)),
                ("target_author", ev.target.author if shown else None),
                ("target_at", event_time(ev.target.at_ms, now)
                        if shown and ev.target.at_ms > 0 else None),
                ("target_text", ev.target.text if shown else None),
                ("target_edited", event_time(ev.target.edited_ms, now)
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
        # The `<m>` elements correspond 1:1 to `ctx.transcript` in order;
        # split at element boundaries — an element body cannot contain
        # `\n<m ` (escape keeps `<` out of every body and attribute).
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
        rows = "\n".join(filter(None, (rows, '<source_reads status="unavailable"/>')))
    legend = transcript_legend(ctx.transcript, window=True)
    room = shown_room(ctx)
    return _block(
        "transcript",
        attrs=(("legend", legend), ("window", str(len(ctx.transcript))),
              *((("source_more", str(ctx.source_events_more)),) if ctx.source_events_more else ())),
        body=compose_body(render_group("rm", (("id", room),), rows) if rows else ""),
        when_empty="self_close" if due else "drop",
    )


def _room_members_block(ctx: TagContext) -> ContextBlock | None:
    """List the members of this conversation by person ID."""
    from nora.domain.context_data import MembersView
    from nora.language.context_render import render_members

    return restamp(render_members(MembersView(room=_room_key(ctx), people=ctx.room_members)), _ROW)


def _presence_block(ctx: TagContext) -> ContextBlock:
    """Render presence even without a reader so absence of evidence remains explicit."""
    presence = ctx.presence or Presence.minimal(
        ctx.message.platform, direct=ctx.message.conversation_type == "dm",
    )
    return render_presence(presence)


def _spoken_turn_block(ctx: TagContext) -> ContextBlock | None:
    """Mark spoken turns from the adapter's typed voice flag."""
    if not ctx.message.voice:
        return None
    said = CALL_REQUEST_TURN if said_in_call(ctx.message.raw) else SPOKEN_TURN
    return _block("voice_and_text", body=compose_body(said))


def _portal_quote_block(ctx: TagContext, now: datetime) -> ContextBlock:
    """Her line by row id, masked as its person sees it, a still-said part apart from the whole."""
    line, part = ctx.quoted, ctx.message.quote.part if ctx.message.quote else None
    if line is None:
        return ContextBlock(name="quoted_message", attrs=(("status", "unavailable"),),
                            body=compose_body(""), when_empty="self_close")
    said = mask_coordinates(line.body or "")
    whole = escape(render_file_links(said))
    if part is not None and contains_source_span(part, said):
        whole = "\n".join((render_group("part_they_picked", (), escape(render_file_links(part))),
                           render_group("whole_message", (), whole)))
    if mark := call_mark(line.raw_json):
        whole = f"{mark} {whole}"
    return ContextBlock(
        name="quoted_message", attrs=(("author", "nora"), ("at", event_time(line.ts, now))),
        body=compose_body(whole),
    )


def _replying_to_block(ctx: TagContext, now: datetime) -> ContextBlock | None:
    """Use only resolved parent text because the quoting sender controls the inline quote."""
    quote = ctx.message.quote
    if quote is None:
        return None
    if quote.row_id is not None:
        return _portal_quote_block(ctx, now)
    # The SAME resolver `_transcript_block` uses, so the quoted text and the
    # `reply_to_number` pointer name one message rather than two (`_by_ts`).
    parent = _by_ts(ctx.transcript).get(quote.quoted_ts)
    if parent is None:
        return None
    author = "nora" if parent.is_nora else parent.person_id or sender_handle(parent.sender_id)
    return ContextBlock(
        name="quoted_message",
        attrs=(("author", author),),
        body=legacy_composed(escape(render_file_links(parent.body or ""))),
    )


def _asked_about_block(ctx: TagContext, now: datetime) -> ContextBlock | None:
    """What the person had open, as code resolved it; one that did not resolve says only why."""
    about, found = ctx.message.about, ctx.asked_about or AskedAbout(missing="unread")
    if about is None:
        return None
    if found.missing is not None:
        return ContextBlock(
            name="asked_about", attrs=(("kind", about.kind), ("status", "unavailable"),
                                       ("why", ABOUT_MISSING[found.missing])),
            body=compose_body(""), when_empty="self_close")
    record = (graph_handles({found.graph_id})[found.graph_id] if found.graph_id is not None
              else about.id)
    attrs = (
        ("kind", about.kind), ("record", record), ("form", found.form), ("state", found.state),
        ("by", found.by), ("owed_to", found.owed_to), ("subject", " ".join(found.subjects) or None),
        ("at", evidence_time(found.at, now) if found.at else None),
        ("due", evidence_time(found.due_at, now) if found.due_at else None),
    )
    return ContextBlock(
        name="asked_about", attrs=tuple((k, v) for k, v in attrs if v is not None),
        body=compose_body(escape(render_file_links(found.text or ""))), when_empty="self_close")


def _tag_block(ctx: TagContext, now: datetime, quote: str = "") -> ContextBlock:
    tagger = ctx.tagger
    # Tags and proactive events share this block. Its contents do not establish a
    # direct call; the occasion header says why the turn opened.
    attrs: tuple[tuple[str, str], ...] = (
        ("sender_id", tagger.person_id if tagger else sender_handle(ctx.message.sender_id)),
        ("room_id", shown_room(ctx)), ("at", event_time(ctx.message.timestamp, now)),
    )
    if ctx.message.quote:
        parent = (_by_ts(ctx.transcript).get(ctx.message.quote.quoted_ts)
                  if ctx.message.quote.row_id is None else next(
                      (row for row in ctx.transcript
                       if ctx.quoted is not None and row.id == ctx.quoted.id), None))
        if parent:
            attrs += (("reply_to_number", str(ctx.transcript.index(parent) + 1)),)
    return ContextBlock(
        name="message_to_consider", attrs=attrs,
        # Use the canonical warning because the framing gate cannot recognize paraphrases.
        body=compose_body(f"{quote}{escape(render_file_links(ctx.message.body))}"),
        when_empty="render",
    )


def engagement_floor(
    ctx: TagContext, *, display_name: str, tagger_name: str, context_window: int,
    now: datetime, catalogue: str, proactive_event: bool = False, due: bool = False,
) -> tuple[ContextBlock, ...]:
    """The declared room context for engagement passes."""
    clock = _now_line(now, None if proactive_event else ctx.computer).strip()
    directory = ctx.presence.directory if ctx.presence else ()
    if not directory:
        directory = (KnownRoom(ctx.message.platform, "", ctx.message.conversation_id, True,
                               "unknown"),)
    blocks = (
        render_tool_catalogue(catalogue) if catalogue else None,
        render_rooms(tuple(RoomLine(r) for r in directory), now=now, activity=False),
        _room_members_block(ctx),
        render_computer(ctx.computer) if not proactive_event else None,
        render_documents(replace(ctx.documents, room=_room_key(ctx)))
        if ctx.documents and (not proactive_event or due) else None,
        render_subagents(ctx.subagents) if not proactive_event else None,
        render_reads((_room_key(ctx),)),
        _presence_block(ctx),
        _transcript_block(ctx, display_name, now, context_window, due=due),
        _replying_to_block(ctx, now) if not proactive_event else None,
        _asked_about_block(ctx, now) if not proactive_event else None,
        _spoken_turn_block(ctx) if not proactive_event else None,
        ContextBlock("clock", compose_body(clock)),
        None if due else _tag_block(ctx, now),
    )
    return tuple(b for b in blocks if b is not None)


def engagement_prefill(header: str, *, context: str = "") -> list[dict]:
    return [
        _message("user", context + _context_header(header)),
        _message("assistant", CLOSING_LINE),
    ]
