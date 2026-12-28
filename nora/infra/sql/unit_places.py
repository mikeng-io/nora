"""What names a unit in its rows: its key, its rooms and its servers. A place that several units
had is known by stretches: from when until when which of them had it, so that a row which says only
where it was written is told apart by the time it was written at."""

from __future__ import annotations

import time
import tomllib
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.computer import computer_scope, computer_unit_scope
from nora.domain.identity import room_handle
from nora.domain.managed import room_scope_id
from nora.domain.observations import object_handle
from nora.domain.resource_registry import room_address, space_address, unit_address
from nora.domain.rollup import room_key

__all__ = ["BoundIn", "Erasing", "Place", "Stretch", "arrivals_of", "find_places", "names_one",
           "naming"]

#: The units a text of `policy.toml` has, and the unit of each room and server by platform and id.
BoundIn = Callable[[str], tuple[Collection[str], Mapping[tuple[str, str], str]]]

#: A room or a server: "room" or "space", the platform, and its own id there.
Place = tuple[str, str, str]

_POLICY = "policy.toml"
# Before the first and after the last record of a place there is no other to tell apart from.
_EVER, _NEVER = -(1 << 62), 1 << 62


@dataclass(frozen=True, slots=True)
class Stretch:
    """A time in which one unit had a place, both ends counted: this one's own, or another's."""

    place: Place
    since: int
    until: int
    own: bool


@dataclass(frozen=True, slots=True)
class Erasing:
    """All that names one unit, and the bytes that its rows named."""

    unit: str
    # Its key and those of its rooms and servers, in every spelling a row may have. Only places
    # that no other unit ever had are in these four.
    names: tuple[str, ...]
    rooms: tuple[str, ...] = ()
    chats: tuple[str, ...] = ()
    guilds: tuple[str, ...] = ()
    # What it and the places it has now are called in the registry and in operations.
    keys: tuple[str, ...] = ()
    handles: tuple[str, ...] = ()
    hashes: tuple[str, ...] = ()
    # A run began and has not finished.
    begun: bool = False
    # Places another unit had too, and ids that a room on another platform has as well.
    stretches: tuple[Stretch, ...] = ()
    doubled: tuple[str, ...] = ()
    # The recorded texts of policy.toml that have the unit, without the one in use.
    revisions: tuple[str, ...] = ()
    # Whether the one in use has it.
    in_force: bool = field(default=False, compare=False)
    # Per table, the rows of other units that may repeat what was said here.
    echoes: Mapping[str, int] = field(default_factory=dict, compare=False)
    # How many of its places another unit was given since a run began.
    taken: int = field(default=0, compare=False)
    # What a place that several units had is called, by that place.
    spelled: Mapping[Place, tuple[str, ...]] = field(default_factory=dict, compare=False)

    @property
    def shared(self) -> frozenset[Place]:
        return frozenset(one.place for one in self.stretches)


def arrivals_of(erasing: Erasing) -> Callable[[str, str, int | None], bool | None]:
    """Tells whether what arrived in a room of a platform at a time is the unit's; None when
    nobody can tell."""
    def whose(platform: str, chat: str, at: int | None) -> bool | None:
        if room_key(platform, chat) in erasing.rooms:
            return True
        place = ("room", platform, chat)
        if place not in erasing.shared:
            return False
        return next((one.own for one in erasing.stretches if at is not None
                     and one.place == place and one.since <= at <= one.until), None)
    return whose


def naming(value: object, wanted: Collection[str], at: str = "") -> Iterator[str]:
    """Where a settings file has one of these as a value, or as the name of a unit's table."""
    if isinstance(value, Mapping):
        for name, inner in value.items():
            here = f"{at}.{name}" if at else str(name)
            if at == "units" and name in wanted:
                yield here
            yield from naming(inner, wanted, here)
    elif isinstance(value, list):
        for number, inner in enumerate(value, 1):
            yield from naming(inner, wanted, f"{at}[{number}]")
    elif isinstance(value, str) and value in wanted:
        yield at


