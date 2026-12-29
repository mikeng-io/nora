"""Response tracking, source-health checks, and silence deviations over unit rollups."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise
from typing import Literal

from nora.domain.rollup_core import LineageEntry, message_lineage, room_key
from nora.domain.rollup_unit import Daybook

ResponseOutcome = Literal["open", "responded", "silent", "unanswered", "unknown"]

#: How long after her send an unquoted message answers it without naming her.
FOLLOW_WINDOW_SECONDS = 120.0

#: Words matched whole-word, case-insensitively after the follow window.
FOLLOW_NAMES: tuple[str, ...] = ("nora",)


@dataclass(frozen=True)
class SendFact:
    """One thing Nora sent in a unit room with resolved mentions and brief intent (None if
    unrecorded, never `tell`).
    """

    id: int
    room: str
    platform: str
    conversation_id: str
    ts: int
    named: tuple[str, ...] = ()
    intent: str | None = None
    #: The turn that delivered it (`raw_json` `tag_id`); None means its own turn.
    turn: str | None = None


@dataclass(frozen=True)
class ResponseEvidence:
    """One person's response to a send: reply, reaction, reply edit, or unquoted follow."""

    send_id: int
    person_id: str
    ts: int
    kind: Literal["reply", "reaction", "edit", "follow"]


@dataclass(frozen=True)
class FollowCandidate:
    """Exclude quotes of Nora because replies count separately. A mention of someone else or a
    quote of their message counts as directed elsewhere.
    """

    id: int
    person_id: str
    room: str
    ts: int
    names_nora: bool
    mentions_other: bool


def unquoted_follows(
    sends: Sequence[SendFact], candidates: Sequence[FollowCandidate], *,
    follow_window_ms: int,
) -> list[ResponseEvidence]:
    """Associate replies with sends within their windows. Start at the last part of a multipart
    turn and align intervening responses to it.
    """
    by_room: dict[str, list[SendFact]] = {}
    for s in sorted(sends, key=lambda x: (x.ts, x.id)):
        by_room.setdefault(s.room, []).append(s)
    last_of_turn: dict[tuple[str, str], SendFact] = {}
    for room, room_sends in by_room.items():
        for s in room_sends:
            last_of_turn[(room, s.turn or f"send:{s.id}")] = s
    out: list[ResponseEvidence] = []
    for c in sorted(candidates, key=lambda x: x.id):
        room_sends = by_room.get(c.room, [])
        i = bisect_left([s.ts for s in room_sends], c.ts)
        if i == 0:
            continue  # nothing of hers before it in this room
        latest = room_sends[i - 1]
        if not (
            c.names_nora
            or (c.ts - latest.ts <= follow_window_ms and not c.mentions_other)
        ):
            continue
        target = last_of_turn[(c.room, latest.turn or f"send:{latest.id}")]
        out.append(ResponseEvidence(
            send_id=target.id, person_id=c.person_id,
            ts=max(c.ts, target.ts), kind="follow",
        ))
    return out


@dataclass(frozen=True)
class Response:
    unit: str
    message_id: int
    platform: str
    conversation_id: str
    sent_ts: int
    replies: int
    reactions: int
    edits: int
    responders: tuple[str, ...]
    named_persons: tuple[str, ...]
    intent: str | None
    outcome: ResponseOutcome
    valid_from_ms: int
    valid_to_ms: int
    as_of_ms: int
    #: Unquoted follows counted in `responders`, never in `replies`.
    follows: int = 0

    @property
    def lineage(self) -> tuple[LineageEntry, ...]:
        return message_lineage(room_key(self.platform, self.conversation_id))


def responses(
    unit: str, sends: Sequence[SendFact], evidence: Sequence[ResponseEvidence], *,
    window_ms: int, as_of_ms: int,
    platform_up: Mapping[int, bool],
) -> list[Response]:
    """Keep a response window open until recorded evidence proves it elapsed. Count replies,
    reactions, edits and qualifying follows.
    """
    by_send: dict[int, list[ResponseEvidence]] = {}
    for e in evidence:
        by_send.setdefault(e.send_id, []).append(e)
    out: list[Response] = []
    for s in sorted(sends, key=lambda x: x.id):
        end = s.ts + window_ms
        inside = [e for e in by_send.get(s.id, ()) if s.ts <= e.ts <= end]
        replies = sum(1 for e in inside if e.kind == "reply")
        reacts = sum(1 for e in inside if e.kind == "reaction")
        edits = sum(1 for e in inside if e.kind == "edit")
        follows = sum(1 for e in inside if e.kind == "follow")
        expects = s.intent == "ask" or bool(s.named)
        outcome: ResponseOutcome
        if inside:
            outcome = "responded"
        elif end > as_of_ms:
            outcome = "open"
        elif not expects:
            outcome = "unanswered"
        elif platform_up.get(s.id, False):
            outcome = "silent"
        else:
            outcome = "unknown"
        out.append(Response(
            unit=unit, message_id=s.id, platform=s.platform,
            conversation_id=s.conversation_id, sent_ts=s.ts,
            replies=replies, reactions=reacts, edits=edits, follows=follows,
            responders=tuple(sorted({e.person_id for e in inside})),
            named_persons=tuple(sorted(set(s.named))), intent=s.intent,
            outcome=outcome, valid_from_ms=s.ts, valid_to_ms=end,
            # Newest answer or send itself, never the clock.
            as_of_ms=max((e.ts for e in inside), default=s.ts),
        ))
    return out


