"""Mark every recorded input in a unit window as new through the live stimulus writers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping, Set
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

import nora.memory as memory
from nora.analytics.composition import _subjects_from_identity, _units_from_policy
from nora.analytics.units import PersonScope
from nora.config import AnalyticsConfig
from nora.domain.cues import graph_item_cues
from nora.domain.graph_stimuli import EmissionPolicy, GraphStimulus
from nora.domain.lineage import room_key
from nora.domain.models import NormalizedMessage, Quote, parse_mentions_json, parse_tags_everyone
from nora.domain.social_stream import HIDING_STATES
from nora.infra.sql.activity_schema import EVENT as ACTIVITY_EVENT
from nora.infra.sql.cognitive_graph_schema import (
    DISPUTE,
    EDGE,
    FORGET_REQUEST,
    GRAPH_STIMULUS,
    INTENTION,
    MEDIA_ITEM,
    NORA_ACT_OUTCOME,
    REGISTRY,
    WATCH_RESULT,
)
from nora.infra.sql.graph_revocations import graph_visible, visible_message_parent
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.held_media import social_item_hidden
from nora.infra.sql.item_registration import (
    SqlItemRegistration,
    emission_names,
    item_stimulus,
    message_graph_cues,
    raise_item_stimulus,
)
from nora.infra.sql.media_items import _raise_stimuli as raise_media_stimuli
from nora.infra.sql.rollups import UnitRooms
from nora.infra.sql.schema import (
    FETCHED_PAGES,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    PLATFORM_OBSERVATION,
    SOCIAL_ITEM,
    SOCIAL_ITEM_COUNT,
    SOCIAL_ITEM_STATE,
    SOCIAL_PERCEPTION,
    SOCIAL_POLL,
)
from nora.infra.sql.social_item_writes import SocialItemWrites, read_something
from nora.subject.eval_evidence import EvidenceError
from nora.subject.obtain import Subject
from nora.subject.window_presence import at_clock, mark_presence_events

NOT_REPLAYED_KINDS: tuple[str, ...] = ("aggregate_crossing", "absence")

_HANDLED_ITEM_SOURCES = frozenset({
    "messages", "media_item", "message_edit", "message_reaction", "message_delete",
    "platform_observation", "social_item", "social_item_count", "social_item_state",
    "social_poll", "presence_event", "forget_request", "dispute", "fetched_pages",
    "watch_result", "nora_act_outcome", "activity_event",
})
_NON_STIMULATING_SOURCES = frozenset({
    "nora_act", "nora_pass_output", "computer_events", "tool_call_log", "intention_stop",
})
_KNOWN_ITEM_SOURCES = _HANDLED_ITEM_SOURCES | _NON_STIMULATING_SOURCES
#: Arrivals that already have a stimulus, of whatever kind, by graph id and occurrence.
Announced = Set[tuple[str, str]]
_NOBODY: Announced = frozenset()
#: Later than any item, so that one with a wrong clock isn't left out of the gap.
_FOREVER = datetime(9999, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class MarkedWindow:
    """Counts of stimuli raised across `(since, until]` and kinds omitted from replay."""

    unit: str
    since: datetime
    until: datetime
    counts: Mapping[str, int]
    not_replayed: tuple[str, ...] = NOT_REPLAYED_KINDS


def _event_time(table: sa.Table) -> Any:
    if table is ACTIVITY_EVENT:  # Dated by what was played, raised when it was seen.
        return table.c.asserted_at
    return sa.func.coalesce(table.c.occurred_at, table.c.asserted_at)


def _in_window(table: sa.Table, since: datetime, until: datetime) -> Any:
    at = _event_time(table)
    return sa.and_(at > since, at <= until)


async def _reject_unknown_sources(conn: AsyncConnection, unit: str) -> None:
    """Fail closed when the unit's registry holds an item source no window writer handles."""
    r = REGISTRY.c
    found = set(await conn.scalars(sa.select(r.table_name).where(
        r.unit == unit, r.kind == "item", r.state == "live",
    ).distinct()))
    unknown = sorted(src for src in found if src not in _KNOWN_ITEM_SOURCES)
    if unknown:
        raise EvidenceError(f"unsupported window input source: {', '.join(unknown)}")


