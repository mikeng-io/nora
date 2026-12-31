"""Which acquaintance is whom in a unit, and the ids of everything that tells of them: read by
code before there is a clearance, and shown to nobody."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.access import IdentityAccess
from nora.domain.acquaintances import SAME_PERSON, AcquaintanceLink
from nora.domain.lineage import ACQUAINTANCE, Lineage, split_room
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY
from nora.infra.sql.engine import reading, sql_clock

#: A link closes as soon as she thinks it likely; a mere possibility closes nothing.
_LIKELY = ("medium", "high")


class SqlAcquaintanceLinks:
    """Reads the links of one unit; whoever is there decides what they close."""

    def __init__(self, engine: AsyncEngine, access: IdentityAccess) -> None:
        self._reads = reading(engine)
        self._access = access

    async def __call__(self, unit: str) -> tuple[AcquaintanceLink, ...]:
        async with self._reads.connect() as conn:
            links = _links(await _ends(conn, unit))
            if not links:
                return ()
            records, messages = await _records(conn, unit, links)
        return tuple([
            await self._placed(AcquaintanceLink(
                who, persons, accounts, records.get(who, frozenset()),
                messages.get(who, frozenset())))
            for who, persons, accounts in links])

    async def _placed(self, link: AcquaintanceLink) -> AcquaintanceLink:
        """The link by who each identity is now, and with whoever registered the account since."""
        persons, accounts = set(), set()
        for person in link.persons:
            ref = await self._access.person_ref(person)
            persons.add(person if ref is None else ref.person_id)
        for platform, account in link.accounts:
            ref = await self._access.resolve_ref(platform, account)
            if ref is None:
                accounts.add((platform, account))
            else:
                persons.add(ref.person_id)
        return AcquaintanceLink(link.acquaintance, frozenset(persons), frozenset(accounts),
                                link.records, link.messages)


async def _ends(conn: AsyncConnection, unit: str) -> Iterable[Any]:
    """Whom each link that she holds likely now is about."""
    now = sql_clock(conn, None) or datetime.now(UTC)
    links = (
        sa.select(CLAIM.c.id, CLAIM.c.unit)
        .where(CLAIM.c.unit == unit, CLAIM.c.state == "live",
               CLAIM.c.part == "fact", CLAIM.c.attribute == SAME_PERSON,
               CLAIM.c.confidence.in_(_LIKELY),
               sa.or_(CLAIM.c.valid_to.is_(None), CLAIM.c.valid_to > now),
               ~sa.func.nora_graph_revoked(CLAIM.c.unit, CLAIM.c.id))
        # There are few or none, which the planner does not know: it would begin at every entity.
        .cte("links").prefix_with("MATERIALIZED", dialect="postgresql")
    )
    return (await conn.execute(
        sa.select(links.c.id, ENTITY.c.lineage, ENTITY.c.pointer_kind, ENTITY.c.pointer_ref,
                  ENTITY.c.source_ref_kind, ENTITY.c.source_ref_value)
        .select_from(links)
        .join(EDGE, sa.and_(EDGE.c.unit == links.c.unit, EDGE.c.src_id == links.c.id,
                            EDGE.c.type == "about", EDGE.c.state == "live"))
        .join(ENTITY, sa.and_(ENTITY.c.unit == EDGE.c.unit, ENTITY.c.id == EDGE.c.dst_id))
    )).all()


def _links(
    ends: Iterable[Any],
) -> list[tuple[str, frozenset[str], frozenset[tuple[str, str]]]]:
    """Each acquaintance with everybody the links say they are; a link with one end says nothing."""
    by_claim: dict[str, tuple[set[str], set[str], set[tuple[str, str]]]] = {}
    for end in ends:
        known, persons, accounts = by_claim.setdefault(end.id, (set(), set(), set()))
        if end.pointer_kind == "identity":
            persons.add(end.pointer_ref)
        elif end.source_ref_kind == "account":
            platform, account = split_room(end.source_ref_value)
            if platform is not None:
                accounts.add((platform, account))
        elif end.pointer_kind is None:
            known |= {entry.subject for entry in Lineage.from_json(end.lineage).entries()
                      if entry.kind == ACQUAINTANCE and entry.subject is not None}
    found: dict[str, tuple[set[str], set[tuple[str, str]]]] = {}
    for known, persons, accounts in by_claim.values():
        for who in known if persons or accounts else ():
            held = found.setdefault(who, (set(), set()))
            held[0].update(persons)
            held[1].update(accounts)
    return [(who, frozenset(persons), frozenset(accounts))
            for who, (persons, accounts) in sorted(found.items())]


async def _records(
    conn: AsyncConnection, unit: str, links: Iterable[tuple[str, Any, Any]],
) -> tuple[dict[str, frozenset[str]], dict[str, frozenset[int]]]:
    """By acquaintance, the graph ids of what tells of them, and the messages among those."""
    records: dict[str, set[str]] = {}
    messages: dict[str, set[int]] = {}
    # Revised and taken back notes count too, for what they cite was said all the same. A message
    # is cited by itself or in an edit, a picture or a stored exchange, and each of those holds it.
    rows = await conn.execute(sa.text("""
        WITH notes AS MATERIALIZED (
            SELECT id, lineage FROM claim WHERE unit = :unit AND state <> 'tombstoned'
                AND lineage @> jsonb_build_array(jsonb_build_array(CAST(:kind AS text)))
            UNION ALL SELECT id, lineage FROM intention WHERE unit = :unit AND state <> 'tombstoned'
                AND lineage @> jsonb_build_array(jsonb_build_array(CAST(:kind AS text)))
            UNION ALL SELECT id, lineage FROM entity WHERE unit = :unit AND state <> 'tombstoned'
                AND lineage @> jsonb_build_array(jsonb_build_array(CAST(:kind AS text)))
        ),
        told AS MATERIALIZED (
            SELECT DISTINCT entry->>1 AS who, notes.id
            FROM notes CROSS JOIN LATERAL jsonb_array_elements(notes.lineage) AS entry
            WHERE entry->>0 = :kind AND entry->>1 = ANY(:who)
        ),
        cited AS MATERIALIZED (
            SELECT DISTINCT told.who, edge.dst_id AS id FROM told
            JOIN edge ON edge.unit = :unit AND edge.src_id = told.id
                AND edge.type IN ('cites', 'rests_on')
        ),
        said AS MATERIALIZED (
            SELECT cited.who, m.graph_id, m.id FROM cited
                JOIN messages m ON m.unit = :unit AND m.graph_id = cited.id
            UNION SELECT cited.who, m.graph_id, m.id FROM cited
                JOIN graph_exchange x ON x.unit = :unit AND x.graph_id = cited.id
                JOIN messages m ON m.unit = :unit AND m.graph_id = ANY(x.members)
            UNION SELECT cited.who, m.graph_id, m.id FROM cited
                JOIN message_edit e ON e.unit = :unit AND e.graph_id = cited.id
                JOIN messages m ON m.id = e.message_id AND m.unit = :unit
            UNION SELECT cited.who, m.graph_id, m.id FROM cited
                JOIN media_item i ON i.unit = :unit AND i.graph_id = cited.id
                JOIN messages m ON m.id = i.message_id AND m.unit = :unit
        )
        SELECT who, id AS record, NULL::bigint AS message FROM told
        UNION SELECT cited.who, x.graph_id, NULL FROM cited
            JOIN graph_exchange x ON x.unit = :unit AND x.graph_id = cited.id
        UNION SELECT who, graph_id, id FROM said
        UNION SELECT said.who, e.graph_id, NULL FROM said
            JOIN message_edit e ON e.message_id = said.id AND e.graph_id IS NOT NULL
        UNION SELECT said.who, i.graph_id, NULL FROM said
            JOIN media_item i ON i.message_id = said.id AND i.graph_id IS NOT NULL
        UNION SELECT said.who, x.graph_id, NULL FROM said
            JOIN edge ON edge.unit = :unit AND edge.dst_id = said.graph_id AND edge.type = 'cites'
            JOIN graph_exchange x ON x.unit = :unit AND x.graph_id = edge.src_id
    """).bindparams(sa.bindparam("who", type_=ARRAY(sa.Text))),
        {"unit": unit, "kind": ACQUAINTANCE, "who": [who for who, *_ in links]})
    for who, record, message in rows:
        records.setdefault(who, set()).add(record)
        if message is not None:
            messages.setdefault(who, set()).add(message)
    return ({who: frozenset(ids) for who, ids in records.items()},
            {who: frozenset(ids) for who, ids in messages.items()})
