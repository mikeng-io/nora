"""Source restrictions inherited by derived rows.
Graph rows store a set of `[kind, subject, origin]` entries, while per-section
records store a mapping of section names to sets. An entry may also hold the
lineage of an item it reads. Per-room predicates live in `nora.agent.lineage`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from nora.domain.acquaintances import AcquaintanceLink, LinksNotRead
from nora.domain.rollup import room_key

__all__ = [
    "ACQUAINTANCE",
    "BODY",
    "CONFIDENCES",
    "FACE",
    "HOLD_OPEN",
    "I_OWE",
    "KINDS",
    "LINEAGE_MODES",
    "MESSAGE",
    "PERCEPTION",
    "PLATFORMS",
    "PLAY",
    "PORTAL",
    "PRESENCE",
    "REASONING_MODES",
    "ROW",
    "SOCIAL",
    "UNRESOLVED",
    "WORKING_SET",
    "Lineage",
    "LineageEntry",
    "LineageMode",
    "LiveRoom",
    "RenderRoom",
    "RoomFacts",
    "message",
    "note_revision_lineage",
    "own_room_lineage",
    "room_key",
    "room_ref",
    "social_subjects",
    "split_room",
    "unresolved",
]

#: The lineage kinds a per-room predicate is written for. Closed: a kind not
#: here has no predicate, and `nora.agent.lineage` denies it outside its
#: origin room.
MESSAGE = "message"
#: Where another kind has its subject: this `message` is known to be words (`said`).
SAID = "said"
PRESENCE = "presence"
FACE = "face"
SOCIAL = "social"
PLAY = "play"
PERCEPTION = "perception"
#: The row tells something of the person `subject`, whom Nora knew of before they joined. It limits
#: who is shown the row and says nothing of where it is from, so it is no source by itself.
ACQUAINTANCE = "acquaintance"
KINDS: frozenset[str] = frozenset({
    MESSAGE, PRESENCE, FACE, SOCIAL, PLAY, PERCEPTION, ACQUAINTANCE,
})

#: A citation code could not resolve. Deliberately NOT in `KINDS`: it is an
#: unknown kind, and requires an origin room on the entry.
UNRESOLVED = "unresolved"

#: The section names today's schemas have (module docstring).
ROW = "row"
BODY = "body"
WORKING_SET = "working_set"
#: Room Standing's `hold_open` and `i_owe` sections
#: (`nora.domain.standing.Standing.hold_open`/`.i_owe`). `Where it stands` is
#: `BODY`; `Found, not yet given` is `WORKING_SET`.
HOLD_OPEN = "hold_open"
I_OWE = "i_owe"

#: Keep reasoning and confidence aligned with database checks. Migrations freeze their own
#: vocabulary.
REASONING_MODES: tuple[str, ...] = (
    "computed", "told", "deduced", "induced", "abduced", "said",
)
CONFIDENCES: tuple[str, ...] = ("low", "medium", "high")


@dataclass(frozen=True, slots=True)
class LineageEntry:
    """One source and its nested reads; triples carry no reads."""

    kind: str
    subject: str | None = None
    origin: str | None = None
    reads: tuple[LineageEntry, ...] = ()

    def to_json(self) -> list[Any]:
        out: list[Any] = [self.kind, self.subject, self.origin]
        if self.reads:
            out.append([r.to_json() for r in self.reads])
        return out

    @classmethod
    def from_json(cls, raw: Any, *, origin: str | None = None) -> LineageEntry:
        """Treat malformed entries as unresolved because dropping one weakens disclosure
        restrictions and raising loses the entire block.
        """
        if not isinstance(raw, list | tuple) or len(raw) not in (3, 4):
            return cls(kind=UNRESOLVED, origin=origin)
        kind, subject, entry_origin = raw[0], raw[1], raw[2]
        reads_raw = raw[3] if len(raw) == 4 else []
        if (
            not isinstance(kind, str) or not kind
            or (subject is not None and not isinstance(subject, str))
            or (entry_origin is not None and not isinstance(entry_origin, str))
            or not isinstance(reads_raw, list | tuple)
        ):
            return cls(kind=UNRESOLVED, origin=origin)
        return cls(
            kind=kind, subject=subject, origin=entry_origin,
            reads=tuple(cls.from_json(r, origin=entry_origin) for r in reads_raw),
        )

    def _key(self) -> tuple[Any, ...]:
        return (self.kind, self.subject or "", self.origin or "",
                tuple(r._key() for r in self.reads))


def _canonical(entries: Iterable[LineageEntry]) -> tuple[LineageEntry, ...]:
    """Canonicalize sets so equivalent rows compare and serialize identically."""
    unique = {e._key(): e for e in entries}
    for entry in tuple(unique.values()):  # One not known to be words takes the known one in.
        if entry.kind == MESSAGE and entry.subject is None:
            unique.pop(replace(entry, subject=SAID)._key(), None)
    return tuple(unique[k] for k in sorted(unique))


@dataclass(frozen=True, slots=True)
class Lineage:
    """Hashable lineage by section. For graph rows, an empty set carries no
    source restrictions. For sectioned records, a missing section is unknown.
    """

    sections: tuple[tuple[str, tuple[LineageEntry, ...]], ...] = ()

    @classmethod
    def of(cls, sections: Mapping[str, Iterable[LineageEntry]]) -> Lineage:
        return cls(sections=tuple(
            (name, _canonical(entries)) for name, entries in sorted(sections.items())
        ))

    def section(self, name: str) -> tuple[LineageEntry, ...]:
        """The entries of `name`; `()` (unknown) when the row has none."""
        for section, entries in self.sections:
            if section == name:
                return entries
        return ()

    def entries(self) -> Iterable[LineageEntry]:
        """Visit each entry and the evidence it reads."""
        pending = [entry for _, entries in self.sections for entry in entries]
        while pending:
            entry = pending.pop()
            yield entry
            pending.extend(entry.reads)

    def union(self, other: Lineage) -> Lineage:
        """Every entry of both, section by section: what a row that rests on
        both rests on (a set)."""
        merged: dict[str, list[LineageEntry]] = {}
        for lineage in (self, other):
            for name, entries in lineage.sections:
                merged.setdefault(name, []).extend(entries)
        return Lineage.of(merged)

    def plain(self) -> Lineage:
        """The same sources, none of them known to be words: all that is asked but for telling."""
        return Lineage.of({name: [
            replace(e, subject=None) if e.kind == MESSAGE else e for e in entries
        ] for name, entries in self.sections})

    def to_json(self) -> list[Any] | dict[str, Any]:
        """The array for a row-level set (the only section is `ROW`), the
        object of arrays otherwise (module docstring)."""
        if [name for name, _ in self.sections] == [ROW]:
            return [e.to_json() for e in self.sections[0][1]]
        return {name: [e.to_json() for e in entries] for name, entries in self.sections}

    @classmethod
    def from_json(cls, raw: Any, *, origin: str | None = None) -> Lineage:
        """The column's value as read back: an array is the row's one set
        (`ROW`), an object is per section. Anything else reads as `Lineage()`,
        every section unknown."""
        if isinstance(raw, list | tuple):
            if not raw:
                return cls()
            return cls.of({ROW: [LineageEntry.from_json(e, origin=origin) for e in raw]})
        if not isinstance(raw, Mapping):
            return cls()
        sections: dict[str, list[LineageEntry]] = {}
        for name, entries in raw.items():
            if not isinstance(name, str):
                continue
            if not isinstance(entries, list | tuple):
                sections[name] = [LineageEntry(kind=UNRESOLVED, origin=origin)]
                continue
            sections[name] = [LineageEntry.from_json(e, origin=origin) for e in entries]
        return cls.of(sections)


#: The platform of what is said on Nora's own surface, whichever client says it.
PORTAL = "portal"

#: The platforms a room key may start with. A reference whose prefix is not one
#: of these is a bare conversation id.
PLATFORMS: frozenset[str] = frozenset({
    "signal", "discord", "whatsapp", "instagram", "telegram", PORTAL,
})


def split_room(ref: str) -> tuple[str | None, str]:
    """`platform:conversation_id` as its two parts, or `(None, ref)` for a
    bare conversation id."""
    platform, sep, conversation_id = ref.partition(":")
    if sep and platform in PLATFORMS and conversation_id:
        return platform, conversation_id
    return None, ref


def room_ref(platform: str | None, room: str | None) -> str | None:
    """The room a row records. With its platform known, a conversation id is always qualified,
    even one that looks like `platform:id`; without it, a room inherited from a row stays."""
    if not room or not platform:
        return room or None
    return room_key(platform, room)


def social_subjects(lineage: Lineage) -> frozenset[str]:
    """Every post author reached by the row, including nested reads."""
    return frozenset(
        entry.subject for entry in lineage.entries()
        if entry.kind == SOCIAL and entry.subject is not None
    )


def message(room: str) -> LineageEntry:
    """`message:<room>`: the row rests on something said in `room`, a room
    key (`room_key`): no subject, the room as origin."""
    return LineageEntry(kind=MESSAGE, subject=None, origin=room)


def said(room: str) -> LineageEntry:
    """As `message`, and known to be words said there. What was done, seen or kept in a room is
    `message` too, so only this lets a unit that tells across its rooms tell it."""
    return LineageEntry(kind=MESSAGE, subject=SAID, origin=room)


def unresolved(origin: str | None) -> LineageEntry:
    """A citation that could not be resolved; shown only in `origin`."""
    return LineageEntry(kind=UNRESOLVED, origin=origin)


#: `[lineage] mode` (config.toml). `off`: blocks render as before and nothing
#: is computed. `shadow`: computed and reported on the prefill span, rendered
#: as before. `on`: a section that fails is not rendered.
LineageMode = Literal["off", "shadow", "on"]
LINEAGE_MODES: tuple[str, ...] = ("off", "shadow", "on")


@dataclass(frozen=True, slots=True)
class RoomFacts:
    """What `policy.toml` says about one room, as the predicates need it.
    `persons` is `None` for a `*` room."""

    platform: str
    ids: frozenset[str]
    unit: str
    persons: frozenset[str] | None
    location: bool = False
    #: Show only the policy label, or an empty string when absent.
    label: str = ""
    #: An empty key means no culture binding. Keep this storage key out of model input.
    primary_id: str = ""
    #: Who of `persons` is in the room; `None` where the policy's list says both.
    present: frozenset[str] | None = None
    #: Its member list holds somebody who is nobody Nora knows, or was not counted. `persons` is
    #: then None, and `present` says who of the list is known.
    unnamed: bool = False
    #: Where anyone may look, every identity Nora knows who may; None in any other room, and where
    #: that could not be read.
    anyone: frozenset[str] | None = None
    #: Whether its unit has what is said in its group rooms open to all of it.
    tells_across_rooms: bool = False

    @property
    def in_room(self) -> frozenset[str]:
        """Whose own things may be shown here: a wider grant to view puts nobody in the room."""
        return (self.persons if self.present is None else self.present) or frozenset()

    @property
    def references(self) -> frozenset[str]:
        """Everything a record may name this room by. A bare id never names a portal room: it
        would be a person's id."""
        full = frozenset(room_key(self.platform, ref) for ref in self.ids)
        return full if self.platform == PORTAL else full | self.ids

    def is_room(self, ref: str | None) -> bool:
        """Whether `ref`, a room key or a bare conversation id, names this
        room."""
        if ref is None:
            return False
        platform, conversation_id = split_room(ref)
        if platform != self.platform and (platform is not None or self.platform == PORTAL):
            # A bare id never names a portal room: it would be a person's id.
            return False
        return conversation_id in self.ids