async def _messages(
    conn: AsyncConnection, *, unit: str, since: datetime, until: datetime,
    self_ids: Callable[[str], frozenset[str]],
) -> AsyncIterator[tuple[int, GraphStimulus]]:
    m = MESSAGES.c
    rows = (await conn.execute(sa.select(
        m.id, m.graph_id, m.platform, m.conversation_id, m.conversation_type,
        m.sender_id, m.sender_name, m.ts, m.body, m.mentions_json, m.raw_json, m.quoted_ts,
        m.is_nora, m.person_id, m.origin_room, _event_time(MESSAGES).label("at"),
    ).where(
        m.unit == unit, visible_message_parent(), _in_window(MESSAGES, since, until),
    ).order_by(_event_time(MESSAGES), m.id))).all()
    for row in rows:
        if row.graph_id is None:
            raise EvidenceError("messages: live window row is missing graph_id")
        own = bool(row.is_nora)
        quote = Quote("", "", int(row.quoted_ts)) if row.quoted_ts is not None else None
        msg = NormalizedMessage(
            row.platform, row.conversation_id, row.conversation_type or "group",
            row.sender_id, row.sender_name or "", int(row.ts), row.body or "", {},
            quote=quote, mentions=parse_mentions_json(row.mentions_json) or frozenset(),
            tags_everyone=parse_tags_everyone(row.raw_json) is True,
        )
        cues = () if own else await message_graph_cues(conn, msg, self_ids(row.platform))
        stimulus = item_stimulus(
            MESSAGES.name, unit=unit, graph_id=row.graph_id, at=row.at,
            room=row.origin_room or room_key(row.platform, row.conversation_id),
            identity=row.person_id, cues=cues, own=own, platform=row.platform,
        )
        if stimulus is not None:
            yield row.id, stimulus


async def _media_rows(
    conn: AsyncConnection, *, unit: str, since: datetime, until: datetime,
) -> list[Any]:
    mi = MEDIA_ITEM.c
    rows = (await conn.execute(sa.select(mi.message_id, mi.unit, mi.graph_id).where(
        mi.unit == unit, mi.state == "live", mi.graph_id.is_not(None),
        graph_visible(MEDIA_ITEM), _in_window(MEDIA_ITEM, since, until),
    ).order_by(_event_time(MEDIA_ITEM), mi.message_id, mi.graph_id))).all()
    return list(rows)


async def _edits(
    conn: AsyncConnection, *, unit: str, since: datetime, until: datetime,
    self_ids: Callable[[str], frozenset[str]],
) -> AsyncIterator[tuple[int, GraphStimulus]]:
    e, m = MESSAGE_EDIT.c, MESSAGES.c
    rows = (await conn.execute(sa.select(
        e.id, e.graph_id, e.body, e.mentions_json, e.raw_json, e.ts, e.origin_room,
        _event_time(MESSAGE_EDIT).label("at"),
        m.id.label("parent_id"), m.platform, m.conversation_id, m.conversation_type,
        m.sender_id, m.sender_name, m.person_id, m.is_nora,
    ).select_from(MESSAGE_EDIT.outerjoin(MESSAGES, m.id == e.message_id)).where(
        e.unit == unit, e.state == "live", graph_visible(MESSAGE_EDIT),
        _in_window(MESSAGE_EDIT, since, until),
    ).order_by(_event_time(MESSAGE_EDIT), e.id))).all()
    for row in rows:
        if row.graph_id is None or row.parent_id is None:
            raise EvidenceError("message_edit: window row is missing graph_id or parent message")
        own = bool(row.is_nora)
        msg = NormalizedMessage(
            row.platform, row.conversation_id, row.conversation_type or "group",
            row.sender_id, row.sender_name or "", int(row.ts), row.body or "", {},
            mentions=parse_mentions_json(row.mentions_json) or frozenset(),
            tags_everyone=parse_tags_everyone(row.raw_json) is True,
        )
        cues = () if own else await message_graph_cues(conn, msg, self_ids(row.platform))
        stimulus = item_stimulus(
            MESSAGE_EDIT.name, unit=unit, graph_id=row.graph_id, at=row.at,
            room=row.origin_room or room_key(row.platform, row.conversation_id),
            identity=row.person_id, cues=cues, own=own, platform=row.platform,
        )
        if stimulus is not None:
            yield row.id, stimulus


