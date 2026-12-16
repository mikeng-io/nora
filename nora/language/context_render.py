"""Shared context builders: canonical typed input, one format per source."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from itertools import groupby

from nora.domain.blocks import (
    ContextBlock,
    render_elements,
    render_group,
    render_messages,
    speaker_name,
)
from nora.domain.composed import compose_body
from nora.domain.context_data import MembersView, RoomLine, TranscriptLine
from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.domain.prompt import age, ago, event_time, stamp
from nora.domain.quote_window import first_by_ts


def render_members(view: MembersView, *, now: datetime | None = None) -> ContextBlock:
    people = render_elements(
        () if view.unavailable else sorted(view.people, key=lambda p: p.person_id),
        tag="person",
        attrs=lambda p, _: (
            ("id", p.person_id), ("name", p.name),
            ("aliases", ", ".join(sorted(p.aliases)) or None),
        ),
        body=lambda _: "",
    )
    last_seen = ""
    if view.last_seen is None:
        last_seen = render_group("last_seen", (("status", "unavailable"),), "")
    elif now is not None:
        last_seen = render_elements(
            view.last_seen, tag="last_seen",
            attrs=lambda pair, _: (("person", pair[0]), ("at", stamp(pair[1].ts, now)),
                                   ("address", pair[1].address)),
            body=lambda _: "",
        )
    return ContextBlock(
        name="members",
        body=compose_body("\n".join(filter(None, (people, last_seen)))),
        attrs=(
            ("room", view.room),
            ("source", "identity and room roster"),
            *((("binding", view.binding),) if view.binding else ()),
            *((("status", "unavailable"),) if view.unavailable else ()),
            *((("unnamed", str(view.unnamed)),) if view.unnamed else ()),
        ),
        when_empty="self_close",
    )


def render_rooms(rooms: Sequence[RoomLine], *, now: datetime, withheld: int = 0) -> ContextBlock:
    return ContextBlock(
        name="rooms",
        body=compose_body(
            render_elements(
                rooms,
                tag="room",
                attrs=lambda x, _: (
                    ("id", f"{x.room.platform}:{x.room.conversation_id}"),
                    ("name", x.room.label or f"{x.room.platform}:{x.room.conversation_id}"),
                    ("platform", x.room.platform),
                    ("purpose", x.room.description),
                    (
                        "activity",
                        "unavailable"
                        if x.activity_unavailable
                        else age(x.last_ms, now)
                        if x.last_ms is not None
                        else "none on record",
                    ),
                ),
                body=lambda _: "",
            )
        ),
        attrs=(("withheld", str(withheld)),) if withheld else (),
        when_empty="self_close",
    )


def transcript_rows(
    rows: Sequence[TranscriptLine],
    *,
    display_name: str,
    now: datetime,
    stable: bool = False,
) -> str:
    observed = event_time if stable else age
    # A quote timestamp is meaningful within its source room only.
    def room_scope(line: TranscriptLine) -> str:
        return f"{line.platform}:{line.conversation_id}" if line.platform else line.room

    # Messages from several rooms are shown one room at a time, each group
    # named once on its `<room>`, the shape members and documents use.
    order: dict[str, int] = {}
    for line in rows:
        order.setdefault(line.room, len(order))
    rows = sorted(rows, key=lambda line: order[line.room])
    room_rows: dict[str, list[TranscriptRow]] = {}
    for line in rows:
        room_rows.setdefault(room_scope(line), []).append(line.row)
    by_room_ts = {room: first_by_ts(group) for room, group in room_rows.items()}
    indexes = {line.row.id: i for i, line in enumerate(rows, 1)}

    def parent(line: TranscriptLine) -> int | None:
        row = line.row
        hit = (
            by_room_ts.get(room_scope(line), {}).get(row.quoted_ts)
            if row.quoted_ts is not None
            else None
        )
        n = indexes.get(hit.id) if hit is not None else None
        return n if n is not None and n < indexes[row.id] else None

    def messages(group: Sequence[TranscriptLine], start: int) -> str:
        return render_messages(
            group,
            start=start, stable=stable,
            speaker=lambda x: (
                display_name if x.row.is_nora
                else speaker_name(x.row.person_name, x.row.sender_name)
            ),
            body=lambda x: x.row.body,
            timestamp=lambda x: x.row.ts,
            replying_to=parent,
            now=now,
            edited=lambda x: x.row.edit.ts if x.row.edit else None,
            was=lambda x: x.row.edit.was if x.row.edit else None,
            turn=lambda x: x.row.turn_handle,
            reactions=lambda x: x.row.reactions.label if x.row.reactions else None,
            reactions_observed=lambda x: (
                f"{x.row.reactions.coverage} {observed(x.row.reactions.observed_at, now)}"
                if x.row.reactions is not None and x.row.reactions.observed_at is not None
                else None
            ),
            extra=lambda x: (
                ("author_id", "nora" if x.row.is_nora else x.row.person_id or "unknown"),
                ("record_to_cite", x.item),
                (
                    "delivery",
                    (
                        "delivered" if x.row.delivery_status is DeliveryStatus.SENT
                        else "not delivered"
                    )
                    if x.row.is_nora
                    else None,
                ),
            ),
        )

    if not any(line.room for line in rows):
        return messages(rows, 1)
    out, start = [], 1
    for room, group in groupby(rows, key=lambda line: line.room):
        shown = tuple(group)
        out.append(render_group("room", (("name", room or None),), messages(shown, start)))
        start += len(shown)
    return "\n".join(out)


def render_transcript(
    rows: Sequence[TranscriptLine],
    *,
    display_name: str,
    now: datetime,
    not_listed: int = 0,
    withheld: int = 0,
    read_limited: int = 0,
) -> ContextBlock:
    return ContextBlock(
        name="transcript",
        body=compose_body(
            transcript_rows(
                rows,
                display_name=display_name,
                now=now,
            )
        ),
        attrs=(
            ("not_listed", str(not_listed)),
            ("withheld", str(withheld)),
            ("source", "recorded messages"),
            ("read_limited_rooms", str(read_limited)),
        ),
        when_empty="self_close",
    )


def render_clock(
    *, now: datetime, last_session_ms: int | None, report_first_look: bool = True,
) -> ContextBlock:
    from nora.domain.prompt import escape

    since = (
        (" This is your first look at this group." if report_first_look else "")
        if last_session_ms is None
        else f" You last looked at this group {ago(int(now.timestamp() * 1000) - last_session_ms)}."
    )
    return ContextBlock(
        name="clock",
        body=compose_body(
            escape(
                f"It is {now:%Y-%m-%d %a %H:%M} "
                f"({getattr(now.tzinfo, 'key', None) or now.tzname()}).{since}"
            )
        ),
        attrs=(("as_of", now.isoformat(timespec="seconds")),),
    )


def render_reads(
    bindings: Sequence[tuple[str, str]], *, whole_unit: bool = False,
) -> ContextBlock:
    return ContextBlock(
        name="what_you_can_read",
        body=compose_body(
            render_elements(
                bindings,
                tag="readable_room",
                attrs=lambda x, _: (
                    (("room", x[1]),) if whole_unit else (("room_id", x[0]), ("room_name", x[1]))
                ),
                body=lambda _: "",
            )
        ),
        attrs=(("scope", "whole_group"),) if whole_unit else (),
        when_empty="self_close",
    )
