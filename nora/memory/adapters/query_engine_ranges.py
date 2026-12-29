"""Candidate paths keyed by a reached row, an identity or a room."""

from collections.abc import Collection, Iterable, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from functools import cache, lru_cache
from itertools import groupby
from typing import Any
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.audience import NOTICE_AUDIENCES
from nora.domain.first_account import PrivateChat
from nora.domain.time_text import ZONE
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    EDGE,
    GRAPH_DEED,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    INTENTION_STOP,
    INTENTION_VERDICT,
    LESSON_TALLY,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.graph_revocations import graph_visible, visible_message_parent
from nora.infra.sql.graph_time_schema import row_time
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import (
    MESSAGES,
    METADATA,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_COLOCATION,
    ROLLUP_OUTING,
)
from nora.memory.adapters.condition_sources import ConditionSources
from nora.memory.adapters.query_engine_told import _stands
from nora.memory.domain.conditions import OwnDelivery
from nora.memory.domain.exchanges import EXCHANGE_GAP_MS
from nora.memory.domain.matters import MATTERS, PLAN, SILENT_FOR
from nora.memory.domain.registration import ITEM_SOURCES


def _about_items(
    unit: str,
    subject_ids: tuple[str, ...],
    identities: tuple[str, ...],
    since: datetime,
    until: datetime,
    cap: int,
) -> sa.Select[Any] | sa.CompoundSelect[Any]:
    edge = EDGE.c
    direct = (
        sa.select(edge.src_id.label("graph_id"))
        .where(
            edge.unit == unit,
            edge.dst_id.in_(subject_ids),
            edge.type == "about",
            edge.state == "live",
            sa.func.coalesce(edge.occurred_at, edge.asserted_at) <= until,
        )
        .order_by(edge.asserted_at.desc(), edge.id)
        .limit(cap + 1)
    )
    message = MESSAGES.c
    typed = (
        sa.select(message.graph_id)
        .where(
            message.unit == unit,
            message.graph_id.is_not(None),
            message.identities.overlap(identities),
            message.asserted_at > since,
            message.asserted_at <= until,
        )
        .order_by(message.asserted_at.desc(), message.graph_id)
        .limit(cap + 1)
    )
    return direct.union(typed) if identities else direct


async def about_items(
    conn: AsyncConnection,
    unit: str,
    targets: tuple[tuple[str, tuple[str, ...], tuple[str, ...], datetime], ...],
    until: datetime,
    cap: int,
) -> tuple[tuple[str, str], ...]:
    paths = []
    for root, subjects, identities, since in targets:
        candidates = _about_items(unit, subjects, identities, since, until, cap).subquery()
        paths.append(sa.select(sa.literal(root).label("root"), candidates.c.graph_id))
    if not paths:
        return ()
    batch = (paths[0] if len(paths) == 1 else sa.union_all(*paths)).limit(cap + 1)
    return tuple((root, key) for root, key in await conn.execute(batch))


async def enrichment_keys(
    conn: AsyncConnection,
    unit: str,
    claim_ids: tuple[str, ...],
) -> tuple[str, ...]:
    if not claim_ids:
        return ()
    support, tally = CLAIM_SUPPORT.c, LESSON_TALLY.c
    keys = (
        sa.select(support.graph_id)
        .where(
            support.unit == unit,
            support.claim_id.in_(claim_ids),
            support.graph_id.is_not(None),
        )
        .union_all(
            sa.select(tally.graph_id).where(
                tally.unit == unit,
                tally.claim_id.in_(claim_ids),
                tally.graph_id.is_not(None),
            )
        )
    )
    return tuple(await conn.scalars(keys))


async def occurrence_counts(
    conn: AsyncConnection,
    unit: str,
    intentions: tuple[str, ...],
    ceiling: datetime | None,
) -> tuple[dict[str, int], bool]:
    """Published occurrences per intention, and whether the count is unavailable."""
    stimulus = GRAPH_STIMULUS.c
    statement = sa.select(stimulus.graph_id, sa.func.count()).where(
        stimulus.unit == unit,
        stimulus.graph_id.in_(intentions),
        stimulus.kind == "intention_due",
        visible_to_reads(GRAPH_STIMULUS),
    ).group_by(stimulus.graph_id)
    if ceiling is not None:
        statement = statement.where(stimulus.recorded_at <= ceiling)
    try:
        async with conn.begin_nested():
            return dict((await conn.execute(statement)).tuples().all()), False
    except sa.exc.SQLAlchemyError:
        # An unread count leaves the trigger undecided: the read reports it partial.
        return {}, True


