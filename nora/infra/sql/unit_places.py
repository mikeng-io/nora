"""What names a unit in its rows: its key, its rooms and its servers. A room that several units
had is known by stretches: from when until when which of them had it, so that a row which says only
where it was written is told apart by the time it was written at. A server that several units had
rooms in is told apart by nothing, so nobody erases one of them."""

from __future__ import annotations

import re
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

_POLICY, _DISCORD = "policy.toml", "discord"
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
    # Its servers in which another unit has or had a room, or had the whole.
    split: tuple[str, ...] = field(default=(), compare=False)

    @property
    def shared(self) -> frozenset[Place]:
        return frozenset(one.place for one in self.stretches)


def arrivals_of(erasing: Erasing) -> Callable[[str, str, int | None], bool | None]:
    """Tells whether what arrived in a room of a platform at a time is the unit's; None when
    nobody can tell. A room of its server is the unit's though no row ever named it."""
    def whose(platform: str, chat: str, at: int | None) -> bool | None:
        server = _guild(("room", platform, chat))
        if room_key(platform, chat) in erasing.rooms or (server and server[2] in erasing.guilds):
            return True
        place = ("room", platform, chat)
        if place not in erasing.shared:
            return False
        return next((one.own for one in erasing.stretches if at is not None
                     and one.place == place and one.since <= at <= one.until), None)
    return whose


#: Where a settings file has words and people, who may be called as a unit is.
_WORDS = re.compile(r"(^|\.)(persons|name|label|description)(\[\d+\])?$")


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
    elif isinstance(value, str) and value in wanted and not _WORDS.search(at):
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
    said = {(_place(*named), whose == unit)
            for text in texts for named, whose in text.places.items()}
    named_so = {*said, *((place, own) for place, _, own in registry.marks)}
    found = {place for place in {*(place for place, own in named_so if own),
                                 *await _spoken_in(conn, unit)}
             if place not in kept and place[1:] not in private}
    # A server that a room of the unit lies in is the unit's, with every room of it.
    servers = {guild for place in found if (guild := _guild(place))} | {
        place for place in found if place[0] == "space"} | {
        ("space", _DISCORD, one) for one in (() if before is None else before.guilds)}
    rooms_there, split = await _in_servers(conn, unit, servers)
    split |= {server for place, own in named_so if not own
              and (server := _guild(place) or place) in servers}
    found |= servers | rooms_there
    apart = {place for place in found if place[0] == "room" and _guild(place) is None}
    stretches = await _stretches(conn, unit, apart, [*registry.marks, *_said_marks(
        texts, apart, unit)])
    several = {one.place for one in stretches if not one.own}
    whole = {place for place in found - several if (_guild(place) or place) not in split}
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
        split=_in_order(server[2] for server in split),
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
    return ("space" if platform == _DISCORD and "/" not in native else "room", platform, native)


def _guild(place: Place) -> Place | None:
    # A Signal room's id may have a slash of its own.
    kind, platform, native = place
    guild, slash, _ = native.partition("/")
    return ("space", platform, guild) if (kind, platform) == ("room", _DISCORD) and slash else None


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


def _said_marks(texts: Iterable[_Text], rooms: Collection[Place], unit: str) -> list[_Mark]:
    return [(room, at, said == unit) for text in texts for room in rooms
            if (said := text.places.get(room[1:])) for at in (text.since, text.until)]


async def _in_servers(
    conn: AsyncConnection, unit: str, servers: Collection[Place],
) -> tuple[set[Place], set[Place]]:
    """Every room of these servers that a record names, and in which of them another unit is."""
    rooms: set[Place] = set()
    split: set[Place] = set()
    if not servers:
        return rooms, split
    for row in await conn.execute(sa.text(f"""
            SELECT id, bool_or(unit <> :unit) AS others FROM ({_RECORDS}) r
            WHERE platform = :discord AND strpos(id, '/') > 0
              AND split_part(id, '/', 1) = ANY(:servers) GROUP BY id
            """).bindparams(sa.bindparam("servers", type_=pg.ARRAY(sa.Text))),  # noqa: S608
            {"unit": unit, "discord": _DISCORD, "servers": [one[2] for one in servers]}):
        rooms.add(room := ("room", _DISCORD, row.id))
        if row.others and (server := _guild(room)):
            split.add(server)
    return rooms, split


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


#: Every record of a room, when it was made and the unit that it says.
_RECORDS = """
    SELECT platform, conversation_id AS id, ts AS at, unit FROM messages
    UNION ALL SELECT platform, conversation_id, received_ms, unit FROM platform_observation
    UNION ALL SELECT platform, conversation_id, created_at, unit FROM tag_trace
    UNION ALL SELECT platform, conversation_id, received_ms, payload #>> '{handoff,unit}'
    FROM bridge_event"""
# In the order of time; as often as the unit changes from this one to another or back, a new run
# begins.
_RUNS = f"""
    WITH rooms AS (SELECT * FROM unnest(:platforms, :ids) a(platform, id)),
    marks AS (
        SELECT platform, id, at, unit = :unit AS own FROM ({_RECORDS}) r
        WHERE unit IS NOT NULL AND (platform, id) IN (SELECT platform, id FROM rooms)
        UNION ALL SELECT * FROM unnest(:said_platforms, :said_ids, :said_at, :said_own)),
    turns AS (
        SELECT *, (own IS DISTINCT FROM lag(own) OVER w)::int AS turned FROM marks
        WINDOW w AS (PARTITION BY platform, id ORDER BY at, own)),
    runs AS (
        SELECT *, sum(turned) OVER (PARTITION BY platform, id ORDER BY at, own) AS run FROM turns)
    SELECT 'room' AS kind, platform, id, own, min(at) AS since, max(at) AS until FROM runs
    GROUP BY platform, id, run, own ORDER BY platform, id, min(run)"""  # noqa: S608


async def _stretches(
    conn: AsyncConnection, unit: str, rooms: Collection[Place], marks: Collection[_Mark],
) -> list[Stretch]:
    """Which unit had each room; between one's last record and another's first nobody can tell."""
    said, texts = [one for one in marks if one[0] in rooms], pg.ARRAY(sa.Text)
    query = sa.text(_RUNS).bindparams(
        *(sa.bindparam(name, type_=texts) for name in (
            "platforms", "ids", "said_platforms", "said_ids")),
        sa.bindparam("said_at", type_=pg.ARRAY(sa.BigInteger)),
        sa.bindparam("said_own", type_=pg.ARRAY(sa.Boolean)))
    rows: list[Any] = list(await conn.execute(query, {
        "unit": unit, "platforms": [one[1] for one in rooms], "ids": [one[2] for one in rooms],
        "said_platforms": [one[0][1] for one in said], "said_ids": [one[0][2] for one in said],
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