@dataclass(frozen=True)
class HealthRow:
    """One `source_health` row as the proof reads it."""

    source: str
    scope: str
    event: str
    outcome: str
    at_ms: int
    detail: str = ""


def polls_healthy(
    rows: Sequence[HealthRow], *, scope: str, start_ms: int, end_ms: int,
    max_gap_ms: int,
    require_preceding: bool = False,
) -> bool:
    """Successful polls cover the span with no gap greater than `max_gap_ms`."""
    polls = sorted(
        (r for r in rows if r.source == "presence" and r.event == "poll" and r.scope == scope),
        key=lambda r: r.at_ms,
    )
    inside = [r for r in polls if start_ms <= r.at_ms <= end_ms]
    if not inside or any(r.outcome != "ok" for r in inside):
        return False
    before = [r for r in polls if r.at_ms < start_ms]
    if require_preceding and (not before or before[-1].outcome != "ok"):
        return False
    after = [r for r in polls if r.at_ms > end_ms]
    edge_start = before[-1].at_ms if before and before[-1].outcome == "ok" else inside[0].at_ms
    edge_end = after[0].at_ms if after and after[0].outcome == "ok" else inside[-1].at_ms
    points = [edge_start, *(r.at_ms for r in inside), edge_end]
    if points[0] - start_ms > max_gap_ms or end_ms - points[-1] > max_gap_ms:
        return False
    return all(b - a <= max_gap_ms for a, b in pairwise(points))


def adapter_up(
    rows: Sequence[HealthRow], *, platform: str, start_ms: int, end_ms: int,
    require_preceding: bool = False,
) -> bool:
    """An `up` reading covers the start and no reading reports an outage inside."""
    mine = sorted(
        (r for r in rows if r.source == platform and (
            r.scope == "" if require_preceding else r.event == "transition"
        )),
        key=lambda r: r.at_ms,
    )
    before = [r for r in mine if r.at_ms < start_ms or (
        not require_preceding and r.at_ms == start_ms
    )]
    if not before or before[-1].outcome != "up":
        return False
    return all(r.outcome == "up" for r in mine if before[-1].at_ms < r.at_ms <= end_ms)


@dataclass(frozen=True)
class Deviation:
    """A person's pattern broke: `anomaly` (stay rhythm) or `silence` (consecutive silent days)."""

    unit: str
    person_id: str
    kind: Literal["anomaly", "silence"]
    start_ms: int
    end_ms: int
    detail: str = ""

    @property
    def ref(self) -> str:
        return f"deviation|{self.kind}|{self.person_id}|{self.start_ms}"


def _only_social(book: Daybook) -> bool:
    return bool(book.items_posted) and not (
        book.stays or book.colocation_ms or book.outings or book.rooms
        or book.messages or book.reactions
    )


def silent_runs(
    books: Sequence[Daybook], *, person_id: str, days: int, through_date: str,
) -> list[tuple[str, str]]:
    """Count completed local days only. Social activity alone cannot establish when observation
    of chat silence began.
    """
    mine = {b.local_date: b for b in books if b.person_id == person_id}
    anchored = [day for day, b in mine.items() if not _only_social(b)]
    if not anchored:
        return []
    first = date.fromisoformat(min(anchored))
    last = date.fromisoformat(through_date) - timedelta(days=1)
    runs: list[tuple[str, str]] = []
    streak: list[date] = []
    d = first
    while d <= last:
        book = mine.get(d.isoformat())
        if book is None or book.silent:
            streak.append(d)
            if len(streak) == days:
                runs.append((streak[0].isoformat(), streak[-1].isoformat()))
        else:
            streak = []
        d += timedelta(days=1)
    return runs