@dataclass(frozen=True, slots=True)
class LiveRoom:
    """The room's roster as read at render time (`Room.scope()`): who is in it
    now, how many accounts map to nobody, and whether it could be read."""

    person_ids: frozenset[str]
    unnamed: int = 0
    available: bool = True
    degraded: bool = False
    #: Nobody was asked who is there: these are who may look at the room, by its records.
    recorded: bool = False
    #: Every id of the `unnamed` accounts; None where they were only counted.
    accounts: frozenset[str] | None = field(default=None, repr=False)

    @property
    def everybody_known(self) -> bool:
        """Whether the whole list was read and every account on it is somebody registered."""
        return (self.available and not self.degraded and not self.unnamed
                and bool(self.person_ids))


@dataclass(frozen=True, slots=True)
class RenderRoom:
    """A room of None is outside policy and receives no derived output. When live is None, deny
    predicates that require a roster, such as presence.
    """

    room: RoomFacts | None
    rooms: tuple[RoomFacts, ...] = ()
    circles: tuple[frozenset[str], ...] = ()
    live: LiveRoom | None = None
    mode: LineageMode = "off"
    content_checks: bool = True
    aliases: Mapping[str, str] = field(default_factory=dict, repr=False)
    unknown_members: bool = False  # some room's members could not be read just now
    circles_unread: bool = False  # nor who shares where they are
    #: Which acquaintance is whom in this unit; None where nothing here can tell.
    links: tuple[AcquaintanceLink, ...] | LinksNotRead | None = field(default=None, repr=False)

    def canonical(self, person_id: str) -> str:
        return self.aliases.get(person_id, person_id)

    def with_live(self, live: LiveRoom | None) -> RenderRoom:
        return RenderRoom(
            room=self.room, rooms=self.rooms, circles=self.circles,
            live=replace(live, person_ids=frozenset(self.canonical(p) for p in live.person_ids))
            if live is not None else None, aliases=self.aliases,
            mode=self.mode, content_checks=self.content_checks,
            unknown_members=self.unknown_members, circles_unread=self.circles_unread,
            links=self.links,
        )

    def resolve(self, ref: str | None) -> tuple[RoomFacts, ...]:
        """Every policy room `ref` (a room key, or a bare conversation id)
        names in B's unit. A bare id carries no platform (a note's
        `established_in`), so the unit is what makes that lookup one room."""
        if ref is None or self.room is None:
            return ()
        unit = self.room.unit
        return tuple(r for r in self.rooms if r.unit == unit and r.is_room(ref))