async def _touches(
    conn: AsyncConnection, table: sa.Table, *, unit: str, since: datetime, until: datetime,
    self_ids: Callable[[str], frozenset[str]],
) -> AsyncIterator[tuple[int, GraphStimulus]]:
    t, m = table.c, MESSAGES.c
    rows = (await conn.execute(sa.select(
        t.id, t.graph_id, t.sender_id, t.person_id, t.origin_room,
        _event_time(table).label("at"),
        m.id.label("parent_id"), m.platform, m.conversation_id, m.conversation_type,
    ).select_from(table.outerjoin(MESSAGES, m.id == t.message_id)).where(
        t.unit == unit, t.state == "live", graph_visible(table),
        _in_window(table, since, until),
    ).order_by(_event_time(table), t.id))).all()
    for row in rows:
        if row.graph_id is None or row.parent_id is None:
            raise EvidenceError(f"{table.name}: window row is missing graph_id or parent message")
        own = row.sender_id in self_ids(row.platform)
        cues = graph_item_cues(None, addressed=(row.conversation_type == "dm"))
        stimulus = item_stimulus(
            table.name, unit=unit, graph_id=row.graph_id, at=row.at,
            room=row.origin_room or room_key(row.platform, row.conversation_id),
            identity=row.person_id, cues=cues, own=own, platform=row.platform,
        )
        if stimulus is not None:
            yield row.id, stimulus


async def _chat_inputs(
    conn: AsyncConnection, *, unit: str, since: datetime, until: datetime,
    self_ids: Callable[[str], frozenset[str]],
) -> AsyncIterator[tuple[str, list[tuple[int, GraphStimulus]]]]:
    args: dict[str, Any] = {"unit": unit, "since": since, "until": until, "self_ids": self_ids}
    yield MESSAGES.name, [row async for row in _messages(conn, **args)]
    yield MESSAGE_EDIT.name, [row async for row in _edits(conn, **args)]
    for table in (MESSAGE_REACTION, MESSAGE_DELETE):
        yield table.name, [row async for row in _touches(conn, table, **args)]


async def chat_stimuli(
    conn: AsyncConnection, *, unit: str, since: datetime, until: datetime,
    self_ids: Callable[[str], frozenset[str]],
) -> list[GraphStimulus]:
    """Preview chat stimuli without writes. Media inherit the parent message's cue and clock."""
    pending: list[GraphStimulus] = []
    async for source, inputs in _chat_inputs(
        conn, unit=unit, since=since, until=until, self_ids=self_ids,
    ):
        pending.extend(stimulus for _, stimulus in inputs)
        if source == MESSAGES.name:
            parents = dict(inputs)
            for row in await _media_rows(conn, unit=unit, since=since, until=until):
                if parent := parents.get(row.message_id):
                    pending.append(replace(parent, source=MEDIA_ITEM.name, graph_id=row.graph_id))
    return pending


async def _mark_plain_source(
    conn: AsyncConnection, table: sa.Table, *, unit: str, since: datetime, until: datetime,
    emission: EmissionPolicy, with_room: bool = True, announced: Announced = _NOBODY,
    current: tuple[sa.ColumnElement[bool], ...] = (),
) -> int:
    c = table.c
    rows = (await conn.execute(sa.select(
        c.graph_id, c.origin_room, c.identities, _event_time(table).label("at"),
        *emission_names(table),
    ).where(
        c.unit == unit, c.state == "live", graph_visible(table),
        _in_window(table, since, until), *current,
    ).order_by(_event_time(table), c.graph_id))).all()
    count = 0
    for row in rows:
        if row.graph_id is None:
            raise EvidenceError(f"{table.name}: live window row is missing graph_id")
        if (row.graph_id, "") in announced:
            continue
        identity = next(iter(row.identities or ()), None)
        if await raise_item_stimulus(
            conn, table.name, unit=unit, graph_id=row.graph_id, at=row.at,
            room=row.origin_room if with_room else None, identity=identity,
            platform=row.platform, event_kind=row.event_kind, emission=emission,
        ):
            count += 1
    return count


