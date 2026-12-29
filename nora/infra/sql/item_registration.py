"""Identity and scope for observed rows written in a source transaction."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, fields, is_dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql import FromClause
from sqlalchemy.sql.dml import Insert

from nora.domain.cues import graph_item_cues
from nora.domain.graph_stimuli import EVENT_CUES, PICK_EVENT, EmissionPolicy, GraphStimulus
from nora.domain.identity import listed_units
from nora.domain.lineage import PORTAL, room_key, room_ref
from nora.domain.managed import MembershipState, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.source_health import STATUS_SCOPE
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, pointer_id, room_hub_ref
from nora.infra.sql.graph_revocations import visible_message_parent
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.managed_registration import _canonical_person as canonical_person_in
from nora.infra.sql.schema import MESSAGES, PLATFORM_OBSERVATION
from nora.infra.version import DEFAULT_MANIFEST_PATH

if TYPE_CHECKING:
    from nora.access import IdentityAccess
    from nora.domain.models import NormalizedMessage, PersonRef

log = logging.getLogger(__name__)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
DEFAULT_EMISSION_POLICY = EmissionPolicy()
_PER_UNIT_SOURCES = frozenset({
    "activity_event",
    "social_item", "social_item_count", "social_item_state", "social_poll", "presence_event",
})


def stimulates_graph_item(
    source: str, *, own: bool = False, failed: bool = False, platform: str | None = None,
    event_kind: str | None = None, emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
) -> bool:
    return failed or (not own and emission.stimulates(source, platform, event_kind))


def emission_names(table: sa.Table) -> tuple[sa.ColumnElement[Any], sa.ColumnElement[Any]]:
    """The platform and event kind a stored row's arrival was judged by at intake."""
    c = table.c
    kind: sa.ColumnElement[Any] = c.get("source_kind", c.get("event", sa.null()))
    if table is PLATFORM_OBSERVATION:
        kind = sa.case((sa.and_(kind == "offer", c.operation == "revise"), PICK_EVENT), else_=kind)
    return (
        (
            c.source
            if table.name == "activity_event"
            else c.get("network", c.get("platform", sa.null()))
        ).label("platform"),
        kind.label("event_kind"),
    )


def item_stimulus(
    source: str, *, unit: str, graph_id: str, at: datetime,
    room: str | None = None, identity: str | None = None,
    cues: tuple[str, ...] = (), own: bool = False, failed: bool = False,
    platform: str | None = None, event_kind: str | None = None,
    emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
) -> GraphStimulus | None:
    """Build the arrival stimulus for one registered item when it stimulates."""
    if not stimulates_graph_item(source, own=own, failed=failed, platform=platform,
                                 event_kind=event_kind, emission=emission):
        return None
    cues = cues or EVENT_CUES.get((source, event_kind or ""), ())
    return GraphStimulus(
        unit, "failed_act" if failed else "strong_cue" if cues else "new_item",
        graph_id, at, source, room, identity, cues, platform=platform, event_kind=event_kind,
    )


async def raise_item_stimulus(
    conn: AsyncConnection, source: str, *, unit: str, graph_id: str, at: datetime,
    room: str | None = None, identity: str | None = None,
    cues: tuple[str, ...] = (), own: bool = False, failed: bool = False,
    platform: str | None = None, event_kind: str | None = None,
    emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
) -> bool:
    """Raise the arrival stimulus for one registered item when it stimulates."""
    stimulus = item_stimulus(source, unit=unit, graph_id=graph_id, at=at, room=room,
                             identity=identity, cues=cues, own=own, failed=failed,
                             platform=platform, event_kind=event_kind, emission=emission)
    if stimulus is None:
        return False
    await SqlGraphStimuli.append_in(conn, stimulus)
    return True


def epoch_ms(value: int | None) -> datetime | None:
    return None if value is None else _EPOCH + timedelta(milliseconds=value)


