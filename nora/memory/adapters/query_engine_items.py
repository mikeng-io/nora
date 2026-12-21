"""Item-match keys: the recorded items one delivery trigger may match, sought by key only.

The keys decide nothing about what a room may see. The matcher opens every key through the
delivery room's audience read, which applies revocations, opt-outs, direct rooms, location and
the replay clock, as it does for every pass.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, array
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_STIMULUS, PRESENCE_EVENT, WATCH_RESULT
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, PRESENCE_STAYS, SOCIAL_ITEM
from nora.memory.domain.conditions import ItemMatch


@dataclass(frozen=True, slots=True)
class ItemKey:
    graph_id: str
    asserted_at: datetime
    #: Rows the item matches through, such as the place compared or the live watch that
    #: produced it: it counts only when each of them opens too.
    requires: tuple[str, ...]
    #: False when the source could not prove the event happened: it proves nothing either way.
    proved: bool


_NO_ROWS = sa.cast(array([], type_=sa.Text), ARRAY(sa.Text))


def _compared(
    condition: ItemMatch, columns: Mapping[str, sa.ColumnElement[Any]],
) -> list[sa.ColumnElement[bool]]:
    """The condition's comparisons on the family's columns: a missing value never matches."""
    return [
        columns[c.field].is_not(None) if c.op == "present" else columns[c.field] == c.value
        for c in condition.where
    ]


def _presence(unit: str, condition: ItemMatch, intention: str) -> sa.Select[Any]:
    """A presence event; `place` is the derived place of the stay the event bounds."""
    e, s, p = PRESENCE_EVENT.c, PRESENCE_STAYS.c, PRESENCE_DERIVED_PLACES.c
    found = sa.select(
        e.graph_id, e.asserted_at, e.occurred_at, e.source_healthy.label("proved"),
        (array([s.graph_id, p.graph_id]) if condition.where else _NO_ROWS).label("requires"),
    ).where(e.unit == unit, e.subject_id == condition.about, e.event == condition.kind)
    if not condition.where:
        return found
    stay = sa.and_(
        s.unit == e.unit, s.subject_id == e.subject_id, s.started_ts == e.episode_ts,
        e.event.in_(("stay_began", "stay_ended")), s.build_id == current_build_id(),
        s.state == "live", s.graph_id.is_not(None),
    )
    return found.select_from(PRESENCE_EVENT.join(PRESENCE_STAYS, stay).join(
        PRESENCE_DERIVED_PLACES, sa.and_(p.unit == s.unit, p.id == s.place_id),
    )).where(*_compared(condition, {"place": p.graph_id}))


def _social(unit: str, condition: ItemMatch, intention: str) -> sa.Select[Any]:
    c = SOCIAL_ITEM.c
    return sa.select(
        c.graph_id, c.asserted_at, c.occurred_at, sa.true().label("proved"),
        _NO_ROWS.label("requires"),
    ).where(
        c.unit == unit, c.person == condition.about, c.source_kind == condition.kind,
        *_compared(condition, {"network": c.network, "account": c.account}),
    )


def _watch(unit: str, condition: ItemMatch, intention: str) -> sa.Select[Any]:
    """The results of this intention's own watch on the watched entity: each one a change."""
    c, e = WATCH_RESULT.c, EDGE.c
    return sa.select(
        c.graph_id, c.asserted_at, c.occurred_at, sa.true().label("proved"),
        array([e.id, e.dst_id]).label("requires"),
    ).join(EDGE, sa.and_(e.id == c.watch_edge, e.unit == c.unit)).where(
        c.unit == unit, e.type == "watches", e.src_id == intention, e.dst_id == condition.about,
    )


@dataclass(frozen=True, slots=True)
class ItemFamily:
    table: sa.Table
    keys: Callable[[str, ItemMatch, str], sa.Select[Any]]
    #: Whose identities the family's retention is kept by: the subject, or any for a watch.
    by_subject: bool = True


#: One seek per family of `MATCH_FAMILIES`: a new family is one entry here and one there.
ITEM_FAMILIES: Mapping[str, ItemFamily] = {
    "presence": ItemFamily(PRESENCE_EVENT, _presence),
    "social": ItemFamily(SOCIAL_ITEM, _social),
    "watch": ItemFamily(WATCH_RESULT, _watch, by_subject=False),
}


async def item_keys(
    conn: AsyncConnection, intention: Mapping[str, Any], condition: ItemMatch,
    now: datetime | None, cap: int, *, after: ItemKey | None = None,
) -> tuple[ItemKey, ...]:
    """The matching items recorded after the intention opened and by the clock, that are not
    already one of its due occurrences: a page of them, oldest first, past the key `after`."""
    family = ITEM_FAMILIES[condition.family]
    stimulus = GRAPH_STIMULUS.c
    unit = intention["unit"]
    keys = family.keys(unit, condition, intention["id"]).subquery()
    stmt = sa.select(keys).where(
        keys.c.graph_id.is_not(None), keys.c.asserted_at > intention["asserted_at"],
        ~sa.exists().where(
            stimulus.unit == unit, stimulus.graph_id == intention["id"],
            stimulus.kind == "intention_due", stimulus.occurrence == keys.c.graph_id,
        ),
    )
    if after is not None:
        stmt = stmt.where(sa.tuple_(keys.c.asserted_at, keys.c.graph_id) > sa.tuple_(
            sa.literal(after.asserted_at, sa.DateTime(timezone=True)), sa.literal(after.graph_id)))
    if now is not None:
        happened = sa.func.coalesce(keys.c.occurred_at, keys.c.asserted_at)
        stmt = stmt.where(keys.c.asserted_at <= now, happened <= now)
    rows = await conn.execute(stmt.order_by(keys.c.asserted_at, keys.c.graph_id).limit(cap))
    return tuple(
        ItemKey(row.graph_id, row.asserted_at, tuple(row.requires), bool(row.proved))
        for row in rows
    )