async def _mark_social_items(
    conn: AsyncConnection, engine: AsyncEngine, *, unit: str, since: datetime, until: datetime,
    opted_out: Set[str], registration: SqlItemRegistration, announced: Announced = _NOBODY,
    now: bool = False,
) -> int:
    """`now` also leaves out posts removed at the source or by someone opted out since."""
    s = SOCIAL_ITEM.c
    current = (
        (~social_item_hidden(s.network, s.item_id), s.person.not_in(sorted(opted_out)))
        if now else ()
    )
    rows = (await conn.execute(sa.select(
        s.graph_id, s.person, s.caption, s.network, s.source_kind,
        _event_time(SOCIAL_ITEM).label("at"),
    ).where(
        s.unit == unit, s.state == "live", graph_visible(SOCIAL_ITEM),
        _in_window(SOCIAL_ITEM, since, until), *current,
    ).order_by(_event_time(SOCIAL_ITEM), s.id))).all()
    count = 0
    for row in rows:
        if row.graph_id is None:
            raise EvidenceError("social_item: live window row is missing graph_id")
        if (row.graph_id, "") in announced:
            continue
        if await raise_item_stimulus(
            conn, SOCIAL_ITEM.name, unit=unit, graph_id=row.graph_id, at=row.at,
            identity=row.person, cues=graph_item_cues(row.caption), platform=row.network,
            event_kind=row.source_kind, emission=registration.emission,
        ):
            count += 1
    # The first reading of any medium of a post inside the window raises `media_reading`.
    p = SOCIAL_PERCEPTION.c
    first_ok = (
        sa.select(p.network, p.item_id, sa.func.min(p.recorded_at).label("landed"))
        .where(read_something())
        .group_by(p.network, p.item_id)
        .subquery()
    )
    readings = (await conn.execute(sa.select(
        first_ok.c.network, first_ok.c.item_id, first_ok.c.landed,
        sa.func.array_agg(s.graph_id).label("posts"),
    ).join(SOCIAL_ITEM, sa.and_(
        s.unit == unit, s.network == first_ok.c.network, s.item_id == first_ok.c.item_id,
    )).where(
        first_ok.c.landed > since, first_ok.c.landed <= until, *current,
    ).group_by(
        first_ok.c.landed, first_ok.c.network, first_ok.c.item_id,
    ).order_by(first_ok.c.landed, first_ok.c.network, first_ok.c.item_id))).all()
    if readings:
        writes = SocialItemWrites(engine, opted_out=opted_out, registration=registration)
        for reading in readings:
            if all((post, "media_reading") in announced for post in reading.posts):
                continue
            async with at_clock(conn, reading.landed) as clocked:
                count += await writes._raise_reading(
                    clocked, reading.network, reading.item_id, reading.landed, unit=unit,
                )
    return count


async def _mark_disputes(
    conn: AsyncConnection, *, unit: str, since: datetime, until: datetime,
    announced: Announced = _NOBODY,
) -> int:
    d = DISPUTE.c
    rows = (await conn.execute(sa.select(
        d.graph_id, d.author, d.claim_id, d.origin_room, _event_time(DISPUTE).label("at"),
    ).where(
        d.unit == unit, d.state == "live", graph_visible(DISPUTE),
        _in_window(DISPUTE, since, until),
    ).order_by(_event_time(DISPUTE), d.id))).all()
    count = 0
    for row in rows:
        if row.graph_id is None:
            raise EvidenceError("dispute: live window row is missing graph_id")
        if (row.graph_id, "") in announced:
            continue
        if await raise_item_stimulus(
            conn, DISPUTE.name, unit=unit, graph_id=row.graph_id, at=row.at,
            room=row.origin_room, identity=row.author,
        ):
            count += 1
        async with at_clock(conn, row.at) as clocked:
            if await memory.wire.raise_dispute_dependency(
                clocked, unit=unit, claim_id=row.claim_id, dispute_id=row.graph_id,
                at=row.at, room=row.origin_room,
            ):
                count += 1
    return count


async def _mark_watch_results(
    conn: AsyncConnection, *, unit: str, since: datetime, until: datetime,
    announced: Announced = _NOBODY,
) -> int:
    w, e, i = WATCH_RESULT.c, EDGE.c, INTENTION.c
    triggered = sa.func.coalesce(i.trigger["kind"].astext == "condition", False)
    rows = (await conn.execute(sa.select(
        w.graph_id, w.origin_room, _event_time(WATCH_RESULT).label("at"),
        triggered.label("triggered"),
    ).select_from(WATCH_RESULT.outerjoin(
        EDGE, (e.id == w.watch_edge) & (e.unit == w.unit),
    ).outerjoin(INTENTION, (i.id == e.src_id) & (i.unit == e.unit))).where(
        w.unit == unit, w.state == "live", graph_visible(WATCH_RESULT),
        _in_window(WATCH_RESULT, since, until),
    ).order_by(_event_time(WATCH_RESULT), w.id))).all()
    count = 0
    for row in rows:
        if row.graph_id is None:
            raise EvidenceError("watch_result: live window row is missing graph_id")
        if (row.graph_id, "") in announced:
            continue
        await memory.wire.raise_watch_changed(
            conn, unit=unit, graph_id=row.graph_id, at=row.at, room=row.origin_room,
            triggered=row.triggered,
        )
        count += 1
    return count


