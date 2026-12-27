"""The resource tree and the channel observations that survive a directory outage."""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from urllib.parse import quote, unquote

from nora.domain.access_contract import (
    Action,
    Identity,
    Question,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    Statement,
    Verdict,
    evaluate,
)
from nora.domain.lineage import PORTAL
from nora.domain.management import Scope, ScopeKind
from nora.domain.ports import ChannelDirectory
from nora.domain.self_presence import PLATFORM_NAMES

DEFAULT_WORKSPACE = "default"
#: The digits of a channel's id that tell two rooms of one name apart, unless they need more.
_ENDING = 4
log = logging.getLogger(__name__)


def readable_key(key: str) -> str:
    """A unit's key as a name for people: `board-games` is "Board games"."""
    words = " ".join(key.replace("_", " ").replace("-", " ").split())
    return words[:1].upper() + words[1:] or key


def fold_room_name(name: str) -> str:
    return " ".join(name.split()).casefold()


def _is_among(name: str, channels: Iterable[str]) -> bool:
    return fold_room_name(name) in {fold_room_name(channel) for channel in channels}


@dataclass(frozen=True)
class Conversation:
    """File room or space settings alongside the existing persons listing."""

    platform: str
    ids: frozenset[str]         # Primary and alternate ids match identically.
    persons: frozenset[str] | None   # None admits every sender.
    label: str = ""
    tools: frozenset[str] = frozenset()
    location: bool = False
    primary_id: str = ""
    unit: str = "nora"
    ambient: bool = False
    home_room: bool = False
    proactive: bool = False
    description: str | None = None
    voice: bool = False
    music_channel: str | None = None
    guild: str = ""
    ignore: frozenset[str] = frozenset()
    ambient_channels: frozenset[str] = frozenset()
    #: The same two choices where the tables make them: by channel id, whatever it is called.
    ignored_ids: frozenset[str] = frozenset()
    ambient_ids: frozenset[str] = frozenset()
    discovered: bool = False
    #: The channel's own name, where another room of the unit has it too and `label` differs.
    channel_name: str = ""

    @property
    def absorbed(self) -> bool:
        """Whether this room feeds reflection."""
        return not self.discovered or self.ambient

    def ignores(self, channel_id: str, name: str) -> bool:
        """Whether this server's entry keeps the channel from being a room."""
        return channel_id in self.ignored_ids or _is_among(name, self.ignore)


@dataclass(frozen=True)
class ChannelObservation:
    guild_id: str
    channel_id: str
    name: str
    retired: bool = False
    registered: bool = False
    #: The category the channel stands in: "" for none, None when that is not known.
    category: str | None = None