def item_graph_id(table: str, key: tuple[Any, ...], unit: str) -> str:
    identity = (table, key, unit) if table in _PER_UNIT_SOURCES else (table, key)
    wire = json.dumps(identity, default=str, ensure_ascii=False)
    return f"item:{hashlib.sha256(wire.encode()).hexdigest()}"


def item_graph_id_in(
    table: str, key: Iterable[sa.ColumnElement[Any]], unit: sa.ColumnElement[str],
) -> sa.ColumnElement[str]:
    fields: tuple[sa.ColumnElement[Any], ...] = (
        sa.cast(table, sa.Text), sa.func.json_build_array(*key),
    )
    if table in _PER_UNIT_SOURCES:
        fields = (*fields, unit)
    encoded = sa.cast(sa.func.json_build_array(*fields), sa.Text)
    return sa.func.concat("item:", sa.func.encode(
        sa.func.sha256(sa.func.convert_to(encoded, "UTF8")), "hex",
    ))


class _Conversation(Protocol):
    @property
    def unit(self) -> str: ...

    @property
    def platform(self) -> str: ...

    @property
    def ids(self) -> Set[str]: ...

    @property
    def persons(self) -> Set[str] | None: ...


class RegistrationPolicy(Protocol):
    @property
    def conversations(self) -> Sequence[_Conversation]: ...

    def named_units(self) -> frozenset[str]: ...

    def conversation(self, platform: str, conversation_id: str) -> _Conversation | None: ...

    def rooms(self) -> Sequence[_Conversation]: ...


class _Membership(Protocol):
    @property
    def circle_id(self) -> str | None: ...

    @property
    def person_id(self) -> str: ...


class RegistrationPersons(Protocol):
    @property
    def by_person(self) -> Mapping[str, PersonRef]: ...

    @property
    def life360(self) -> Sequence[_Membership]: ...

    def resolve(self, platform: str, sender_id: str) -> PersonRef | None: ...

    def subject_id_for(self, person_id: str) -> str: ...


@dataclass(frozen=True, slots=True)
class ItemPointers:
    graph_id: str
    unit: str
    people: tuple[str, ...]
    room: str | None
    occurred_at: datetime | None
    asserted_at: datetime | None
    own: bool = False
    source_key: str | None = None


def _item_candidates(items: list[dict[str, Any]]) -> FromClause:
    data = sa.func.jsonb_to_recordset(sa.literal(items, type_=JSONB)).table_valued(
        sa.column("graph_id", sa.Text), sa.column("unit", sa.Text),
        sa.column("room", sa.Text), sa.column("people", ARRAY(sa.Text)),
        sa.column("occurred_at", sa.DateTime(timezone=True)),
        sa.column("asserted_at", sa.DateTime(timezone=True)), sa.column("own", sa.Boolean),
        sa.column("source_key", sa.Text),
    ).render_derived(with_types=True)
    c = data.c
    common = (c.graph_id, c.unit, c.room, c.occurred_at, c.asserted_at)
    return sa.union_all(
        sa.select(*common, sa.literal("identity").label("pointer_kind"),
                  sa.func.unnest(c.people).label("ref")),
        sa.select(*common, sa.literal("room"), c.room).where(c.room.is_not(None)),
        sa.select(*common, sa.literal("nora"), sa.literal("nora")).where(c.own),
        sa.select(*common, sa.literal("source"), c.source_key).where(c.source_key.is_not(None)),
    ).cte("pointer_candidates")


def _item_edges(candidates: FromClause, targets: list[dict[str, str]]) -> FromClause:
    target = sa.func.jsonb_to_recordset(sa.literal(targets, type_=JSONB)).table_valued(
        *(sa.column(name, sa.Text) for name in ("unit", "pointer_kind", "ref", "target", "quoted")),
    ).render_derived(with_types=True)
    c, t = candidates.c, target.c
    # IDs hash the original Python JSON wire shape. The target is escaped once per pointer.
    wire = sa.func.concat('["', c.graph_id, '", ', t.quoted, ']')
    edge_id = sa.func.concat("item-about:", sa.func.encode(
        sa.func.sha256(sa.func.convert_to(wire, "UTF8")), "hex",
    ))
    return sa.select(
        edge_id.label("id"), c.unit, sa.literal("about").label("type"),
        c.graph_id.label("src_id"), t.target.label("dst_id"),
        sa.literal("live").label("state"), sa.literal("internal").label("exposure"),
        c.room.label("origin_room"), c.asserted_at, c.occurred_at,
    ).select_from(candidates.join(target, sa.and_(
        c.unit == t.unit, c.pointer_kind == t.pointer_kind, c.ref == t.ref,
    ))).distinct().subquery()