async def _mark_failed_acts(
    conn: AsyncConnection, *, unit: str, since: datetime, until: datetime,
    announced: Announced = _NOBODY,
) -> int:
    o = NORA_ACT_OUTCOME.c
    rows = (await conn.execute(sa.select(
        o.graph_id, o.origin_room, o.identities, o.verdict,
        _event_time(NORA_ACT_OUTCOME).label("at"),
    ).where(
        o.unit == unit, o.state == "live", graph_visible(NORA_ACT_OUTCOME),
        _in_window(NORA_ACT_OUTCOME, since, until),
    ).order_by(_event_time(NORA_ACT_OUTCOME), o.id))).all()
    count = 0
    for row in rows:
        if row.graph_id is None:
            raise EvidenceError("nora_act_outcome: live window row is missing graph_id")
        if (row.graph_id, "") in announced:
            continue
        identity = next(iter(row.identities or ()), None)
        if await raise_item_stimulus(
            conn, NORA_ACT_OUTCOME.name, unit=unit, graph_id=row.graph_id, at=row.at,
            room=row.origin_room, identity=identity, failed=(row.verdict == "failed"),
        ):
            count += 1
    return count


async def _mark_recorded(
    conn: AsyncConnection, engine: AsyncEngine, *, unit: str, since: datetime, until: datetime,
    registration: SqlItemRegistration, self_ids: Callable[[str], frozenset[str]],
    opted_out: Set[str], announced: Announced = _NOBODY, now: bool = False,
) -> dict[str, int]:
    """Raise the stimuli of every stored input but the presence events. Count them by source."""
    emission = registration.emission
    counts: dict[str, int] = {}
    window: dict[str, Any] = {"unit": unit, "since": since, "until": until}
    marking: dict[str, Any] = {**window, "announced": announced}
    plain: dict[str, Any] = {**marking, "emission": emission}
    await _reject_unknown_sources(conn, unit)
    async for source, inputs in _chat_inputs(conn, self_ids=self_ids, **window):
        new = [s for _, s in inputs if (s.graph_id, s.occurrence) not in announced]
        counts[source] = len(new)
        for stimulus in new:
            await SqlGraphStimuli.append_in(conn, stimulus)
    media = [
        row for row in await _media_rows(conn, **window) if (row.graph_id, "") not in announced
    ]
    counts["media_item"] = await raise_media_stimuli(conn, media)
    counts["platform_observation"] = await _mark_plain_source(conn, PLATFORM_OBSERVATION, **plain)
    counts["social_item"] = await _mark_social_items(
        conn, engine, opted_out=opted_out, registration=registration, now=now, **marking,
    )
    for table in (SOCIAL_ITEM_COUNT, SOCIAL_ITEM_STATE, SOCIAL_POLL, FORGET_REQUEST):
        counts[table.name] = await _mark_plain_source(
            conn, table, with_room=False, current=_still_there(table, opted_out) if now else (),
            **plain,
        )
    counts["activity_event"] = await _mark_plain_source(
        conn, ACTIVITY_EVENT, with_room=False, current=(ACTIVITY_EVENT.c.stimulates,), **plain,
    )
    counts["dispute"] = await _mark_disputes(conn, **marking)
    counts["fetched_pages"] = await _mark_plain_source(conn, FETCHED_PAGES, **plain)
    counts["watch_result"] = await _mark_watch_results(conn, **marking)
    counts["nora_act_outcome"] = await _mark_failed_acts(conn, **marking)
    return counts


def _still_there(table: sa.Table, opted_out: Set[str]) -> tuple[sa.ColumnElement[bool], ...]:
    """A post's counts and states once it is gone, or of someone who has opted out since."""
    c, s = table.c, SOCIAL_ITEM.c
    if table is SOCIAL_POLL:
        return (c.person.not_in(sorted(opted_out)),)
    if table not in (SOCIAL_ITEM_COUNT, SOCIAL_ITEM_STATE):
        return ()
    opted = sa.exists().where(
        s.network == c.network, s.item_id == c.item_id, s.person.in_(sorted(opted_out)),
    )
    still = ~social_item_hidden(c.network, c.item_id)
    # A state that removes its post is news of the removal; any other state waits on the post.
    if table is SOCIAL_ITEM_STATE:
        return (~opted, sa.or_(c.source_state.in_(HIDING_STATES), still))
    return (~opted, still)


