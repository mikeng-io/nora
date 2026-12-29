"""The entities of a unit by what they are called, inside the write of a note that names them."""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.agent.egress import text_fragments
from nora.domain.graph_registration import (
    InputScope,
    covers,
    inherited_scope,
    source_lineage,
)
from nora.domain.lineage import ACQUAINTANCE, ROW, Lineage, message
from nora.domain.names import name_key
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.query_engine_held import _entity_has_successor
from nora.memory.adapters.subject_claims import _content_text
from nora.memory.domain.admission_proposals import CreateClaim, NamedEntity, RowFacts
from nora.memory.domain.events import places_from_json

MOST_VERSIONS = 8  # of one entity, that an ID is followed through


def is_thing(entity: Any) -> sa.ColumnElement[bool]:
    """Whether a note may name it: code made no pointer of it, and it is nobody who is no member,
    whose limits hold their own ID."""
    told_of = sa.func.jsonb_build_array(sa.func.jsonb_build_array(ACQUAINTANCE, entity.id))
    return sa.and_(entity.pointer_kind.is_(None), ~entity.lineage.contains(told_of))


def _names(row: Any) -> set[str]:
    return {name_key(name) for name in (row.name, *(row.aliases or ()))}


def _scope(row: Any, told_of: str | None = None) -> tuple[InputScope, str | None]:
    """The limits and the room of a row, without the one that hides `told_of` from themselves."""
    lineage = row.lineage
    if not isinstance(lineage, Lineage):
        lineage = Lineage.from_json(lineage, origin=row.origin_room)
    if told_of is not None:
        lineage = Lineage.of({name: [
            entry for entry in entries if (entry.kind, entry.subject) != (ACQUAINTANCE, told_of)
        ] for name, entries in lineage.sections})
    return InputScope(row.exposure, lineage), row.origin_room


def limits_of(row: Any) -> InputScope:
    """The limits of a row with its room among them, for a row of another room to carry."""
    scope, room = _scope(row)
    if room is None:
        return scope
    held = source_lineage("entity", origin=room, lineage=scope.lineage, unit_pass=True)
    return InputScope(scope.exposure, held.union(Lineage.of({ROW: (message(room),)})))


def _both(one: InputScope, other: InputScope) -> InputScope:
    return inherited_scope((one, other), build_lineage=Lineage(), minimum="external")


@dataclass(frozen=True, slots=True)
class Meant:
    """What a name in a note means."""

    known: Any | None = None  # the thing it is, known to all who may know the note
    given: Any | None = None  # the thing given by its ID that not all of them may know
    nobody: bool = False  # nothing may be made of it: a person, or an ID that leads nowhere
    names: tuple[str, ...] = ()  # what to call the thing, its other names too
    like: tuple[str, ...] = ()  # with neither, what it may be, first what has the very name


async def entities_called(
    conn: AsyncConnection, like: RowFacts, one: NamedEntity, at: datetime | None,
    alike: Sequence[str] = (),
) -> Meant:
    """What a note means by the ID given, by its name or another name, among what everybody who may
    know `like` may know too. An ID comes before any name, and `at` is the clock of a pass over the
    past. Who is a member admission asked already; nobody else is known to the whole unit."""
    n, thing = ENTITY.c, is_thing(ENTITY.c)
    rows = (await conn.execute(sa.select(
        n.id, n.name, n.aliases, n.origin_room, n.exposure, n.lineage, thing.label("thing"),
        _entity_has_successor(ENTITY, at).label("ended"),
    ).where(
        n.unit == like.unit, visible_to_reads(ENTITY), n.state.in_(("admitted", "merged")),
        *(() if at is None else (n.asserted_at <= at,)),
    ).order_by(n.asserted_at, n.id))).all()
    limits = _scope(like)
    open_ = [row for row in rows if covers(*_scope(row, told_of=row.id), *limits)]
    people = {"nora"}.union(*(_names(row) for row in open_ if not (row.thing or row.ended)))
    person = one.person or name_key(one.name) in people
    names = tuple(name for name in (*(() if person else (one.name,)), *one.aliases)
                  if name_key(name) not in people)
    things = {row.id: row for row in rows if row.thing and not row.ended}
    if one.same_as is not None:
        given = things.get(await _head(conn, like, one.same_as, at) or "")
        if given is None:
            return Meant(nobody=True)
        if given in open_:
            return Meant(given, names=names)
        if person:
            return Meant(given=given, nobody=True)
    elif person:
        return Meant(nobody=True)
    else:
        given = None
    keys, name = {*map(name_key, names)}, name_key(one.name)
    called = sorted((row for row in open_ if row.thing and keys & _names(row)), key=lambda row: (
        row.ended, name_key(row.name) != name, _scope(row) != limits))
    for row in called:  # A name of something that was replaced or taken in means what it is now.
        if now := things.get(await _head(conn, like, row.id, at) or ""):
            return Meant(now, given, names=names)
    return Meant(None, given, names=names, like=() if given else tuple(sorted(
        (id_ for id_ in alike if id_ in things), key=lambda id_: name not in _names(things[id_]))))