class UnlinkedPersonError(RuntimeError):
    """A row that must be linked to its person names someone nobody holds: it is not written."""


class UnitsUnreadError(RuntimeError):
    """Nobody can say now which units a person is in."""


class RegistrationScope:
    """The current process's policy and identity snapshot at a source write."""

    def __init__(
        self, policy: RegistrationPolicy, persons: RegistrationPersons | None, *,
        access: IdentityAccess | None = None,
    ) -> None:
        self._policy = policy
        self._persons = persons
        self._managed = access if access is not None and not access.is_file_backend else None

    async def _canonical_person(self, person: str) -> str | None:
        if self._managed is not None:
            try:
                return await self._managed.canonical_person(person)
            except Exception as exc:  # noqa: BLE001 — identity unavailable leaves the pointer unresolved
                log.warning("graph registration identity unavailable (%s)", type(exc).__name__)
                return None
        if self._persons is None:
            return None
        canonical = self._persons.subject_id_for(person)
        return canonical if canonical in self._persons.by_person else None

    async def _canonical_in(self, conn: AsyncConnection, person: str) -> str | None:
        # A second connection taken while this one is held would leave the writers waiting for
        # each other once the pool is empty.
        if self._managed is not None:
            return await canonical_person_in(conn, person)
        return await self._canonical_person(person)

    async def register_pointers_in(self, conn: AsyncConnection) -> None:
        pointers: set[tuple[str, str, str]] = set()
        roster: dict[str, set[str]] = {}
        for room in self._policy.rooms():
            unit = room.unit
            if not unit:
                continue
            pointers.update({(unit, "unit", unit), (unit, "nora", "nora")})
            pointers.update((unit, "room", key) for key in room.ids)
            people = roster.setdefault(unit, set())
            if self._managed is None:
                people.update(room.persons or ())
            else:
                for key in room.ids:
                    members = await self._managed.room_refs(room.platform, key)
                    people.update(p.person_id for p in members)
        for unit, people in roster.items():
            if self._managed is not None:
                unit_members = await self._managed.members_of(Scope(ScopeKind.UNIT, unit))
                people.update(
                    m.person_id for m in unit_members if m.state is MembershipState.MEMBER
                )
            for person in people:
                if canonical := await self._canonical_in(conn, person):
                    pointers.add((unit, "identity", canonical))
        # The authored snapshot supplies the same anchors at every registered cut.
        await SqlCognitiveGraph.pointers_in(conn, pointers, historical_at=_EPOCH)

    async def write_about_in(
        self, conn: AsyncConnection, items: Sequence[ItemPointers], *, linked: bool = False,
    ) -> None:
        """Link each item to what it is about. With `linked`, raise when a person of theirs
        cannot be; otherwise that link is left out."""
        records = [{
            "graph_id": item.graph_id, "unit": item.unit, "people": item.people, "room": item.room,
            "occurred_at": item.occurred_at.isoformat() if item.occurred_at else None,
            "asserted_at": item.asserted_at.isoformat() if item.asserted_at else None,
            "own": item.own,
            "source_key": item.source_key,
        } for item in items]
        keys = {(item.unit, "identity", person) for item in items for person in item.people}
        keys.update((item.unit, "unit", item.unit) for item in items)  # Its row; it gets no link.
        keys.update((item.unit, "room", item.room) for item in items if item.room is not None)
        keys.update((item.unit, "nora", "nora") for item in items if item.own)
        keys.update((item.unit, "source", item.source_key)
                    for item in items if item.source_key is not None)
        await self._write_resolved_about(conn, _item_candidates(records), keys, historical=False,
                                         linked=linked)

    async def write_stored_about_in(
        self, conn: AsyncConnection, records: list[dict[str, Any]],
    ) -> None:
        candidates = _item_candidates(records)
        c = candidates.c
        keys = await conn.execute(sa.select(c.unit, c.pointer_kind, c.ref).distinct())
        await self._write_resolved_about(conn, candidates, set(keys.tuples()), historical=True)

    async def _write_resolved_about(
        self, conn: AsyncConnection, candidates: FromClause, keys: set[tuple[str, str, str]], *,
        historical: bool, linked: bool = False,
    ) -> None:
        if not keys:
            return
        # A full ref must name the listed room itself: an unlisted `discord:1` never joins the
        # hub of a listed `signal:1`. A bare ref comes only from a row recorded before that.
        rooms = {(c.unit, ref) for c in self._policy.rooms() for key in c.ids
                 for ref in (key, room_key(c.platform, key))}
        canonical: dict[str, str | None] = {}
        pointers: set[tuple[str, str, str]] = set()
        targets = []
        for unit, kind, ref in keys:
            if kind == "room" and (unit, ref) not in rooms:
                continue
            resolved = room_hub_ref(ref) if kind == "room" else ref
            if kind == "identity":
                if ref not in canonical:
                    canonical[ref] = await self._canonical_in(conn, ref)
                if (person := canonical[ref]) is None:
                    if linked:
                        raise UnlinkedPersonError
                    continue
                resolved = person
            pointers.add((unit, kind, resolved))
            target = pointer_id(unit, kind, resolved)
            targets.append({
                "unit": unit, "pointer_kind": kind, "ref": ref, "target": target,
                "quoted": json.dumps(target),
            })
        if not targets:
            return
        await SqlCognitiveGraph.pointers_in(
            conn, pointers, historical_at=_EPOCH if historical else None,
        )
        await SqlCognitiveGraph.item_about_in(
            conn, _item_edges(candidates, targets), historical=historical,
        )

    def units_on(self) -> frozenset[str]:
        """Every unit the policy names now. Any other is off, and what it holds stays as it is."""
        return self._policy.named_units()

    def room_unit(self, platform: str, room: str) -> str | None:
        conversation = self._policy.conversation(platform, room)
        return (conversation.unit or None) if conversation is not None else None

    def message_unit(self, message: NormalizedMessage) -> str | None:
        if message.admitted_unit is not None:
            return message.admitted_unit or None
        return self.room_unit(message.platform, message.conversation_id)

    def unqualified_room_unit(self, room: str) -> str | None:
        units = {c.unit for c in self._policy.rooms() if room in c.ids and c.unit}
        return units.pop() if len(units) == 1 else None

    async def person_id(self, platform: str, account: str | None) -> str | None:
        if not account:
            return None
        if platform == PORTAL:
            # On the portal the account is the person.
            return await self._canonical_person(account)
        if self._managed is not None:
            try:
                bound = await self._managed.resolve_account(platform, account)
                return await self._managed.canonical_person(bound.person_id) if bound else None
            except Exception as exc:  # noqa: BLE001 — retain the source with unresolved identity
                log.warning("graph registration identity unavailable (%s)", type(exc).__name__)
                return None
        person = self._persons.resolve(platform, account) if self._persons is not None else None
        return person.person_id if person else None

    async def person_units(self, person: str) -> tuple[str, ...]:
        """The person's units; none too when membership is unavailable, so a source is kept."""
        return await self.known_person_units(person) or ()

    async def units_now(self, person: str) -> tuple[str, ...]:
        """The person's units, for what is worked out once and never looked at again. Raises
        `UnitsUnreadError` while they cannot be read."""
        if (units := await self.known_person_units(person)) is None:
            raise UnitsUnreadError("who is in which unit cannot be read")
        return units

    async def known_person_units(self, person: str) -> tuple[str, ...] | None:
        """The person's units, or None when membership could not be read."""
        if self._managed is not None:
            try:
                return await self._managed.member_units(person)
            except Exception as exc:  # noqa: BLE001 — unavailable is not «in no unit»
                log.warning("graph registration membership unavailable (%s)", type(exc).__name__)
                return None
        return self._file_person_units(person)

    def _file_person_units(self, person: str) -> tuple[str, ...]:
        persons = self._persons
        if persons is None:
            return ()
        return listed_units(self._policy.conversations, person, persons.subject_id_for)

    async def circle_placements(
        self, circle: str, *, observed_persons: Iterable[str] | None = None,
    ) -> dict[str | None, tuple[str, ...]] | None:
        """Map units to the circle members they contain, or None if unavailable."""
        try:
            access = self._managed
            if observed_persons is None:
                memberships = await access.life360_memberships() if access else (
                    self._persons.life360 if self._persons is not None else ()
                )
                observed_persons = (
                    member.person_id for member in memberships if member.circle_id == circle
                )
            people = tuple(sorted(set(observed_persons)))
            placements: dict[str | None, list[str]] = {}
            for person in people:
                units = (
                    await access.member_units(person) if access else self._file_person_units(person)
                )
                for unit in units:
                    placements.setdefault(unit, []).append(person)
            return {unit: tuple(ids) for unit, ids in placements.items()} or {None: people}
        except Exception as exc:  # noqa: BLE001 — unknown membership must stay unscoped
            log.warning("graph registration circle membership unavailable (%s)", type(exc).__name__)
            return None

    async def health_units(self, source: str, scope: str) -> tuple[str, ...]:
        """The units admitted to a source now, or none when membership cannot say. A reading for
        the status read is no unit's evidence."""
        if scope == STATUS_SCOPE:
            return ()
        if source == "presence":
            placements = await self.circle_placements(scope)
            return tuple(unit for unit in placements or {} if unit is not None)
        if source.startswith("social."):
            access = self._managed
            if access is None:
                return tuple(sorted({
                    c.unit for c in self._policy.conversations if c.unit and c.persons
                }))
            try:
                units = set()
                for c in self._policy.conversations:
                    if not c.unit or c.unit in units:
                        continue
                    if await access.members_of(Scope(ScopeKind.UNIT, c.unit)) or any([
                        await access.members_of(
                            Scope(ScopeKind.ROOM, room_scope_id(c.platform, room))
                        )
                        for room in c.ids
                    ]):
                        units.add(c.unit)
                return tuple(sorted(units))
            except Exception as exc:  # noqa: BLE001 — keep the evidence without a guessed unit
                log.warning("graph registration health membership unavailable (%s)",
                            type(exc).__name__)
                return ()
        return tuple(sorted({
            c.unit for c in self._policy.conversations if c.platform == source and c.unit
        }))