async def delivery_keys(
    conn: AsyncConnection, unit: str, elapsed: Mapping[str, datetime], ceiling: datetime, cap: int,
) -> tuple[tuple[str, str, str | None], ...]:
    """Find the claiming pass's fulfilling acts and latest outcomes for audience admission."""
    claim, act, outcome = GRAPH_STIMULUS_CLAIM.c, NORA_ACT.c, NORA_ACT_OUTCOME.c
    latest = sa.select(outcome.graph_id).where(
        outcome.unit == act.unit, outcome.act_id == act.id,
    ).order_by(outcome.id.desc()).limit(1).scalar_subquery()
    keys = [(key, at.isoformat()) for key, at in elapsed.items()]
    statement = sa.select(claim.graph_id, act.graph_id, latest).select_from(
        GRAPH_STIMULUS_CLAIM.join(NORA_ACT, sa.and_(
            act.unit == claim.unit, act["pass"] == claim.pass_id,
            ConditionSources.act_match({"id": claim.graph_id}, OwnDelivery()),
        )),
    ).where(
        claim.unit == unit, claim.claimant == "proactive", claim.kind == "intention_due",
        claim.state.in_(("closed", "released")), claim.settled <= ceiling,
        sa.tuple_(claim.graph_id, claim.occurrence).in_(keys),
    ).limit(cap + 1)
    return tuple((key, act_id, proof) for key, act_id, proof in await conn.execute(statement))


async def room_item_ids(
    conn: AsyncConnection,
    unit: str,
    room_refs: tuple[str, ...],
    since: datetime,
    until: datetime,
    cap: int,
) -> tuple[str, ...]:
    queries = []
    for name in ITEM_SOURCES:
        item = METADATA.tables[name].c
        at = sa.func.coalesce(item.occurred_at, item.asserted_at)
        # A pass's started marker only points at its trigger, which is counted already.
        marker = (item.output_kind != "started",) if name == "nora_pass_output" else ()
        queries.append(
            sa.select(item.graph_id)
            .where(
                item.unit == unit,
                item.origin_room.in_(room_refs),
                item.graph_id.is_not(None),
                at > since,
                at <= until,
                *marker,
            )
            .limit(cap + 1)
        )
    candidates = sa.union_all(*queries).limit(cap + 1).cte("room_item_candidates")
    return tuple(await conn.scalars(sa.select(candidates.c.graph_id)))


def standing_candidates(unit: str, rooms: tuple[str, ...], cap: int) -> sa.Select[Any]:
    c = INTENTION.c
    return sa.select(c.id).where(
        c.unit == unit, c.state == "open",
        (c.origin_room.is_(None) | c.origin_room.in_(rooms)),
    ).order_by(c.id).limit(cap)


#: Later than any time something was said.
_HELD = sa.literal_column("'infinity'::timestamptz", sa.DateTime(timezone=True))


def ties(unit: str, at: datetime) -> sa.CTE:
    """What may keep a matter of the unit open: the times its parts were spoken of of late, and
    `_HELD` for an open intention that rests on it. A link stays with the version it was made
    to, so each is told of every later one too. Whoever may see them is not asked."""
    e, part, i, later = EDGE.c, CLAIM.alias("part"), INTENTION.c, CLAIM.alias("later")
    said = sa.func.coalesce(part.c.occurred_at, part.c.asserted_at)
    parts = sa.select(e.dst_id.label("id"), said.label("said")).select_from(EDGE.join(
        part, sa.and_(part.c.unit == e.unit, part.c.id == e.src_id),
    )).where(e.unit == unit, e.type == "draws_on", e.state == "live",
             part.c.part == "situation", part.c.state == "live", said > at - SILENT_FOR)
    held = sa.select(e.dst_id, _HELD).select_from(EDGE.join(
        INTENTION, sa.and_(i.unit == e.unit, i.id == e.src_id),
    )).where(e.unit == unit, e.type == "rests_on", e.state == "live", i.state == "open")
    first = sa.union(parts, held).subquery("tie")
    tied = sa.select(first.c.id, first.c.said).cte("tied", recursive=True)
    return tied.union(sa.select(later.c.id, tied.c.said).select_from(later.join(
        tied, sa.and_(later.c.unit == unit, later.c.replaces == tied.c.id))))