async def _head(
    conn: AsyncConnection, like: RowFacts, id_: str, at: datetime | None,
) -> str | None:
    """What an entity is now; None where who may know it and the note may not know a step of it."""
    e, m = ENTITY.c, EDGE.c
    planes = ("exposure", "lineage", "origin_room")
    since, joined = (sa.true() if at is None else c.asserted_at <= at for c in (e, m))
    given = (await conn.execute(sa.select(*(e[name] for name in planes)).where(
        e.unit == like.unit, e.id == id_))).one_or_none()
    if given is None:
        return None
    both = _both(limits_of(like), limits_of(given))
    for _ in range(MOST_VERSIONS):
        newer = (await conn.execute(sa.select(
            e.id, *(e[name] for name in planes),
        ).where(e.unit == like.unit, e.replaces == id_, since).union_all(sa.select(
            m.dst_id, *(m[name] for name in planes),
        ).where(m.unit == like.unit, m.src_id == id_, m.type == "merged_into",
                m.state == "live", joined)))).first()
        if newer is None:
            return id_
        if not covers(limits_of(newer), None, both, None):
            return None
        id_ = newer.id
    return None


async def call_it_too(
    conn: AsyncConnection, like: RowFacts, row: Any, names: Collection[str],
) -> None:
    """Give an entity the names it lacks, in place: its row history keeps it as it was. One with
    other limits than the note is known to more people, who may not be told the note's names."""
    new = [name for name in names if name_key(name) not in _names(row)]
    if new and _scope(row) == _scope(like):
        await conn.execute(sa.update(ENTITY).where(
            ENTITY.c.unit == like.unit, ENTITY.c.id == row.id,
        ).values(aliases=[*(row.aliases or ()), *new]))


async def places_are(
    conn: AsyncConnection, row: RowFacts, claim: CreateClaim, joined: Mapping[str, list[str]],
) -> frozenset[str]:
    """Keep with each place of a claim what it was linked to now, or else before; all of these."""
    now = tuple(replace(place, entities=tuple(
        joined.get(name_key(place.name)) or place.entities)) for place in claim.places)
    if now != claim.places:
        await conn.execute(sa.update(CLAIM).where(
            CLAIM.c.unit == row.unit, CLAIM.c.id == row.id,
        ).values(places=[place.to_json() for place in now]))
    return frozenset(id_ for place in now for id_ in place.entities)


def _no_longer(names: set[str], before: str, now: str) -> bool:
    """Whether a text named it, as a word of its own, and another does not, not even in a word."""
    return not any(name in now for name in names) and any(
        re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", before) for name in names)


async def links_given_up(
    conn: AsyncConnection, claim: CreateClaim, base: RowFacts, linked: Collection[str],
    places: Collection[str],
) -> set[str]:
    """What the version before was about and a revision is not, or is linked to already. `places`,
    those there are now, speak for the links of places, `about` for people, `entities` for all
    other things, or else the text: its writer had to give a list, and may give [] by habit."""
    n, c = ENTITY.c, CLAIM.c
    was = {id_ for place in places_from_json(base.parts.get("places")) for id_ in place.entities}
    rows = await conn.execute(sa.select(
        n.id, n.name, n.aliases, is_thing(n).label("thing"), c.title, c.summary, c.content, c.value,
    ).join(EDGE, sa.and_(EDGE.c.unit == n.unit, EDGE.c.dst_id == n.id)).join(
        CLAIM, sa.and_(c.unit == EDGE.c.unit, c.id == EDGE.c.src_id)).where(
        n.unit == base.unit, EDGE.c.src_id == base.id, EDGE.c.type == "about"))
    about = claim.replace_about or any(link.type == "about" for link in claim.links)

    def given_up(row: Any) -> bool:
        if row.id in linked or not row.thing:
            return row.id in linked or about
        if row.id in places or row.id in was:
            return row.id not in places
        before = [row.title, row.summary, _content_text(row.content), row.value]
        # What its writer left out has yet to be said, and tells nothing.
        now = [claim.title or row.title, claim.summary or row.summary, claim.content, claim.value]
        return claim.replace_entities or _no_longer(_names(row), *(
            name_key(" ".join(text_fragments(text))) for text in (before, now)))

    return {row.id for row in rows if given_up(row)}