class PolicyNotGivenError(LookupError):
    """Work asks which units are on of an engine that nobody gave a policy."""


def serve_every_unit(engine: AsyncEngine) -> AsyncEngine:
    """Say that this engine's process has no policy and works on every unit: a command somebody
    runs by hand, or a test of what has nothing to do with units."""
    engine.update_execution_options(item_registration=None)
    return engine


def units_on(engine: AsyncEngine) -> frozenset[str] | None:
    """The units that are on, for work that finds its units in stored rows. None after
    `serve_every_unit`. Raises where neither was said, or a unit that is off would count as on."""
    options = engine.get_execution_options()
    if "item_registration" not in options:
        raise PolicyNotGivenError("this engine was given no policy, nor told that it needs none")
    registration = options["item_registration"]
    return None if registration is None else registration.scope.units_on()


def of_units_on(engine: AsyncEngine, unit: sa.ColumnElement[Any]) -> sa.ColumnElement[bool]:
    """`units_on` as a condition on a row's unit."""
    on = units_on(engine)
    return sa.true() if on is None else unit.in_(on)


class Revisions(Protocol):
    def current(self) -> Mapping[str, str | None]: ...


def _canonical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return [[_canonical(k), _canonical(v)] for k, v in sorted(
            value.items(), key=lambda item: repr(item[0]),
        )]
    if isinstance(value, Set):
        return [_canonical(v) for v in sorted(value, key=repr)]
    if isinstance(value, (tuple, list)):
        return [_canonical(v) for v in value]
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _canonical(getattr(value, f.name)) for f in fields(value) if f.compare}
    return value


