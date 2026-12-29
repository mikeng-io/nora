"""The entities of a unit by what they are called, inside the write of a note that names them."""

from collections.abc import Collection
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.agent.room import _key
from nora.domain.graph_registration import InputScope, covers
from nora.domain.lineage import ACQUAINTANCE, Lineage
from nora.infra.sql.cognitive_graph_schema import EDGE, ENTITY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.query_engine_rows import _entity_has_successor
from nora.memory.domain.admission_proposals import CreateClaim, NamedEntity, RowFacts


def is_thing(entity: Any) -> sa.ColumnElement[bool]:
    """Whether a note may name it: code made no pointer of it, and it is nobody who is no member,
    whose limits hold their own ID."""
    told_of = sa.func.jsonb_build_array(sa.func.jsonb_build_array(ACQUAINTANCE, entity.id))
    return sa.and_(entity.pointer_kind.is_(None), ~entity.lineage.contains(told_of))


def _names(row: Any) -> set[str]:
    return {_key(name) for name in (row.name, *(row.aliases or ()))}


def _scope(row: Any) -> tuple[InputScope, str | None]:
    lineage = row.lineage
    if not isinstance(lineage, Lineage):
        lineage = Lineage.from_json(lineage, origin=row.origin_room)
    return InputScope(row.exposure, lineage), row.origin_room


async def entities_called(
    conn: AsyncConnection, like: RowFacts, one: NamedEntity,
) -> tuple[Any | None, Any | None]:
    """Whom or what a note means: a person, else a current thing that everybody who may know
    `like` may know too, by the ID given, its name or another name. And the thing with the ID
    given where not all of them may know it."""
    n, thing = ENTITY.c, is_thing(ENTITY.c)
    held = await conn.execute(sa.select(
        n.id, n.name, n.aliases, n.origin_room, n.exposure, n.lineage, thing.label("thing"),
    ).where(
        n.unit == like.unit, n.state == "admitted", visible_to_reads(ENTITY),
        ~_entity_has_successor(ENTITY),
        sa.or_(thing, sa.func.coalesce(n.pointer_kind, "nora").in_(("identity", "nora"))),
    ).order_by(n.asserted_at, n.id))
    name, limits = _key(one.name), _scope(like)
    names = {name, *map(_key, one.aliases)}
    called = [row for row in held if row.id == one.same_as
              or (names if row.thing else {name}) & _names(row)]
    known = min((row for row in called if not row.thing or covers(*_scope(row), *limits)),
                default=None, key=lambda row: (
                    row.thing, row.id != one.same_as, _key(row.name) != name,
                    _scope(row) != limits))
    return known, next((row for row in called if row.id == one.same_as and row is not known), None)


async def call_it_too(conn: AsyncConnection, like: RowFacts, row: Any, one: NamedEntity) -> None:
    """Give an entity the names it lacks, in place: its row history keeps it as it was. One with
    other limits than the note is known to more people, who may not be told the note's names."""
    new = [name for name in (one.name, *one.aliases) if _key(name) not in _names(row)]
    if new and _scope(row) == _scope(like):
        await conn.execute(sa.update(ENTITY).where(
            ENTITY.c.unit == like.unit, ENTITY.c.id == row.id,
        ).values(aliases=[*(row.aliases or ()), *new]))


async def links_given_up(
    conn: AsyncConnection, claim: CreateClaim, base: RowFacts, linked: Collection[str],
) -> set[str]:
    """What the version before was about and a revision is not, or is linked to already. `about`
    speaks for people and rooms, `entities` for things; places are named again each time."""
    n, places = ENTITY.c, base.parts.get("places")
    before = {_key(place["name"]) for place in places} if isinstance(places, list) else set()
    rows = await conn.execute(sa.select(
        n.id, n.name, n.aliases, is_thing(n).label("thing"),
    ).join(EDGE, sa.and_(EDGE.c.unit == n.unit, EDGE.c.dst_id == n.id)).where(
        n.unit == base.unit, EDGE.c.src_id == base.id, EDGE.c.type == "about"))
    about = claim.replace_about or any(link.type == "about" for link in claim.links)
    return {row.id for row in rows if row.id in linked or (
        claim.replace_entities or before & _names(row) if row.thing else about)}