def note_revision_lineage(
    *, cited: Iterable[int], rooms: Mapping[int, str], origin: str,
    origin_key: str | None, first: bool, evidence_room: str | None = None,
    rollup_lineages: Mapping[str, Lineage | None] | None = None,
) -> Lineage:
    """Include cited lineage, the writing room when known and the establishing room on the first
    revision. Unresolved references restrict display to the origin.
    """
    ids = frozenset(cited)
    here = origin_key or origin
    entries = [message(rooms[i]) for i in ids if i in rooms]
    for key in sorted(rollup_lineages or ()):
        row = (rollup_lineages or {}).get(key)
        reached = [] if row is None else [e for _, es in row.sections for e in es]
        entries.extend(reached or [unresolved(here)])
    if first:
        entries.append(message(origin_key) if origin_key else unresolved(here))
    if evidence_room:
        entries.append(message(evidence_room))
    if ids - rooms.keys() or not entries:
        entries.append(unresolved(here))
    return Lineage.of({ROW: entries})


def own_room_lineage(room: str, sections: Iterable[str], *, keyed: bool = True) -> Lineage:
    """Restrict folded rows to their own room. Without a recorded platform, retain only
    unresolved lineage because no message key can be established.
    """
    entries = (message(room), unresolved(room)) if keyed else (unresolved(room),)
    return Lineage.of(dict.fromkeys(sections, entries))


@dataclass(frozen=True)
class LineageSnapshot:
    """Per room: everyone allowed to view it (`None` when open, unknown or `unnamed`), and who of
    them is on its member list."""

    members: Mapping[str, frozenset[str] | None]
    present: Mapping[str, frozenset[str]]
    circles: tuple[frozenset[str], ...]
    aliases: Mapping[str, str]
    #: An answer was unavailable, so `members` may deny somebody it would allow later.
    unknown: bool = False
    #: Rooms closed only because their list, or their server's, has somebody who is nobody she
    #: knows, or has no count.
    unnamed: frozenset[str] = frozenset()
    #: Who shares where they are could not be read, so `circles` is empty.
    circles_unread: bool = False
    #: For each room where anyone may look, the known identities who may (`RoomFacts.anyone`).
    anyone: Mapping[str, frozenset[str] | None] = field(default_factory=dict)