def names_one(text: str, wanted: Collection[str]) -> bool:
    """Whether a settings file names one of these. Of one that nobody can read any more it is
    enough that the word stands in it."""
    try:
        return any(naming(tomllib.loads(text), wanted))
    except tomllib.TOMLDecodeError:
        return any(one in text for one in wanted)


async def find_places(
    conn: AsyncConnection, unit: str, bound_in: BoundIn, in_file: str,
    before: Erasing | None = None,
) -> Erasing:
    """Everything that names the unit, from the registry, the settings as they were read and the
    rows of its rooms. A place whose stretches an unfinished run kept is not looked at again."""
    registry = await _registry(conn, unit)
    texts, revisions, in_force = await _policies(conn, unit, bound_in, in_file)
    kept = frozenset() if before is None else before.shared
    private = await _private(conn)
    said = {_place(*named) for text in texts for named, whose in text.places.items()
            if whose == unit}
    own = {place for place, _, own in registry.marks if own}
    found = {place for place in {*own, *said, *await _spoken_in(conn, unit)}
             if place not in kept and place[1:] not in private}
    # A server that a room of the unit lies in is the unit's as far as no other has rooms there.
    found |= {guild for place in found if (guild := _guild(place)) and guild not in kept}
    stretches = await _stretches(
        conn, unit, found, [*_registry_marks(registry, found), *_said_marks(texts, found, unit)])
    several = {one.place for one in stretches if not one.own}
    whole = found - several
    doubled = await _doubled(conn, {place for place in found if place[0] == "room"}, whole)

    named = {unit, unit_address(unit).key, computer_unit_scope(unit)}
    handles = {object_handle("unit", unit_address(unit).key)}
    for place in whole:
        named |= _spelled(place, registry) - doubled
        handles |= _handles(place)
    # What the registry has without an address is known by its id alone.
    named |= registry.now - {key for keys in registry.keys.values() for key in keys}
    rooms = {place for place in whole if place[0] == "room"}
    return Erasing(
        unit, _in_order(named | handles), _in_order(room_key(*one[1:]) for one in rooms),
        _in_order({one[2] for one in rooms} - doubled),
        _in_order(one[2] for one in whole if one[0] == "space"),
        keys=_in_order(registry.now | registry.itself | {unit, unit_address(unit).key}),
        handles=_in_order(handles),
        stretches=tuple(one for one in stretches if one.place in several),
        doubled=_in_order(doubled), revisions=revisions, in_force=in_force,
        spelled={place: _in_order((_spelled(place, registry) | _handles(place)) - doubled)
                 for place in several})


def _in_order(said: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(said)))


def _spelled(place: Place, registry: _Registry) -> set[str]:
    kind, platform, native = place
    said = {native, *registry.keys.get(place, ())}
    if kind == "space":
        return said | {space_address(platform, native).key}
    return said | {room_key(platform, native), room_address(platform, native).key,
                   room_scope_id(platform, native), computer_scope(platform, native)}


def _handles(place: Place) -> set[str]:
    kind, platform, native = place
    if kind == "space":
        return {object_handle(kind, space_address(platform, native).key)}
    return {object_handle(kind, room_address(platform, native).key),
            room_handle(room_key(platform, native))}


def _place(platform: str, native: str) -> Place:
    """What an id in the settings names: a server of Discord has no slash in it."""
    return ("space" if platform == "discord" and "/" not in native else "room", platform, native)


def _guild(place: Place) -> Place | None:
    # A Signal room's id may have a slash of its own.
    kind, platform, native = place
    guild, slash, _ = native.partition("/")
    return ("space", platform, guild) if (kind, platform) == ("room", "discord") and slash else None


#: When a place was which unit's, as one record says it: true for the unit under erasing.
_Mark = tuple[Place, int, bool]


@dataclass(frozen=True, slots=True)
class _Registry:
    marks: tuple[_Mark, ...]
    # The registry's ids for a place, all that it calls those the unit has now, and the unit's id.
    keys: Mapping[Place, tuple[str, ...]]
    now: frozenset[str]
    itself: frozenset[str]