async def mark_gap(
    conn: AsyncConnection, engine: AsyncEngine, *, unit: str, since: datetime,
    registration: SqlItemRegistration, self_ids: Callable[[str], frozenset[str]],
    opted_out: Set[str],
) -> dict[str, int]:
    """Raise a stimulus for each input of `unit` after `since` that has none yet.

    A stimulus is the record of who works an input, so one that is there is left alone, whatever
    its kind. No presence event is made: production keeps no record of what proves one.
    """
    if since.utcoffset() is None:
        raise EvidenceError("the gap requires an aware instant")
    s = GRAPH_STIMULUS.c
    announced = frozenset(
        (row.graph_id, row.occurrence) for row in await conn.execute(
            sa.select(s.graph_id, s.occurrence).where(s.unit == unit),
        )
    )
    return await _mark_recorded(
        conn, engine, unit=unit, since=since, until=_FOREVER, registration=registration,
        self_ids=self_ids, opted_out=opted_out, announced=announced, now=True,
    )


async def mark_unit_window(
    engine: AsyncEngine, *, unit: str, since: datetime, until: datetime,
    registration: SqlItemRegistration, self_ids: Callable[[str], frozenset[str]],
    analytics_cfg: AnalyticsConfig, unit_rooms: UnitRooms,
    people: Mapping[str, PersonScope], opted_out: Set[str] = frozenset(),
) -> MarkedWindow:
    """Raise every stimulus production would raise for `unit` inputs in `(since, until]`."""
    if since.utcoffset() is None or until.utcoffset() is None or until <= since:
        raise EvidenceError("window requires aware instants with since < until")
    async with engine.begin() as conn:
        counts = await _mark_recorded(
            conn, engine, unit=unit, since=since, until=until, registration=registration,
            self_ids=self_ids, opted_out=opted_out,
        )
        presence = await mark_presence_events(
            conn, registration, unit=unit, members=unit_rooms.members,
            since_ms=int(since.timestamp() * 1000), until_ms=int(until.timestamp() * 1000),
            gap_ms=int(analytics_cfg.health_max_poll_gap_seconds * 1000),
            radius_m=analytics_cfg.stay_radius_m,
            min_dwell_ms=int(analytics_cfg.stay_min_dwell_seconds * 1000),
            people=people, until=until,
        )
        counts["presence_event"] = presence.count
    not_replayed = (
        (*NOT_REPLAYED_KINDS, "presence_event") if presence.not_replayed
        else NOT_REPLAYED_KINDS
    )
    return MarkedWindow(
        unit=unit, since=since, until=until, counts=counts, not_replayed=not_replayed,
    )


def _subject_analytics_scope(subject: Subject) -> tuple[UnitRooms, dict[str, PersonScope]]:
    """Build unit rooms and person scopes using production's analytics composition helpers."""
    policy = subject.deps.config_reload.policy
    persons = subject.deps.persons
    unit_rooms = next(
        (u for u in _units_from_policy(policy, persons) if u.unit == subject.unit),
        UnitRooms(subject.unit, (), (), {}),
    )
    people = {
        entry.subject_id: PersonScope(
            subject=entry.subject_id,
            circles=entry.circle_ids,
            former_ids=tuple(pid for pid in entry.person_ids if pid != entry.subject_id),
        )
        for entry in _subjects_from_identity(persons)
    }
    return unit_rooms, people


async def mark_window(
    engine: AsyncEngine, subject: Subject, *, since: datetime, until: datetime,
) -> MarkedWindow:
    """Mark every recorded input for `subject`'s unit in `(since, until]`."""
    registration = subject.deps.record_store._engine.get_execution_options().get(
        "item_registration")
    if registration is None:
        raise EvidenceError("subject engine carries no item_registration")
    unit_rooms, people = _subject_analytics_scope(subject)
    return await mark_unit_window(
        engine,
        unit=subject.unit,
        since=since,
        until=until,
        registration=registration,
        self_ids=lambda platform: subject.deps.registry.identity_for(platform).aliases,
        analytics_cfg=subject.cfg.analytics,
        unit_rooms=unit_rooms,
        people=people,
        opted_out=subject.deps.persons.social_off_ids(),
    )