def _revision(value: Any) -> str:
    payload = json.dumps(_canonical(value), default=str, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _running_code() -> str | None:
    if sha := os.environ.get("NORA_GIT_SHA"):
        return sha
    try:
        value = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    commit = value.get("commit") if isinstance(value, dict) else None
    return commit if isinstance(commit, str) and commit else None


class RuntimeRevisions:
    """Content identifiers of the config and admitted policy/identity snapshots."""

    def __init__(
        self, config: Mapping[str, Any], policy: RegistrationPolicy,
        persons: RegistrationPersons | None,
    ) -> None:
        self._config = _revision(config)
        self._code = _running_code()
        self._policy = policy
        self._persons = persons
        self._cache: dict[str, tuple[Any, str]] = {}

    def _loaded(self, key: str, source: Any) -> str:
        snapshot = getattr(source, "current", source)
        previous = self._cache.get(key)
        if previous is None or previous[0] is not snapshot:
            previous = (snapshot, _revision(snapshot))
            self._cache[key] = previous
        return previous[1]

    def current(self) -> Mapping[str, str | None]:
        return {
            "rev_code": self._code,
            "rev_config": self._config,
            "rev_identity": self._loaded("identity", self._persons) if self._persons else None,
            "rev_policy": self._loaded("policy", self._policy),
        }


class SqlItemRegistration:
    """Prepares the registry reference and planes on the writer's connection."""

    def __init__(
        self, scope: RegistrationScope, revisions: Revisions,
        *, clock: Callable[[], datetime] | None = None,
        emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
    ) -> None:
        self.scope = scope
        self.emission = emission
        self._revisions = revisions
        self._clock = clock

    def semantic_now(self) -> datetime | None:
        return self._clock() if self._clock is not None else None

    def revisions(self) -> Mapping[str, str | None]:
        return self._revisions.current()

    async def insert_once(
        self, conn: AsyncConnection, table: sa.Table, stmt: Insert, *,
        unit: str | None, occurred_at: datetime | None,
        identities: Iterable[str | None] = (), room: str | None = None,
        cues: tuple[str, ...] = (), platform: str | None = None, event_kind: str | None = None,
        stimulate: bool = True,
    ) -> Any:
        async with conn.begin_nested() as attempt:
            planes = await self.planes(
                conn, table, unit=unit, occurred_at=occurred_at,
                identities=identities, room=room, cues=cues,
                platform=platform, event_kind=event_kind, stimulate=stimulate,
            )
            inserted = (await conn.execute(stmt.values(**planes).returning(table.c.id))).scalar()
            if inserted is None:
                await attempt.rollback()
            return inserted

    async def planes(
        self, conn: AsyncConnection, table: sa.Table, *,
        unit: str | None, occurred_at: datetime | None,
        identities: Iterable[str | None] = (), room: str | None = None,
        key: tuple[Any, ...] | None = None, asserted_at: datetime | None = None,
        cues: tuple[str, ...] = (), own: bool = False, failed: bool = False,
        mentioned_people: tuple[str, ...] = (),
        source_key: tuple[str, str] | None = None, stimulate: bool = True,
        platform: str | None = None, event_kind: str | None = None, linked: bool = False,
    ) -> dict[str, Any]:
        """Register one row and answer its plane columns. With `linked`, raise unless the row is
        in a unit and every person of it is linked."""
        if asserted_at is None:
            asserted_at = self.semantic_now()
        room = room_ref(platform, room)
        people = tuple(person for person in identities if person)
        values: dict[str, Any] = {
            "unit": unit, "identities": sorted(set(people)),
            "origin_room": room, "occurred_at": occurred_at, "valid_from": occurred_at,
            "asserted_at": asserted_at if asserted_at is not None else sa.func.clock_timestamp(),
            **self._revisions.current(),
        }
        if linked and not (unit and people):
            raise UnlinkedPersonError
        if unit is None:
            return values
        if key is None:
            if table.autoincrement_column is not None:
                row_id = (await conn.execute(sa.select(sa.func.nextval(
                    sa.func.pg_get_serial_sequence(table.name, "id"),
                )))).scalar_one()
            else:
                row_id = str(uuid4())
            values["id"] = row_id
            key = (row_id,)
        graph_id = item_graph_id(table.name, key, unit)
        await _register_item(conn, table, graph_id, unit)
        values["graph_id"] = graph_id
        await self.scope.write_about_in(conn, (ItemPointers(
            graph_id, unit, (*people, *mentioned_people), room, occurred_at, asserted_at,
            own and table is MESSAGES,
            json.dumps(source_key, ensure_ascii=False) if source_key else None,
        ),), linked=linked)
        if stimulate and stimulates_graph_item(
            table.name, own=own, failed=failed, platform=platform, event_kind=event_kind,
            emission=self.emission,
        ):
            at = occurred_at or asserted_at
            if at is None:
                at = (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
                values["asserted_at"] = at
            await raise_item_stimulus(
                conn, table.name, unit=unit, graph_id=graph_id, at=at,
                room=room, identity=next(iter(people), None), cues=cues,
                own=own, failed=failed, platform=platform, event_kind=event_kind,
                emission=self.emission,
            )
        return values


async def _register_item(
    conn: AsyncConnection, table: sa.Table, graph_id: str, unit: str,
) -> None:
    c = REGISTRY.c
    stmt = pg_insert(REGISTRY).values(
        id=graph_id, unit=unit, kind="item", table_name=table.name,
    )
    # Both unique constraints can arbitrate concurrent first observations.
    if await conn.scalar(stmt.on_conflict_do_nothing().returning(c.id)) is not None:
        return
    target = c.id == graph_id, c.unit == unit, c.kind == "item"
    state = await conn.scalar(sa.select(c.state).where(*target).with_for_update(key_share=True))
    if state == "tombstoned":
        await conn.execute(sa.update(REGISTRY).where(*target).values(
            state="live", content_hash=None, tombstoned_at=None, occurred_at=None,
        ))


async def touch_planes(
    registration: SqlItemRegistration | None, conn: AsyncConnection,
    table: sa.Table, message_id: int, message: NormalizedMessage, person_id: str | None,
    *, own: bool = False,
) -> dict[str, Any]:
    if registration is None:
        return {}
    origin_room = (await conn.execute(sa.select(
        MESSAGES.c.conversation_id,
    ).where(MESSAGES.c.id == message_id))).scalar_one()
    # A touch arrives on its message's platform, so the write seam names the full room.
    return await registration.planes(
        conn, table, unit=registration.scope.message_unit(message), platform=message.platform,
        room=origin_room, occurred_at=epoch_ms(message.timestamp), identities=(person_id,),
        cues=graph_item_cues(None, addressed=message.conversation_type == "dm"),
        own=own or message.by_bot,
    )


async def message_graph_cues(
    conn: AsyncConnection, message: NormalizedMessage, self_ids: frozenset[str],
) -> tuple[str, ...]:
    addressed = (
        message.conversation_type == "dm" or message.addressed_by_tag(self_ids) is not None
    )
    if not addressed and message.quote is not None:
        addressed = bool(await conn.scalar(sa.select(sa.exists().where(
            MESSAGES.c.platform == message.platform,
            MESSAGES.c.conversation_id == message.conversation_id,
            MESSAGES.c.ts == message.quote.quoted_ts,
            MESSAGES.c.is_nora == 1,
            visible_message_parent(),
        ))))
    return graph_item_cues(message.body, addressed=addressed)