async def _registry(conn: AsyncConnection, unit: str) -> _Registry:
    """The rooms and servers of the registry, now and at every earlier time."""
    itself = frozenset(await conn.scalars(sa.text(
        "SELECT id::text FROM resource WHERE kind = 'unit' AND slug = :unit"), {"unit": unit}))
    had = (await conn.execute(sa.text("""
        WITH had AS (
            SELECT h.image->>'id' AS id, h.image->>'unit_id' AS unit, h.recorded_at AS since,
                   coalesce(h.superseded_at, now()) AS until
            FROM row_history h WHERE h.table_name IN ('room', 'space') AND h.op <> 'delete'
            UNION ALL SELECT id::text, unit_id::text, now(), now() FROM room
            UNION ALL SELECT id::text, unit_id::text, now(), now() FROM space),
        lies AS (
            SELECT platform::text, native_id, use, coalesce(room_id, space_id)::text AS id
            FROM platform_address
            UNION SELECT h.image->>'platform', h.image->>'native_id', h.image->>'use',
                         coalesce(h.image->>'room_id', h.image->>'space_id')
            FROM row_history h WHERE h.table_name = 'platform_address')
        SELECT CASE lies.use WHEN 'space' THEN 'space' ELSE 'room' END AS kind,
               lies.platform, lies.native_id,
               CASE WHEN lies.use IN ('space', 'room') THEN had.id END AS id,
               had.unit = ANY(:itself) AS own,
               (extract(epoch FROM had.since) * 1000)::bigint AS since,
               (extract(epoch FROM had.until) * 1000)::bigint AS until
        FROM had JOIN lies USING (id) WHERE had.unit IS NOT NULL AND lies.native_id IS NOT NULL
        """).bindparams(sa.bindparam("itself", type_=pg.ARRAY(sa.Text))),
        {"itself": sorted(itself)})).all()
    keys: dict[Place, set[str]] = {}
    marks: list[_Mark] = []
    for row in had:
        place = (str(row.kind), str(row.platform), str(row.native_id))
        # A channel that a server keeps for music, or that is left out, has no id of its own.
        keys.setdefault(place, set()).update({row.id} if row.id else ())
        marks += [(place, row.since, row.own), (place, max(row.since, row.until - 1), row.own)]
    now: set[str] = set()
    for row in await conn.execute(sa.text("""
            SELECT 'room' AS kind, r.id::text, a.platform::text, a.native_id FROM room r
            LEFT JOIN platform_address a ON a.room_id = r.id AND a.is_main
            WHERE r.unit_id::text = ANY(:itself)
            UNION ALL SELECT 'space', s.id::text, a.platform::text, a.native_id FROM space s
            LEFT JOIN platform_address a ON a.space_id = s.id AND a.use = 'space'
            WHERE s.unit_id::text = ANY(:itself)
            """).bindparams(sa.bindparam("itself", type_=pg.ARRAY(sa.Text))),
            {"itself": sorted(itself)}):
        address = space_address if row.kind == "space" else room_address
        now |= {row.id} | ({address(row.platform, row.native_id).key} if row.native_id else set())
    return _Registry(tuple(marks), {place: _in_order(named) for place, named in keys.items()},
                     frozenset(now), itself)


def _registry_marks(registry: _Registry, found: Collection[Place]) -> list[_Mark]:
    """A room that the registry does not name for itself is of the unit that has its server."""
    unnamed: dict[Place, list[Place]] = {}
    for place in found:
        if (guild := _guild(place)) and place not in registry.keys:
            unnamed.setdefault(guild, []).append(place)
    return [*registry.marks, *((room, at, own) for place, at, own in registry.marks
                               for room in unnamed.get(place, ()))]


@dataclass(frozen=True, slots=True)
class _Text:
    """What a policy.toml said, from when it was read until the next one was."""

    since: int
    until: int
    places: Mapping[tuple[str, str], str]