class DiscoveredRooms:
    """Latest channel sightings and the rooms that have been registered from them. `live_only`:
    this process follows another's record, and answers nothing of a space it cannot list."""

    def __init__(
        self, *, live_only: bool = False, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.live_only, self.clock = live_only, clock
        #: When each space's last whole listing was read from its source, by `clock`.
        self.listed_at: dict[str, float] = {}
        self._guilds: dict[str, dict[str, ChannelObservation]] = {}
        self._pending: dict[tuple[str, str], ChannelObservation] = {}
        self._listings: dict[str, frozenset[str]] = {}
        self._pending_listings: dict[str, frozenset[str]] = {}
        #: Raised by every change of a sighting, so a reader knows that its reading still stands.
        self.revision = 0

    def restore(self, rows: Iterable[ChannelObservation]) -> None:
        self.revision += 1
        for row in rows:
            known = self._guilds.setdefault(row.guild_id, {})
            if self.live_only or row.channel_id not in known:
                known[row.channel_id] = row

    def observed(self, guild_id: str) -> tuple[ChannelObservation, ...]:
        rows = self._guilds.get(guild_id, {})
        return tuple(rows[channel_id] for channel_id in sorted(rows))

    def apply_listing(
        self, guild_id: str, listing: Mapping[str, str] | None,
        categories: Mapping[str, str] | None = None,
    ) -> None:
        """Record a whole listing. Unknown `categories` leave each channel's as it was."""
        if listing is None:
            return
        channel_ids = frozenset(listing)
        if self._listings.get(guild_id) != channel_ids:
            self._listings[guild_id] = channel_ids
            self._pending_listings[guild_id] = channel_ids
        known = self._guilds.setdefault(guild_id, {})
        for channel_id, name in listing.items():
            old = known.get(channel_id) or ChannelObservation(guild_id, channel_id, name)
            category = old.category if categories is None else categories.get(channel_id, "")
            self._put(replace(old, name=name, retired=False, category=category))
        for channel_id in known.keys() - channel_ids:
            self._put(replace(known[channel_id], retired=True))

    def register(self, row: ChannelObservation) -> None:
        if not row.registered:
            self._put(replace(row, registered=True))

    def _put(self, row: ChannelObservation) -> None:
        known = self._guilds[row.guild_id]
        if known.get(row.channel_id) != row:
            known[row.channel_id] = row
            self.revision += 1
            self._pending[row.guild_id, row.channel_id] = row

    def pending(self) -> tuple[tuple[ChannelObservation, ...], dict[str, frozenset[str]]]:
        return tuple(self._pending.values()), self._pending_listings.copy()

    def saved(
        self, rows: Iterable[ChannelObservation], listings: Mapping[str, frozenset[str]],
    ) -> None:
        for row in rows:
            key = row.guild_id, row.channel_id
            if self._pending.get(key) == row:
                del self._pending[key]
        for guild_id, channel_ids in listings.items():
            if self._pending_listings.get(guild_id) == channel_ids:
                del self._pending_listings[guild_id]


#: A space's channel names by id, and the categories they stand in when those are known.
_Listing = tuple[Mapping[str, str], Mapping[str, str] | None]
_Sighting = tuple[Conversation, ChannelObservation]


@dataclass(frozen=True)
class _Reading:
    """The rooms one reading of the channel directory gave, and what they were read from."""

    listings: tuple[_Listing | None, ...]
    revision: int
    rooms: tuple[tuple[RegisteredResource, Conversation], ...]
    by_id: Mapping[tuple[str, str], tuple[RegisteredResource, Conversation]]
    #: Each unit's channels that exist but give no room until they have a name.
    nameless: Mapping[str, frozenset[str]]


def unit_address(unit: str) -> ResourceAddress:
    # A slash encodes the empty key because quoting encodes literal slashes.
    return ResourceAddress(ResourceKind.UNIT, quote(unit, safe="") or "/")


def workspace_address(workspace: str) -> ResourceAddress:
    return ResourceAddress(ResourceKind.WORKSPACE, quote(workspace, safe=""))


def space_address(platform: str, guild_id: str) -> ResourceAddress:
    return ResourceAddress(ResourceKind.SPACE, f"{quote(platform, safe='')}/{quote(guild_id)}")


def room_address(platform: str, primary_id: str) -> ResourceAddress:
    key = f"{quote(platform, safe='')}/{quote(primary_id)}"
    return ResourceAddress(ResourceKind.GROUP_ROOM, key)


def _told_apart(
    rooms: Iterable[_Sighting], taken: Callable[[str, str], bool],
) -> dict[tuple[str, str], str]:
    """A label for each channel whose name is not its own: its category, else its id's ending."""
    rooms = tuple(rooms)
    names = Counter((entry.unit, fold_room_name(row.name)) for entry, row in rooms)
    clashing = [(entry.unit, fold_room_name(row.name), row) for entry, row in rooms
                if names[entry.unit, fold_room_name(row.name)] > 1 or taken(entry.unit, row.name)]
    by_category = {(row.guild_id, row.channel_id): f"{row.name} ({' '.join(row.category.split())})"
                   for _, _, row in clashing if row.category and row.category.strip()}
    offered = Counter((unit, fold_room_name(by_category[row.guild_id, row.channel_id]))
                      for unit, _, row in clashing
                      if (row.guild_id, row.channel_id) in by_category)

    def free(unit: str, label: str, own: int) -> bool:
        key = unit, fold_room_name(label)
        return offered[key] == own and not names[key] and not taken(unit, label)

    labels = {}
    for unit, name, row in clashing:
        label = by_category.get((row.guild_id, row.channel_id), "")
        if not label or not free(unit, label, 1):
            rivals = [other.channel_id for its_unit, its_name, other in clashing
                      if (its_unit, its_name) == (unit, name) and other is not row]
            for size in range(min(_ENDING, len(row.channel_id)), len(row.channel_id) + 1):
                ending = row.channel_id[-size:]
                label = f"{row.name} ({ending})"
                if free(unit, label, 0) and not any(cid.endswith(ending) for cid in rivals):
                    break
        labels[row.guild_id, row.channel_id] = label
    return labels


class PolicyRegistry:
    """Declared resources with the current view of discovered rooms."""

    def __init__(
        self, conversations: tuple[Conversation, ...], *,
        units: Mapping[str, str], units_declared: bool,
        declared_ids: dict[tuple[str, str], Conversation],
        spaces: Mapping[tuple[str, str], Conversation],
        voice_rooms: Mapping[tuple[str, str], Conversation],
        music_rooms: Mapping[tuple[str, str], Conversation],
        channels: ChannelDirectory | None, discovery: DiscoveredRooms | None,
        primary: str | None, direct_tools: frozenset[str] = frozenset(),
        given_spaces: Mapping[tuple[str, str], Conversation] | None = None,
    ) -> None:
        self._declared = tuple(room for room in conversations if not room.guild)
        self._ids = declared_ids
        if not self._ids:
            self._ids.update(
                ((room.platform, cid), room) for room in self._declared for cid in room.ids
            )
        self._spaces = spaces or {
            (space.platform, space.guild): space for space in conversations if space.guild
        }
        #: Servers whose only rooms are those with an entry: a parent, and nothing is discovered.
        self._given = given_spaces or {}
        self._channels = channels
        self._discovery = discovery if discovery is not None else DiscoveredRooms()
        self._units_declared = units_declared
        self._room_units = frozenset(room.unit for room in conversations)
        self._workspaces_by_unit = (
            dict(units) if units_declared else dict.fromkeys(self._room_units, DEFAULT_WORKSPACE)
        )
        self._voice = voice_rooms
        self._music = music_rooms
        self._primary = primary
        self.direct_tools = direct_tools
        self._resources: dict[ResourceAddress, RegisteredResource] = {}
        self._workspace_addresses = frozenset(
            workspace_address(workspace)
            for workspace in (
                set(self._workspaces_by_unit.values()) if units_declared else {DEFAULT_WORKSPACE}
            )
        )
        for workspace in self._workspace_addresses:
            self._resources[workspace] = RegisteredResource(workspace, None)
        for unit, workspace_id in self._workspaces_by_unit.items():
            address = unit_address(unit)
            parent = workspace_address(workspace_id)
            self._resources[address] = RegisteredResource(address, parent)
        for (platform, guild_id), space in (*self._spaces.items(), *self._given.items()):
            address = space_address(platform, guild_id)
            self._resources[address] = RegisteredResource(
                address, unit_address(space.unit),
            )
        for room in self._declared:
            primary_id = room.primary_id or min(room.ids, default="")
            address = room_address(room.platform, primary_id)
            parent = self._room_parent(room)
            self._resources[address] = RegisteredResource(address, parent)
        self._names = {(room.unit, fold_room_name(room.label))
                       for room in (*conversations, *self._given.values())}
        self._network_names = {name.casefold() for name in PLATFORM_NAMES.values()}
        self._discovery_complete = not self._spaces
        self._discovery_failures = 0
        self._unlisted: frozenset[ResourceAddress] = frozenset()
        self._reading: _Reading | None = None

    def _room_parent(self, room: Conversation) -> ResourceAddress:
        for cid in room.ids:
            guild_id, separator, _ = cid.partition("/")
            if separator and ((room.platform, guild_id) in self._spaces
                              or (room.platform, guild_id) in self._given):
                return space_address(room.platform, guild_id)
        return unit_address(room.unit)

    def primary_unit(self) -> ResourceAddress | None:
        if self._primary is None:
            return None
        return unit_address(self._primary)

    def register_direct_rooms(self, statements: frozenset[Statement]) -> None:
        primary = self.primary_unit()
        if primary is None:
            return
        identities = {
            statement.subject for statement in statements
            if statement.action is Action.DIRECT and isinstance(statement.subject, Identity)
        }
        for identity in identities:
            question = Question(identity, False, Action.DIRECT, primary)
            if evaluate(question, statements, self) is Verdict.ALLOWED:
                address = ResourceAddress(ResourceKind.DIRECT_ROOM, identity.id)
                self._resources[address] = RegisteredResource(address, primary)

    def direct_room_identity(self, address: ResourceAddress) -> Identity | None:
        if address.kind is ResourceKind.DIRECT_ROOM and self.lookup(address) is not None:
            return Identity(address.key)
        return None

    def workspaces(self) -> frozenset[ResourceAddress]:
        return self._workspace_addresses

    def registered(self) -> tuple[RegisteredResource, ...]:
        return (*self._resources.values(), *(held for held, _ in self._read_rooms()))

    def lookup(self, address: ResourceAddress) -> RegisteredResource | None:
        declared = self._resources.get(address)
        primary = self.primary_unit()
        if declared is None and address.kind is ResourceKind.DIRECT_ROOM and primary is not None:
            # Every identity's room exists while there is a primary unit; only `direct` admits.
            return RegisteredResource(address, primary)
        if declared is not None or address.kind is not ResourceKind.GROUP_ROOM:
            return declared
        platform, _, cid = address.key.partition("/")
        discovered, _ = self._discovered_for(unquote(platform), unquote(cid))
        return discovered if discovered is not None and discovered.address == address else None

    def conversation(self, platform: str, cid: str) -> Conversation | None:
        if platform == PORTAL:
            return self._portal_room(cid)
        declared = self._ids.get((platform, cid))
        if declared is not None:
            return declared
        resource, room = self._discovered_for(platform, cid)
        return room if resource is not None and not resource.retired else None

    def _portal_room(self, person: str) -> Conversation | None:
        """The person's portal room, made on the spot; answering it grants nothing."""
        if self._primary is None or not person or person != person.strip():
            return None
        return Conversation(
            platform=PORTAL, ids=frozenset({person}), persons=frozenset({person}),
            tools=self.direct_tools, primary_id=person, unit=self._primary,
        )

    def rooms(self) -> tuple[Conversation, ...]:
        return (*self._declared, *(room for held, room in self._read_rooms() if not held.retired))

    def in_space(self, platform: str, cid: str) -> bool:
        """Whether `cid` names a channel of a whole-server entry: a room that
        exists only through the channel directory, never by its own entry."""
        guild_id, separator, channel_id = cid.partition("/")
        return bool(separator and channel_id) and (platform, guild_id) in self._spaces

    def refresh(self) -> None:
        self._read_rooms()

    def _discovered_for(
        self, platform: str, cid: str,
    ) -> tuple[RegisteredResource | None, Conversation | None]:
        guild_id, separator, channel_id = cid.partition("/")
        if not separator or not channel_id or (platform, guild_id) not in self._spaces:
            return None, None
        return self._read_directory().by_id.get((platform, cid), (None, None))

    @property
    def discovery_complete(self) -> bool:
        """Whether every declared space had a live channel listing on the last read."""
        return self._discovery_complete

    @property
    def unlisted_spaces(self) -> frozenset[ResourceAddress]:
        """The spaces whose channels the last read could not list."""
        return self._unlisted

    @property
    def live_only(self) -> bool:
        """Whether access to a space's rooms is unavailable, not as last seen, while this
        process cannot list it."""
        return self._discovery.live_only

    def unsettled(self, unit: str) -> frozenset[str]:
        """What `unit`'s whole-server entries leave out only for now: each channel whose name is
        blank, by its id, and `guild/` for each server that cannot be listed."""
        nameless = self._read_directory().nameless.get(unit, frozenset())
        return nameless | {
            f"{guild_id}/" for (platform, guild_id), space in self._spaces.items()
            if space.unit == unit and space_address(platform, guild_id) in self._unlisted
        }

    def room_unknown(self, platform: str, cid: str) -> bool:
        """Whether `cid` lies in a space whose rooms are not known now, without an entry of its
        own; what is remembered of it answers nothing."""
        if not self.live_only or (platform, cid) in self._ids or not self.in_space(platform, cid):
            return False
        self._read_directory()
        return space_address(platform, cid.partition("/")[0]) in self._unlisted

    def described(self) -> tuple[tuple[RegisteredResource, Conversation | None], ...]:
        """Every registered resource with its entry, from one read of the channel directory:
        a space's declared entry, a group room's settings, retired or not; `None` otherwise."""
        rooms = {
            (room.platform, room.primary_id or min(room.ids, default="")): room
            for room in self._declared
        }
        declared: list[tuple[RegisteredResource, Conversation | None]] = []
        for held in self._resources.values():
            platform, _, rest = (unquote(part) for part in held.address.key.partition("/"))
            entry: Conversation | None = None
            if held.address.kind is ResourceKind.SPACE:
                entry = self._spaces.get((platform, rest)) or self._given.get((platform, rest))
            elif held.address.kind is ResourceKind.GROUP_ROOM:
                entry = rooms.get((platform, rest))
            declared.append((held, entry))
        return (*declared, *self._read_rooms())

    @property
    def discovery_failures(self) -> int:
        """Count of discovery reads that could not list every declared space."""
        return self._discovery_failures

    def _read_rooms(self) -> tuple[tuple[RegisteredResource, Conversation], ...]:
        return self._read_directory().rooms

    def _read_directory(self) -> _Reading:
        """Ask for every space's channels, and build the rooms anew only when something changed."""
        listings = tuple(self._listing(guild_id) for _, guild_id in self._spaces)
        self._unlisted = frozenset(
            space_address(*space) for space, listing in zip(self._spaces, listings, strict=True)
            if listing is None
        )
        self._discovery_complete = not self._unlisted
        if not self._discovery_complete:
            self._discovery_failures += 1
        last = self._reading
        if last is None or (last.listings, last.revision) != (listings, self._discovery.revision):
            rooms, nameless = self._rooms_from(listings)
            by_id = {(room.platform, room.primary_id): (held, room) for held, room in rooms}
            # Copied: a directory may change the mapping it gave.
            kept = tuple(
                None if listing is None
                else (dict(listing[0]), None if listing[1] is None else dict(listing[1]))
                for listing in listings
            )
            last = self._reading = _Reading(
                kept, self._discovery.revision, rooms, by_id, nameless)
        for (_, guild_id), listing in zip(self._spaces, listings, strict=True):
            if listing is not None and self._channels is not None:
                self._discovery.listed_at[guild_id] = (
                    self._discovery.clock() - self._channels.listing_age(guild_id=guild_id))
        return last

    def _listing(self, guild_id: str) -> _Listing | None:
        if self._channels is None:
            return None
        try:
            channels = self._channels.guild_channels(guild_id=guild_id)
            if channels is None:
                return None
            return channels, self._channels.guild_categories(guild_id=guild_id)
        except Exception as exc:  # noqa: BLE001 - an adapter failure is an unavailable read.
            log.warning("channel directory read unavailable (%s)", type(exc).__name__)
            return None

    def _rooms_from(
        self, listings: tuple[_Listing | None, ...],
    ) -> tuple[tuple[tuple[RegisteredResource, Conversation], ...], dict[str, frozenset[str]]]:
        if self._channels is None:
            return (), {}
        observations: list[_Sighting] = []
        listed_guilds: set[str] = set()
        for ((_, guild_id), entry), listing in zip(self._spaces.items(), listings, strict=True):
            if listing is not None:
                self._discovery.apply_listing(guild_id, *listing)
                listed_guilds.add(guild_id)
            observations.extend((entry, row) for row in self._discovery.observed(guild_id))
        found: list[_Sighting] = []
        nameless: dict[str, frozenset[str]] = {}
        for entry, row in observations:
            cid = f"{row.guild_id}/{row.channel_id}"
            if (entry.platform, cid) in self._ids or self._excludes(entry, row):
                continue
            if not fold_room_name(row.name):
                if not row.retired:
                    nameless[entry.unit] = nameless.get(entry.unit, frozenset()) | {cid}
                continue
            if not row.registered:
                if row.retired or row.guild_id not in listed_guilds:
                    continue
                self._discovery.register(row)
            found.append((entry, row))
        labels = _told_apart((room for room in found if not room[1].retired), self._name_taken)
        rooms = []
        for entry, row in found:
            cid = f"{row.guild_id}/{row.channel_id}"
            label = labels.get((row.guild_id, row.channel_id), row.name)
            room = self._discovered_room(entry, cid, row.name, label)
            resource = RegisteredResource(
                room_address(room.platform, cid), space_address(room.platform, row.guild_id),
                retired=row.retired,
            )
            rooms.append((resource, room))
        return tuple(rooms), nameless

    def _name_taken(self, unit: str, name: str) -> bool:
        """Whether an entry of the unit is labelled so, or a network is called so."""
        folded = fold_room_name(name)
        return (unit, folded) in self._names or folded in self._network_names

    def _excludes(self, entry: Conversation, row: ChannelObservation) -> bool:
        """Whether this channel is no room whatever it is called: without an id no row names it."""
        if not row.channel_id.strip():
            return True
        if entry.ignores(row.channel_id, row.name):
            return True
        music = self._music.get((entry.platform, entry.guild))
        return music is not None and music.music_channel == row.channel_id

    def _discovered_room(
        self, entry: Conversation, cid: str, name: str, label: str,
    ) -> Conversation:
        ambient = (entry.ambient or cid.partition("/")[2] in entry.ambient_ids
                   or _is_among(name, entry.ambient_channels))
        return Conversation(
            platform=entry.platform, ids=frozenset({cid}), primary_id=cid,
            persons=entry.persons, unit=entry.unit, label=label, tools=entry.tools,
            description=entry.description, location=entry.location,
            ambient=ambient, discovered=True, channel_name="" if label == name else name,
        )

    def workspace_of(self, unit: str) -> str | None:
        return self._workspaces_by_unit.get(unit) if self._units_declared else DEFAULT_WORKSPACE

    def unit_workspaces(self) -> dict[str, str]:
        return {
            unit: self.workspace_of(unit) or DEFAULT_WORKSPACE for unit in sorted(self._room_units)
        }

    def location_flags(self, unit: str) -> set[bool]:
        return {
            room.location for room in (*self._declared, *self._spaces.values()) if room.unit == unit
        }

    def voice_room(self, platform: str, guild_id: str) -> Conversation | None:
        return self._voice.get((platform, guild_id))

    def music_channels(self, platform: str) -> dict[str, str]:
        """Each server's channel for music announcements, by the server's id."""
        return {guild_id: room.music_channel for (held, guild_id), room in self._music.items()
                if held == platform and room.music_channel is not None}

    def home_rooms(self) -> dict[str, Conversation]:
        return {room.unit: room for room in self._declared if room.home_room}

    def spaces(self) -> tuple[tuple[str, str, str], ...]:
        """Declared spaces as `(platform, guild_id, unit)` triples."""
        return tuple(
            (platform, guild_id, space.unit)
            for (platform, guild_id), space in sorted(self._spaces.items())
        )

    def space_unit(self, platform: str, guild_id: str) -> str | None:
        where = platform, guild_id
        space = self._spaces.get(where) or self._given.get(where)
        return space.unit if space is not None else None

    def given_spaces(self) -> frozenset[tuple[str, str]]:
        """The servers that take no new channel, as `(platform, guild_id)`; none of `spaces`."""
        return frozenset(self._given)

    def address_of(self, scope: Scope) -> ResourceAddress | None:
        """Convert `scope` to its one canonical `ResourceAddress`, or `None` when unknown.
        Every id a room carries maps to the room's one address."""
        if scope.kind is ScopeKind.WORKSPACE:
            addr = workspace_address(scope.id)
            return addr if self.lookup(addr) is not None else None
        if scope.kind is ScopeKind.UNIT:
            addr = unit_address(scope.id)
            return addr if self.lookup(addr) is not None else None
        platform, sep, rest = scope.id.partition("/")
        if not sep or not platform.strip() or not rest.strip():
            return None
        if scope.kind is ScopeKind.SPACE:
            addr = space_address(platform, rest)
            return addr if self.lookup(addr) is not None else None
        return self.room_resource(platform, rest)

    def room_resource(self, platform: str, cid: str) -> ResourceAddress | None:
        """The one address of the room `(platform, cid)` names: a portal room is its person's
        direct room; `None` when no room carries it."""
        convo = self.conversation(platform, cid)
        if convo is None:
            return None
        if convo.platform == PORTAL:
            return ResourceAddress(ResourceKind.DIRECT_ROOM, convo.primary_id)
        return room_address(convo.platform, convo.primary_id or min(convo.ids, default=""))