def _day_of(at: datetime) -> date:
    return at.astimezone(ZoneInfo(ZONE)).date()


def matter_at(claim: Any, at: datetime, tied: sa.CTE) -> sa.ColumnElement[bool]:
    """`is_matter` in SQL, for a claim's columns and the unit's `ties`."""
    return sa.or_(claim.sort.in_(MATTERS), sa.and_(claim.sort.is_(None), sa.or_(
        claim.valid_from > at, claim.valid_to > at, claim.due >= _day_of(at),
        sa.exists().where(tied.c.id == claim.id, tied.c.said == _HELD))))


def listed(claim: Any, at: datetime, tied: sa.CTE) -> sa.ColumnElement[bool]:
    """`on_list` in SQL, for a matter's columns: a word of one of its parts counts for it."""
    return sa.or_(claim.valid_to > at, sa.and_(claim.valid_to.is_(None), sa.or_(
        claim.valid_from > at - SILENT_FOR, claim.due >= _day_of(at - SILENT_FOR),
        sa.func.coalesce(claim.occurred_at, claim.asserted_at) > at - SILENT_FOR,
        sa.exists().where(tied.c.id == claim.id))))


async def open_anchor_ids(
    conn: AsyncConnection, unit: str, at: datetime, cap: int, rooms: tuple[str, ...], *,
    roomless: bool = True, with_event: bool = False,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Ids of a unit's open intentions and matters not closed at `at`, from `rooms` or `roomless`,
    never internal; `with_event`: only those with a time. What keeps a matter may be hidden from
    the member, so who reads them asks again."""
    i, c, tied = INTENTION.c, CLAIM.c, ties(unit, at)
    no_room = sa.true() if roomless else sa.false()
    shown = ("external", "location")
    intentions = sa.select(i.id).where(
        i.unit == unit, i.state == "open", i.exposure.in_(shown),
        (no_room & i.origin_room.is_(None)) | i.origin_room.in_(rooms),
    ).order_by(i.id)
    situations = sa.select(c.id).where(
        c.unit == unit, c.part == "situation", c.state == "live", c.exposure.in_(shown),
        matter_at(c, at, tied), listed(c, at, tied),
        (no_room & c.origin_room.is_(None)) | c.origin_room.in_(rooms),
    ).order_by(c.id)
    if with_event:
        intentions = intentions.where(i.event.is_not(None))
        situations = situations.where(sa.or_(
            sa.and_(c.sort == PLAN, c.valid_from.is_not(None)),
            sa.and_(c.sort.in_(MATTERS), c.due.is_not(None))))
    return (tuple(await conn.scalars(intentions.limit(cap))),
            tuple(await conn.scalars(situations.limit(cap))))


async def newest_room_items(
    conn: AsyncConnection, unit: str, refs: tuple[str, ...], since: datetime,
    until: datetime, cap: int,
) -> tuple[tuple[str, datetime, str], ...]:
    """A room's items after `since`, newest first, at most `cap` of them, with their times and
    tables."""
    queries = []
    for name in ITEM_SOURCES:
        item, at = METADATA.tables[name].c, row_time(METADATA.tables[name])
        marker = (item.output_kind != "started",) if name == "nora_pass_output" else ()
        # A read for each name of the room is in time order by its index, and ends at `cap`.
        table = sa.literal_column(f"'{name}'", sa.Text).label("table_name")
        queries += [sa.select(item.graph_id, at.label("at"), table).where(
            item.unit == unit, item.origin_room == ref, item.graph_id.is_not(None),
            at > since, at <= until, *marker,
        ).order_by(at.desc()).limit(cap) for ref in dict.fromkeys(refs)]
    union = sa.union_all(*queries).subquery()
    statement = sa.select(union.c.graph_id, union.c.at, union.c.table_name).order_by(
        union.c.at.desc(), union.c.graph_id).limit(cap)
    return tuple((await conn.execute(statement)).tuples())


@lru_cache(maxsize=16)
def _kinds(rooms: int) -> sa.CompoundSelect[Any]:
    m = MESSAGES.c

    def kind(platform: Any, ref: Any, pick: Any) -> sa.ScalarSelect[Any]:
        # A line says `dm` or `group`, so the least and the greatest kind tell both; each is
        # one probe of `idx_messages_room_kind`, never a scan of the room's history.
        return sa.select(pick(m.conversation_type)).where(
            m.conversation_id == ref, m.platform == platform,
        ).scalar_subquery()

    named = [tuple(sa.bindparam(f"{part}_{index}", type_=sa.Text) for part in ("platform", "ref"))
             for index in range(rooms)]
    return sa.union_all(*(
        sa.select(platform, ref, kind(platform, ref, sa.func.min), kind(platform, ref, sa.func.max))
        for platform, ref in named
    ))


async def recorded_room_kinds(
    conn: AsyncConnection, rooms: tuple[tuple[str, str], ...],
) -> dict[tuple[str, str], frozenset[str]]:
    """What each conversation's recorded lines say it is, `dm` or `group`. Hidden and deleted
    lines count too, since a room's kind is not its content."""
    if not rooms:
        return {}
    asked = {f"{part}_{index}": value for index, room in enumerate(rooms)
             for part, value in zip(("platform", "ref"), room, strict=True)}
    return {
        (platform, ref): frozenset(found for found in (least, greatest) if found is not None)
        for platform, ref, least, greatest in await conn.execute(_kinds(len(rooms)), asked)
    }


async def private_line_said(
    conn: AsyncConnection, chat: PrivateChat, holder: Collection[str], own: Collection[str],
) -> bool:
    """Whether a private line that reads may see was said in this chat or with its account's
    `holder`, and not with one of `own`, in whatever unit. A fixed notice, as a code is, is no
    word with anybody. One boolean leaves the read."""
    said = MESSAGES.c
    notice = sa.and_(said.is_nora == 1, sa.or_(*(
        sa.func.coalesce(said.raw_json, "").contains(f'"source": "{audience}"', autoescape=True)
        for audience in NOTICE_AUDIENCES)))
    rooms = {chat.conversation_id, *(one.value for one in chat.identifiers)}
    return await conn.scalar(sa.select(said.id).where(
        said.platform == chat.platform, said.conversation_type == "dm",
        sa.or_(said.conversation_id.in_(sorted(rooms)), said.direct_owner.in_(sorted(holder))),
        sa.func.coalesce(said.direct_owner, "").not_in(sorted(own)),
        sa.not_(notice), said.hidden_at.is_(None), graph_visible(MESSAGES)).limit(1)) is not None


async def deed_ids_serving(
    conn: AsyncConnection, unit: str, intentions: tuple[str, ...], cap: int,
    rooms: tuple[str, ...],
) -> tuple[tuple[str, str], ...]:
    """Deeds said in `rooms` of passes that served any of `intentions`, newest first, each
    with the intention it served."""
    if not intentions:
        return ()
    d = GRAPH_DEED.c
    at = sa.func.coalesce(d.occurred_at, d.asserted_at)
    rows = await conn.execute(
        sa.select(d.graph_id, d.intention_id).where(
            d.unit == unit, d.intention_id.in_(intentions), d.state == "live",
            d.graph_id.is_not(None), d.origin_room.in_(rooms),
        ).order_by(at.desc(), d.graph_id).limit(cap),
    )
    return tuple((str(key), str(intention)) for key, intention in rows)


async def stop_ids(
    conn: AsyncConnection, unit: str, intentions: tuple[str, ...],
) -> dict[str, str]:
    """The stop that ended each of `intentions`, by the stop's graph id: an intention ends once,
    so it has one at the most."""
    s = INTENTION_STOP.c
    rows = await conn.execute(sa.select(s.graph_id, s.intention_id).where(
        s.unit == unit, s.intention_id.in_(intentions), s.state == "live",
    ))
    return {str(key): str(intention) for key, intention in rows}
async def change_askers(
    conn: AsyncConnection, unit: str, intentions: tuple[str, ...],
) -> dict[str, str]:
    """Who called the pass that wrote each of these revisions, where the revision cites that
    message; no message leaves. A matter that ended after its revision names nobody: what closed
    it does not say who asked."""
    e, i, m, o = EDGE.c, INTENTION.c, MESSAGES.c, NORA_PASS_OUTPUT.c
    rows = await conn.execute(
        sa.select(i.id, m.person_id).select_from(
            INTENTION
            .join(NORA_PASS_OUTPUT, (o.unit == i.unit) & (o["pass"] == i["pass"])
                  & (o.output_kind == "started"))
            .join(MESSAGES, (m.unit == i.unit) & (m.graph_id == o.content["by"].astext))
            .join(EDGE, (e.unit == i.unit) & (e.src_id == i.id) & (e.dst_id == m.graph_id)
                  & (e.type == "cites") & (e.state == "live")),
        ).where(
            i.unit == unit, i.id.in_(intentions), i.replaces.is_not(None),
            i.occasion == "called", i.ended_at.is_(None) | (i.ended_at <= i.asserted_at),
            m.is_nora == 0, m.person_id.is_not(None), graph_visible(MESSAGES),
        ),
    )
    return {str(intention): str(person) for intention, person in rows}


async def settled_candidates(
    conn: AsyncConnection, unit: str, rooms: tuple[str, ...], at: datetime, cap: int,
    *, after: tuple[str, datetime] | None,
) -> tuple[tuple[str, datetime], ...]:
    c = INTENTION.c
    statement = sa.select(c.id, c.ended_at).where(
        c.unit == unit, c.state == "ended", c.ended_at <= at,
        c.origin_room.is_(None) | c.origin_room.in_(rooms),
    )
    if after is not None:
        key, ended_at = after
        statement = statement.where(
            (c.ended_at < ended_at) | ((c.ended_at == ended_at) & (c.id > key)),
        )
    return tuple(
        (key, ended_at) for key, ended_at in await conn.execute(
            statement.order_by(c.ended_at.desc(), c.id).limit(cap),
        )
    )


async def deed_candidates(
    conn: AsyncConnection, unit: str, rooms: tuple[str, ...], whole_unit: bool,
    at: datetime, cap: int, *, after: tuple[str, datetime] | None,
) -> tuple[tuple[str, datetime], ...]:
    if not whole_unit and not rooms:
        return ()
    d = GRAPH_DEED.c
    room_filter = (
        (d.origin_room.is_(None) | d.origin_room.in_(rooms))
        if whole_unit else d.origin_room.in_(rooms)
    )
    statement = sa.select(d.graph_id, d.asserted_at).where(
        d.unit == unit, d.state == "live", d.asserted_at <= at, room_filter,
    )
    if after is not None:
        key, asserted_at = after
        statement = statement.where(
            (d.asserted_at < asserted_at) | ((d.asserted_at == asserted_at) & (d.graph_id > key)),
        )
    return tuple(
        (key, asserted_at) for key, asserted_at in await conn.execute(
            statement.order_by(d.asserted_at.desc(), d.graph_id).limit(cap),
        )
    )


async def preceding_verdict_ids(
    conn: AsyncConnection, unit: str, claimed: tuple[str, ...], cap: int,
) -> tuple[str, ...]:
    if not claimed:
        return ()
    seed = INTENTION_VERDICT.c
    candidate = INTENTION_VERDICT.alias("preceding_verdict").c
    previous = sa.select(candidate.graph_id).where(
        candidate.unit == unit,
        candidate.ended_at < seed.ended_at,
        *(candidate[key].is_not_distinct_from(seed[key])
          for key in ("form", "owed_to", "condition_form")),
    ).order_by(candidate.ended_at.desc(), candidate.graph_id).limit(10).correlate(
        INTENTION_VERDICT,
    ).lateral()
    statement = sa.select(previous.c.graph_id).select_from(
        INTENTION_VERDICT.join(previous, sa.true()),
    ).where(seed.unit == unit, seed.graph_id.in_(claimed)).limit(cap)
    return tuple(await conn.scalars(statement))


async def preceding_gathering_ids(
    conn: AsyncConnection, unit: str, triggers: tuple[tuple[str, int], ...], cap: int,
) -> tuple[str, ...]:
    """Up to three episodes per family, person and event time, in the current build."""
    if not triggers:
        return ()
    targets = sa.values(
        sa.column("person", sa.Text), sa.column("at_ms", sa.BigInteger),
        name="gathering_triggers",
    ).data(triggers)
    stay, trip = PRESENCE_STAYS.c, PRESENCE_TRIPS.c
    colocation, outing = ROLLUP_COLOCATION.c, ROLLUP_OUTING.c
    paths = []
    for family, (table, started, member) in enumerate((
        (PRESENCE_STAYS, stay.started_ts, stay.subject_id == targets.c.person),
        (PRESENCE_TRIPS, trip.started_ts, trip.subject_id == targets.c.person),
        (ROLLUP_COLOCATION, colocation.valid_from_ms,
         targets.c.person == sa.any_(colocation.persons)),
        (ROLLUP_OUTING, outing.valid_from_ms, targets.c.person == sa.any_(outing.persons)),
    )):
        row = table.c
        nearest = sa.select(row.graph_id, started.label("started")).where(
            row.unit == unit, row.build_id == current_build_id(), row.state == "live",
            row.graph_id.is_not(None), started <= targets.c.at_ms, member,
            visible_to_reads(table), graph_visible(table), ~aggregate_unavailable(table),
        ).order_by(started.desc(), row.graph_id).limit(3).correlate(targets).lateral()
        paths.append(
            sa.select(nearest.c.graph_id, nearest.c.started, sa.literal(family).label("family"))
            .select_from(targets.join(nearest, sa.true()))
        )
    candidates = sa.union(*paths).subquery()
    statement = sa.select(candidates.c.graph_id).order_by(
        candidates.c.started.desc(), candidates.c.family, candidates.c.graph_id,
    ).limit(cap)
    return tuple(await conn.scalars(statement))


#: Tables whose rows go with their message: a picture, an edit, a reaction, a removal.
_OF_A_MESSAGE = ("media_item", "message_edit", "message_reaction", "message_delete")


def never_sent(message: Any) -> sa.ColumnElement[bool]:
    """Nora's own message that was never delivered, as every other reader leaves it out."""
    return sa.not_(sa.func.coalesce(
        sa.or_(message.is_nora == 0, message.delivery_status == "sent"), sa.false()))


@cache
def _unsent() -> sa.CompoundSelect[Any]:
    m, unit = MESSAGES.c, sa.bindparam("unsent_unit", type_=sa.Text)
    # One array, however many keys: a page's line ends reach thousands.
    asked = sa.bindparam("unsent_keys", type_=pg.ARRAY(sa.Text))
    paths = [sa.select(m.graph_id).where(
        m.unit == unit, m.graph_id == sa.any_(asked), never_sent(m))]
    for name in _OF_A_MESSAGE:
        t = METADATA.tables[name].c
        paths.append(sa.select(t.graph_id).join_from(
            METADATA.tables[name], MESSAGES, m.id == t.message_id,
        ).where(t.unit == unit, t.graph_id == sa.any_(asked), never_sent(m)))
    return sa.union_all(*paths)


async def unsent_rows(conn: AsyncConnection, unit: str, keys: tuple[str, ...]) -> set[str]:
    """Of `keys`, Nora's messages never delivered, and what of them was a picture, an edit, a
    reaction or a removal."""
    if not keys:
        return set()
    return set(await conn.scalars(_unsent(), {"unsent_unit": unit, "unsent_keys": list(keys)}))


#: The words of a plan that are told, the newest; the lines that are told after each; how long
#: after a word they may come; and how far a message's own time may lie from its act's.
_WORDS, _LINES, _LATER, _BESIDE = 3, 4, timedelta(days=1), timedelta(minutes=10)
#: How long a stretch of talk may pause.
PAUSE = timedelta(milliseconds=EXCHANGE_GAP_MS)


async def own_words(
    conn: AsyncConnection, unit: str, plans: tuple[str, ...], rooms: tuple[str, ...],
    until: datetime, known: datetime | None = None,
) -> tuple[sa.Row[Any], ...]:
    """What Nora sent for `plans` in `rooms`, oldest first, once for each line that followed it,
    those that quote it before others and none that quotes another. `gone` is one forgotten or
    taken back by `known`, else `until`. An act has no edge to its message, which names the pass."""
    a, m, s = NORA_ACT.c, MESSAGES.c, GRAPH_STIMULUS.c
    there = (m.unit == unit, m.origin_room.in_(rooms), m.conversation_type == "group",
             m.occurred_at <= until, sa.not_(never_sent(m)))
    stands = sa.and_(visible_message_parent(), _stands(m.id, known or until))
    sent = sa.select(
        a.authority_intention.label("plan"), m.id, m.graph_id.label("word"), m.origin_room, m.ts,
        m.occurred_at.label("at"), sa.func.dense_rank().over(
            partition_by=a.authority_intention, order_by=(m.occurred_at.desc(), m.id)).label("nth"),
    ).distinct().select_from(NORA_ACT.join(MESSAGES, sa.and_(
        m.is_nora == 1, m.origin_room == a.destination,
        m.occurred_at.between(a.asserted_at - _BESIDE, a.asserted_at + _BESIDE),
        sa.func.strpos(m.raw_json, sa.func.concat('"tag_id": "', a["pass"], '"')) > 0,
    ))).where(a.unit == unit, a.authority_intention.in_(plans), a.act_kind == "delivery",
              graph_visible(NORA_ACT), stands, *there).subquery("sent")
    quotes = sa.func.coalesce((m.quoted_ts == sent.c.ts) & (m.is_nora == 0), sa.false())
    line = sa.select(
        m.graph_id.label("line"), m.occurred_at.label("line_at"), m.is_nora,
        quotes.label("quotes"), sa.not_(stands).label("gone"), sa.exists().where(
            s.unit == unit, s.kind.in_(("new_item", "strong_cue")), s.graph_id == m.graph_id,
            s.occurrence == "").label("wakes"),
    ).where(m.origin_room == sent.c.origin_room, m.occurred_at > sent.c.at,
            m.occurred_at <= sent.c.at + _LATER, *there,
            sa.or_(m.quoted_ts.is_(None), quotes, m.is_nora == 1),
            ).order_by(quotes.desc(), m.occurred_at, m.id).limit(_LINES).lateral("line")
    return tuple(await conn.execute(sa.select(sent, line).select_from(
        sent.outerjoin(line, sa.true()),
    ).where(sent.c.nth <= _WORDS).order_by(sent.c.at, sent.c.id, line.c.line_at)))


def next_in_talk(lines: Iterable[sa.Row[Any]]) -> Iterator[sa.Row[Any]]:
    """Of the lines `own_words` gives for one word, those that go on in its talk, up to and with
    what Nora says next. A quotation says itself what it belongs to. One that is gone or wakes
    nothing, as a bot's, does not carry the talk on."""
    end = None
    for line in lines:
        if line.line is None or line.quotes:
            continue
        if line.line_at - (end or line.at) > PAUSE:
            return
        yield line
        if line.is_nora:
            return
        end = line.line_at if line.wakes and not line.gone else end


async def said_next(conn: AsyncConnection, unit: str, keys: Collection[str]) -> frozenset[str]:
    """Those of these messages that somebody said next in the talk after what Nora sent for a
    plan."""
    a, m = NORA_ACT.c, MESSAGES.c
    lines = await conn.execute(sa.select(
        m.graph_id, m.origin_room, m.occurred_at,
        sa.func.array_agg(a.authority_intention.distinct()).label("plans"),
    ).select_from(MESSAGES.join(NORA_ACT, sa.and_(
        a.unit == m.unit, a.destination == m.origin_room, a.act_kind == "delivery",
        a.authority_intention.is_not(None),
        a.asserted_at.between(m.occurred_at - _LATER - _BESIDE, m.occurred_at + _BESIDE),
    ))).where(m.unit == unit, m.graph_id.in_(keys), m.is_nora == 0).group_by(
        m.graph_id, m.origin_room, m.occurred_at))
    found, known = set(), sql_clock(conn, None) or datetime.now(UTC)
    for key, room, at, plans in lines.all():
        words = await own_words(conn, unit, tuple(plans), (room,), at, known)
        talks = (next_in_talk(same) for _, same in groupby(words, key=lambda row: row.id))
        if any(line.line == key and line.wakes and not line.gone
               for talk in talks for line in talk):
            found.add(key)
    return frozenset(found)