async def _policies(
    conn: AsyncConnection, unit: str, bound_in: BoundIn, in_file: str,
) -> tuple[list[_Text], tuple[str, ...], bool]:
    """The texts, those that have the unit, and whether the one in use has it."""
    loads = [(int(row.at), row.content_sha256, row.content) for row in await conn.execute(sa.text(
        "SELECT (extract(epoch FROM c.loaded_at) * 1000)::bigint AS at, c.content_sha256, "
        "b.content FROM config_revision c LEFT JOIN revision_blob b ON b.sha256 = c.content_sha256 "
        "WHERE c.file = :file ORDER BY c.loaded_at, c.id"), {"file": _POLICY})]
    now = int(time.time() * 1000)
    bound = {sha: bound_in(text) for sha, text in dict(one[1:] for one in loads).items()
             if text is not None}
    ends = [*(at for at, _, _ in loads[1:]), now]
    texts = [_Text(at, max(at, end - 1), bound[sha][1])
             for (at, sha, _), end in zip(loads, ends, strict=False) if sha in bound]
    in_use = loads[-1][1] if loads else None
    has = {sha for sha, (units, _) in bound.items() if unit in units}
    return ([*texts, _Text(now, now, bound_in(in_file)[1])], _in_order(has - {in_use}),
            in_use in has)


def _said_marks(texts: Iterable[_Text], found: Collection[Place], unit: str) -> list[_Mark]:
    marks: list[_Mark] = []
    for text in texts:
        inside: dict[tuple[str, str], set[str]] = {}
        for (platform, native), whose in text.places.items():
            inside.setdefault((platform, native.partition("/")[0]), set()).add(whose)
        for place in found:
            kind, platform, native = place
            # A room with an entry of its own is not of its server's.
            said = text.places.get((platform, native)) or text.places.get(
                (platform, (_guild(place) or place)[2]))
            units = inside.get((platform, native), set()) if kind == "space" else (
                {said} if said else set())
            marks += [(place, at, whose == unit)
                      for whose in units for at in (text.since, text.until)]
    return marks


async def _spoken_in(conn: AsyncConnection, unit: str) -> set[Place]:
    return {("room", row.platform, row.id) for row in await conn.execute(sa.text("""
        SELECT platform, conversation_id AS id FROM messages
        WHERE unit = :unit AND conversation_type = 'group'
        UNION SELECT platform, conversation_id FROM platform_observation WHERE unit = :unit
        UNION SELECT platform, conversation_id FROM bridge_event
        WHERE payload #>> '{handoff,unit}' = :unit AND conversation_type = 'group'"""),
        {"unit": unit})}


async def _private(conn: AsyncConnection) -> set[tuple[str, str]]:
    """A person's private chats. They are theirs: only a row there that says the unit is its."""
    return {(row.platform, row.id) for row in await conn.execute(sa.text(
        "SELECT DISTINCT platform, conversation_id AS id FROM messages "
        "WHERE conversation_type <> 'group' UNION SELECT DISTINCT platform, conversation_id "
        "FROM bridge_event WHERE conversation_type <> 'group'"))}


# Every record of a place that says a unit, in the order of time; as often as that changes from
# this unit to another or back, a new run begins. A room of a server is a record of the server too.
_RUNS = """
    WITH rooms AS (
        SELECT platform, id FROM unnest(:kinds, :platforms, :ids) a(kind, platform, id)
        WHERE kind = 'room'),
    guilds AS (
        SELECT id FROM unnest(:kinds, :platforms, :ids) a(kind, platform, id)
        WHERE kind = 'space' AND platform = 'discord'),
    records AS (
        SELECT platform, conversation_id AS id, ts AS at, unit FROM messages
        UNION ALL SELECT platform, conversation_id, received_ms, unit FROM platform_observation
        UNION ALL SELECT platform, conversation_id, created_at, unit FROM tag_trace
        UNION ALL SELECT platform, conversation_id, received_ms, payload #>> '{handoff,unit}'
        FROM bridge_event),
    marks AS (
        SELECT 'room' AS kind, platform, id, at, unit = :unit AS own FROM records
        WHERE unit IS NOT NULL AND ((platform, id) IN (SELECT platform, id FROM rooms)
            OR platform = 'discord' AND split_part(id, '/', 1) IN (SELECT id FROM guilds))
        UNION ALL SELECT * FROM unnest(:said_kinds, :said_platforms, :said_ids, :said_at,
                                       :said_own)),
    placed AS (
        SELECT * FROM marks
        UNION ALL SELECT 'space', platform, split_part(id, '/', 1), at, own FROM marks
        WHERE kind = 'room' AND platform = 'discord' AND strpos(id, '/') > 0),
    turns AS (
        SELECT *, (own IS DISTINCT FROM lag(own) OVER w)::int AS turned FROM placed
        WHERE (kind, platform, id) IN (SELECT * FROM unnest(:kinds, :platforms, :ids))
        WINDOW w AS (PARTITION BY kind, platform, id ORDER BY at, own)),
    runs AS (
        SELECT *, sum(turned) OVER (PARTITION BY kind, platform, id ORDER BY at, own) AS run
        FROM turns)
    SELECT kind, platform, id, own, min(at) AS since, max(at) AS until FROM runs
    GROUP BY kind, platform, id, run, own ORDER BY kind, platform, id, min(run)"""


async def _stretches(
    conn: AsyncConnection, unit: str, places: Collection[Place], marks: Collection[_Mark],
) -> list[Stretch]:
    """Which unit had each place; between one's last record and another's first nobody can tell."""
    asked = sorted(places)
    # What the settings say of a server's rooms is asked of the server too.
    said = [one for one in marks if one[0] in places or _guild(one[0]) in places]
    texts, numbers = pg.ARRAY(sa.Text), pg.ARRAY(sa.BigInteger)
    query = sa.text(_RUNS).bindparams(
        *(sa.bindparam(name, type_=texts) for name in (
            "kinds", "platforms", "ids", "said_kinds", "said_platforms", "said_ids")),
        sa.bindparam("said_at", type_=numbers),
        sa.bindparam("said_own", type_=pg.ARRAY(sa.Boolean)))
    rows: list[Any] = list(await conn.execute(query, {
        "unit": unit, **{name: [one[at] for one in asked]
                         for at, name in enumerate(("kinds", "platforms", "ids"))},
        **{name: [one[0][at] for one in said]
           for at, name in enumerate(("said_kinds", "said_platforms", "said_ids"))},
        "said_at": [one[1] for one in said], "said_own": [one[2] for one in said]}))
    found: list[Stretch] = []
    for number, row in enumerate(rows):
        place = (row.kind, row.platform, row.id)
        first = number == 0 or tuple(rows[number - 1][:3]) != place
        last = number == len(rows) - 1 or tuple(rows[number + 1][:3]) != place
        # Two units within the same millisecond leave it to neither.
        since = _EVER if first else max(int(row.since), int(rows[number - 1].until) + 1)
        until = _NEVER if last else min(int(row.until), int(rows[number + 1].since) - 1)
        if since <= until:
            found.append(Stretch(place, since, until, bool(row.own)))
    return found


async def _doubled(
    conn: AsyncConnection, rooms: Collection[Place], whole: Collection[Place],
) -> set[str]:
    """The ids that a room which is not the unit's alone has too, on another platform."""
    seen: dict[str, set[str]] = {}
    for row in await conn.execute(sa.text("""
        SELECT DISTINCT platform, conversation_id AS id FROM messages
        WHERE conversation_id = ANY(:ids)
        UNION SELECT platform, conversation_id FROM platform_observation
        WHERE conversation_id = ANY(:ids)
        UNION SELECT platform, conversation_id FROM bridge_event WHERE conversation_id = ANY(:ids)
        UNION SELECT platform, conversation_id FROM tag_trace WHERE conversation_id = ANY(:ids)
        UNION SELECT platform::text, native_id FROM platform_address WHERE native_id = ANY(:ids)
        """).bindparams(sa.bindparam("ids", type_=pg.ARRAY(sa.Text))),
            {"ids": sorted({native for _, _, native in rooms})}):
        seen.setdefault(row.id, set()).add(row.platform)
    return {native for native, platforms in seen.items() if len(platforms) > 1
            and any(("room", platform, native) not in whole for platform in platforms)}
