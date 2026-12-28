"""Compile each pass's prefetch seeds with scoped, lookup-only graph reads."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import TypeVar

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.graph_registration import DEPLOYED_ROLLUP_PERSONS
from nora.domain.lineage import RoomFacts, room_key, split_room
from nora.memory.adapters.matters import MATTERS_SHOWN, OpenMatter, open_matters
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_places import home_work_place_ids
from nora.memory.adapters.query_engine_ranges import preceding_gathering_ids, preceding_verdict_ids
from nora.memory.adapters.query_engine_refusals import latest_revisions, refused_for_good
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_scope import RetrievalAccess, scoped_names
from nora.memory.adapters.review_anchors import review_anchors
from nora.memory.adapters.wake_questions import asked_by, wake_questions
from nora.memory.domain.graph import PointerKind
from nora.memory.domain.pass_declarations import PassDeclaration
from nora.memory.domain.pass_inputs import (
    CalledInput,
    PassInput,
    PassScope,
    ProactiveInput,
    ReviewCursor,
    ReviewInput,
    WakeInput,
    pass_query,
)
from nora.memory.domain.presentations import EntityAnchor
from nora.memory.domain.query_engine import (
    ROW_UNAVAILABLE,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    SeedWindow,
)
from nora.memory.domain.retrieval import (
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalScope,
    RetrievalUnavailableError,
)

# 256 revisions: a standing intention is revised for months (47 in one replayed unit), and a
# stimulus may name its first row.
_ANCHOR_BUDGET = GraphReadBudget(256, 256, 256, 512, 256, 12)


@dataclass(frozen=True, slots=True)
class AnchorRead:
    anchors: RetrievalAnchors
    room: RoomFacts
    room_ref: str
    room_entities: Mapping[str, str]  # Each conversation the pass may read, by its graph ID.
    dm_rooms: frozenset[str]
    concerns: frozenset[str]
    collective: tuple[EntityAnchor, ...]
    people: tuple[EntityAnchor, ...]
    names: Mapping[str, str]
    cause: str | None = None
    review_due: tuple[str, ...] = ()
    review_evidence: tuple[tuple[str, str], ...] = ()
    review_next: ReviewCursor | None = None
    required_since: datetime | None = None
    partial: str | None = None
    wake_anchors: tuple[str, ...] = ()
    whole_unit: bool = False
    standing: tuple[str, ...] = ()  # a wake's own commitment rows, read apart from the walk
    standing_cut: bool = False  # that read had more rows than it kept
    witness_gone: bool = False  # the row that made it due is gone, not only hidden here
    stimulus_heads: Mapping[str, str] = MappingProxyType({})
    unreadable: frozenset[str] = frozenset()  # claimed rows this scope may not read
    unknown_members: bool = False
    matters: tuple[OpenMatter, ...] = ()  # the open matters a wake may tell of, one over the cap


@dataclass(frozen=True, slots=True)
class _Seeds:
    ids: tuple[str, ...] = ()
    rooms: tuple[str, ...] = ()
    people: tuple[str, ...] = ()
    review_due: tuple[str, ...] = ()
    review_evidence: tuple[tuple[str, str], ...] = ()
    review_next: ReviewCursor | None = None
    required_since: datetime | None = None
    partial: str | None = None
    gathering_triggers: tuple[tuple[str, int], ...] = ()
    unshown_witness: str | None = None
    stimulus_heads: Mapping[str, str] = MappingProxyType({})
    unreadable: frozenset[str] = frozenset()
    matters: tuple[OpenMatter, ...] = ()
    came_in: tuple[GraphRow, ...] = ()  # what a wake claimed and may read, in its own words
    asked_by: frozenset[str] = frozenset()


class SqlPassAnchors:
    def __init__(self, engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self._engine = SqlGraphQueryEngine(engine, access, lineage)
        self._authority = RetrievalAccess(access, lineage)

    def request_snapshot(self):
        return self._engine.request_snapshot()

    async def profile_subjects(
        self,
        reading: ReadingRoom,
        subjects: tuple[tuple[PointerKind, str], ...],
        *,
        concerns: frozenset[str],
        as_of: datetime | None,
        ceiling: datetime | None,
    ) -> tuple[RoomFacts, frozenset[str], dict[tuple[PointerKind, str], EntityAnchor]]:
        time = GraphReadTime(
            ceiling or as_of or datetime.now(UTC), ceiling, as_of if ceiling is None else None
        )
        async with self._engine.open_audience(reading, concerns, time, _ANCHOR_BUDGET) as read:
            audience = read._audience
            if audience is None or (room := audience.target.room) is None:
                raise RetrievalUnavailableError("reading_room_unavailable")
            authority, dm_rooms = audience.scope, audience.dm_rooms
            rooms = tuple(
                authority.room_keys[ref]
                for kind, ref in subjects
                if kind == "room" and ref in authority.room_keys
            )
            people = tuple(ref for kind, ref in subjects if kind == "identity")
            pointers = await _AnchorQueries(read, authority).pointers(rooms, people)
        anchors = {}
        for kind, ref in subjects:
            canonical = authority.room_keys.get(ref, "") if kind == "room" else ref
            anchors[kind, ref] = EntityAnchor(pointers.get((kind, canonical), ""), canonical, kind)
        return room, dm_rooms, anchors

    async def still_visible(
        self, ids: tuple[str, ...], unit: str, room: ReadingRoom, now: datetime,
    ) -> bool:
        """Whether `room` may be shown each of these rows, or nobody may any more."""
        time, reading = GraphReadTime(now), replace(room, expected_unit=unit)
        async with self._engine.request_snapshot():
            async with self._engine.open_audience(
                reading, frozenset(), time, _ANCHOR_BUDGET,
            ) as read:
                shown = {row.graph_id for row in await _structure(read, ids)}
            if not (hidden := tuple(key for key in ids if key not in shown)):
                return True
            async with self._engine.open_mechanical(unit, time, _ANCHOR_BUDGET) as read:
                rows = await _structure(read, hidden)
        # A row that is not found is not known to be gone.
        return len(rows) == len(hidden) and all(_gone(row) for row in rows)

    async def build(
        self,
        declaration: PassDeclaration,
        data: PassInput,
        scope: PassScope,
        now: datetime,
        *,
        ceiling: datetime | None = None,
    ) -> AnchorRead:
        if not isinstance(data, declaration.input_type):
            raise TypeError(f"expected {declaration.input_type.__name__}")
        reading = replace(scope.room, expected_unit=scope.unit)
        room = RoomFacts(reading.platform, frozenset(), scope.unit, None)
        room_ref = "room"
        names = {"nora": scope.nora_name}
        dm_rooms: frozenset[str] = frozenset()
        wake_standing: tuple[str, ...] = ()
        standing_cut = witness_gone = False
        try:
            if scope.anchor_failure is not None:
                raise RetrievalUnavailableError(scope.anchor_failure)
            time = GraphReadTime(
                ceiling or scope.as_of or now, ceiling, scope.as_of if ceiling is None else None
            )
            async with self._engine.open_audience(
                reading, scope.concerns, time, _ANCHOR_BUDGET,
            ) as read:
                audience = read._audience
                if audience is None or (target_room := audience.target.room) is None:
                    raise RetrievalUnavailableError("reading_room_unavailable")
                authority, dm_rooms = audience.scope, audience.dm_rooms
                room, room_ref = target_room, authority.room
                names = {
                    "nora": scope.nora_name,
                    room_ref: room.label or (room.primary_id or reading.conversation_id),
                    room.unit: scope.unit_name or room.unit,
                }
                readable = (authority.room,)
                if authority.whole_unit:
                    readable, labels = _unit_rooms(audience.target.rooms, authority)
                    names.update(labels)
                queries = _AnchorQueries(read, authority)
                seeds = await queries.build(data, now)
                people = await self._identity_people(seeds.people, authority)
                concerns = scope.concerns | frozenset(people)
                gathering, companions = await self._gathering_seeds(
                    queries, seeds.gathering_triggers,
                    declaration.bounds(scope.as_of or now, clock=ceiling, data=data),
                    people, wake=isinstance(data, WakeInput),
                )
                rooms = tuple(dict.fromkeys(
                    authority.room_keys[ref] for ref in seeds.rooms if ref in authority.room_keys))
                standing_limit = 0
                if isinstance(data, (CalledInput, ProactiveInput, WakeInput)):
                    standing_limit = declaration.window[2] + 1
                pointers, room_ids, standing = await queries.pass_keys(
                    (*rooms, *readable), (*people, *companions), standing_limit,
                )
                wake_anchors = seeds.ids
                if isinstance(data, WakeInput):
                    standing_cut = len(standing) > declaration.window[2]
                    standing = standing[:declaration.window[2]]
                    wake_standing = tuple(standing)
                seeds = replace(seeds, ids=tuple(dict.fromkeys((*seeds.ids, *standing))))
            names.update(people)
            names.update(companions)
            if seeds.unshown_witness is not None:
                witness_gone = await self._removed(scope.unit, seeds.unshown_witness, time)
        except (RetrievalUnavailableError, sa.exc.SQLAlchemyError) as exc:
            return AnchorRead(
                RetrievalAnchors(),
                room,
                room_ref,
                {},
                dm_rooms,
                scope.concerns,
                _collective((room_ref,), room.unit, {}),
                (),
                names,
                str(exc) if isinstance(exc, RetrievalUnavailableError) else "anchor_read_failed",
            )

        id_for = pointers.get
        people_subjects = tuple(
            EntityAnchor(pointers["identity", identity], identity, "identity")
            for identity in sorted(people)
            if ("identity", identity) in pointers
        )
        pointer_seeds = (
            *(id_ for id_, ref in room_ids.items() if ref in rooms),
            *(subject.graph_id for subject in people_subjects),
        )
        companion_seeds = (id_for(("identity", ref)) for ref in companions)
        ids = tuple(dict.fromkeys((
            *seeds.ids, *(key for key in pointer_seeds if key), *gathering,
            *(key for key in companion_seeds if key),
        )))
        anchors, cut = _asking(ids, data, seeds, people)
        return AnchorRead(
            anchors, room, room_ref,
            {id_: ref for id_, ref in room_ids.items() if ref in readable},
            dm_rooms,
            concerns,
            _collective(
                tuple(ref for ref in rooms if ref in readable)
                if authority.whole_unit else (room_ref,),
                room.unit, pointers,
            ),
            people_subjects,
            names,
            review_due=seeds.review_due,
            review_evidence=seeds.review_evidence,
            review_next=seeds.review_next,
            required_since=seeds.required_since,
            partial=seeds.partial or cut, wake_anchors=wake_anchors,
            whole_unit=authority.whole_unit, standing=wake_standing, standing_cut=standing_cut,
            witness_gone=witness_gone, stimulus_heads=seeds.stimulus_heads, matters=seeds.matters,
            unreadable=seeds.unreadable, unknown_members=audience.target.unknown_members,
        )

    async def _removed(self, unit: str, graph_id: str, time: GraphReadTime) -> bool:
        """Whether nobody may read the row any more, whoever is in the room."""
        async with self._engine.open_mechanical(unit, time, _ANCHOR_BUDGET) as read:
            rows = _records(await read.open_rows((graph_id,), projection="structure"))
        return all(_gone(row) for row in rows)

    async def _gathering_seeds(
        self, queries: _AnchorQueries, triggers: tuple[tuple[str, int], ...],
        bounds: RetrievalBounds, people: Mapping[str, str], *, wake: bool,
    ) -> tuple[tuple[str, ...], dict[str, str]]:
        """A wake's people's home and workplaces, then a trigger's gathering, as seeds."""
        read, scope = queries._read, queries._scope
        time = replace(read._time, seed_window=SeedWindow(bounds.since, bounds.until))
        rows = await queries.gathering(triggers, time) if triggers else ()
        places = await queries.places(tuple(people), bounds) if wake and people else ()
        companions = await self._identity_people(tuple(dict.fromkeys(
            person for row in rows if row.source == "rollup_colocation"
            for person in _identities(row.image or {}, row.source) if person not in people
        )), scope) if rows else {}
        return tuple(row.graph_id for row in (*places, *rows)), companions

    async def _identity_people(
        self,
        people: tuple[str, ...],
        authority: RetrievalScope,
    ) -> dict[str, str]:
        return await scoped_names(self._authority.access, authority, people)


def _unit_rooms(
    rooms: Iterable[RoomFacts], scope: RetrievalScope,
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Read the rooms in the unit's reading scope, and the name each reference shows."""
    labels = {room_key(fact.platform, fact.primary_id): fact.label for fact in rooms}
    shared = {ref: key for ref, key in scope.room_keys.items()
              if ref in (scope.search_rooms or ())}
    names = {ref: labels.get(key) or key for ref, key in shared.items()}
    return tuple(sorted(set(shared.values()))), names


def _collective(
    rooms: tuple[str, ...],
    unit: str,
    pointers: Mapping[tuple[str, str], str],
) -> tuple[EntityAnchor, ...]:
    return tuple(
        EntityAnchor(pointers.get((kind, ref), ""), ref, kind)
        for kind, ref in (("nora", "nora"), *(("room", room) for room in rooms), ("unit", unit))
        if ref
    )


def _asking(
    ids: tuple[str, ...], data: PassInput, seeds: _Seeds, people: Mapping[str, str],
) -> tuple[RetrievalAnchors, str | None]:
    """What the pass starts from and asks, and why some of its questions are left out."""
    questions, cut = wake_questions(seeds.came_in, people.values())
    return RetrievalAnchors(
        graph_ids=ids, query=pass_query(data), questions=questions,
        asked_by=seeds.asked_by if questions else frozenset(),
    ), "questions_bound" if cut else None


class _AnchorQueries:
    def __init__(self, read: SqlGraphRead, scope: RetrievalScope) -> None:
        self._read = read
        self._scope = scope

    async def build(self, data: PassInput, now: datetime) -> _Seeds:
        match data:
            case CalledInput():
                return self.called(data)
            case ProactiveInput():
                return await self.proactive(data)
            case WakeInput():
                return await self.wake(data)
            case ReviewInput():
                return await self.review(data, now)

    def called(self, data: CalledInput) -> _Seeds:
        ids = tuple(ref for ref in (data.item.id, data.quotes, data.about)
                    if ref is not None)
        return _Seeds(ids, (self._scope.room,), data.item.people)

    async def proactive(self, data: ProactiveInput) -> _Seeds:
        if data.event is not None:
            return self.called(CalledInput(data.event))
        if data.intention is None:
            raise ValueError("A proactive pass needs an intention or an event")
        selected = _records(await self._read.open_rows((data.intention,)))
        row = selected[0] if selected else None
        if row is None:
            return _Seeds((data.intention,), (self._scope.room,))
        links = _records(await self._read.edges((data.intention,), ("rests_on", "serves")))
        edges = sorted(
            (
                entry.edge
                for entry in links
                if entry.edge is not None and entry.edge.source == data.intention
            ),
            key=lambda e: (e.type, e.target),
        )
        witness = (data.witness.graph_id,) if data.witness is not None else ()
        ids = (data.intention, *witness, *(edge.target for edge in edges))
        related = _records(await self._read.open_rows(ids, projection="structure"))
        since = min(
            (entry.event_time for entry in related if entry.event_time is not None), default=None
        )
        image = row.image or {}
        return _Seeds(
            ids,
            (str(image.get("origin_room") or self._scope.room),),
            _identities(image),
            required_since=since,
            unshown_witness=next(iter({*witness} - {
                entry.graph_id for entry in related if not entry.deleted_source}), None),
        )

    async def wake(self, data: WakeInput) -> _Seeds:
        stimuli = tuple(row for row in data.stimuli if row.unit == self._scope.unit)
        claimed_order = tuple(dict.fromkeys(
            key for row in stimuli for key in (row.graph_id, *row.item_refs)
        ))
        claimed = frozenset(claimed_order)
        secondary = tuple(dict.fromkeys(
            ref
            for row in stimuli
            for ref in (row.revision_id, *row.dependents)
            if ref is not None and ref not in claimed
        ))
        visible, partial = await self._open_wake_refs(claimed_order, secondary)
        stimulus_heads = await self._resolve_heads(claimed_order, visible)
        current, unreadable = await self._judge_unopened(tuple(
            key for key in claimed_order if key not in visible
            or (key not in stimulus_heads and visible[key].state == "superseded")
        ), visible)
        stimulus_heads.update(current)
        claimed_heads = tuple(dict.fromkeys(
            head
            for key in claimed_order
            if (head := stimulus_heads.get(key, key)) in visible
            and visible[head].state != "superseded"  # its head may not be shown here
        ))
        claimed_head_set = frozenset(claimed_heads)
        secondary_heads = await self._resolve_heads(secondary, visible)
        secondary_ids = tuple(dict.fromkeys(
            head
            for key in secondary
            if (head := secondary_heads.get(key, key)) in visible and head not in claimed_head_set
            and visible[head].kind in ("item", "intention")
            and visible[head].state != "superseded"
        ))
        ids = (*claimed_heads, *secondary_ids)
        touched, cut = await self._touched_intentions(tuple(visible))
        partial = partial or ("anchor_links_bound" if cut else None)
        earlier = await self._earlier_verdicts(
            tuple(stimulus.graph_id for stimulus in stimuli if stimulus.kind == "verdict")
        )
        images = tuple(visible[key].image or {} for key in ids)
        came_in = tuple(visible[key] for key in claimed_heads)
        triggers = tuple(dict.fromkeys(
            (person, int(row.event_time.timestamp() * 1000))
            for key, row in visible.items()
            if key in claimed_head_set and row.event_time is not None
            and row.source in ("social_item", "presence_event", "activity_event", "media_item")
            for person in _identities(row.image or {}, row.source)
        ))
        return _Seeds(
            tuple(dict.fromkeys((*ids, *earlier, *sorted(touched)))),
            (
                *tuple(row.room for row in stimuli if row.room is not None),
                *tuple(str(image["origin_room"]) for image in images if image.get("origin_room")),
            ),
            (
                *tuple(row.identity for row in stimuli if row.identity is not None),
                *tuple(
                    identity
                    for key, image in zip(ids, images, strict=True)
                    for identity in _identities(image, visible[key].source)
                ),
            ),
            partial=partial,
            required_since=min(
                (visible[key].event_time for key in ids if visible[key].event_time is not None),
                default=None,
            ),
            gathering_triggers=triggers,
            stimulus_heads=stimulus_heads,
            unreadable=unreadable,
            matters=await self._matters(),
            came_in=came_in,
            asked_by=await asked_by(self._read, came_in),
        )

    async def _judge_unopened(
        self, keys: tuple[str, ...], visible: dict[str, GraphRow],
    ) -> tuple[dict[str, str], frozenset[str]]:
        """The current revision of each unopened row that opens, and the rows refused for good."""
        if not keys:
            return {}, frozenset()
        try:
            async with asyncio.timeout_at(self._read._deadline):
                heads = await latest_revisions(self._read, keys)
                current = tuple(dict.fromkeys(heads.values()))
                refused = await refused_for_good(self._read, current)
        except GraphReadError as exc:
            raise RetrievalUnavailableError(str(exc)) from exc
        except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
            raise RetrievalUnavailableError("anchor_read_failed") from exc
        unopened = tuple(key for key in current if key not in visible and key not in refused)
        size = _ANCHOR_BUDGET.anchors
        for start in range(0, len(unopened), size):
            opened = _opened(await self._read.open_rows(unopened[start:start + size]))
            visible.update((row.graph_id, row) for row in opened)
        return (
            {key: head for key, head in heads.items() if head != key and head in visible},
            frozenset(key for key, head in heads.items() if head in refused),
        )

    async def _open_wake_refs(
        self, claimed: tuple[str, ...], secondary: tuple[str, ...],
    ) -> tuple[dict[str, GraphRow], str | None]:
        cap = _ANCHOR_BUDGET.anchors
        if len(claimed) + len(secondary) <= cap:
            rows = _opened(await self._read.open_rows((*claimed, *secondary)))
            return {row.graph_id: row for row in rows}, None
        visible = {
            row.graph_id: row for start in range(0, len(claimed), cap)
            for row in _opened(await self._read.open_rows(claimed[start:start + cap]))
        }
        remaining = max(0, cap - len(claimed))
        extra = await self._read.open_rows(secondary[:remaining]) if remaining else None
        if extra is not None:
            rows = extra.values if extra.status == "partial" else _opened(extra)
            visible.update((row.graph_id, row) for row in rows)
        truncated = len(secondary) > remaining or (extra is not None and extra.status == "partial")
        return visible, ("anchor_secondary_bound" if truncated else None)

    async def _resolve_heads(
        self, keys: tuple[str, ...], visible: dict[str, GraphRow],
    ) -> dict[str, str]:
        superseded = {
            key: visible[key]
            for key in keys
            if key in visible and (
                visible[key].state == "superseded"
                or (visible[key].kind == "entity" and visible[key].possible_successor is not False)
            )
        }
        if not superseded:
            return {}
        try:
            async with asyncio.timeout_at(self._read._deadline):
                current, incomplete = await advance_revisions(self._read, superseded)
        except GraphReadError as exc:
            raise RetrievalUnavailableError(str(exc)) from exc
        except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
            raise RetrievalUnavailableError("anchor_read_failed") from exc
        if incomplete:
            raise RetrievalUnavailableError("revision_hops")
        heads = {
            root: row
            for root, row in current.items()
            if row.graph_id != root and row.state not in ("superseded", "merged", "tombstoned")
        }
        missing = tuple(dict.fromkeys(
            row.graph_id for row in heads.values() if row.graph_id not in visible
        ))
        if missing:
            visible.update(
                (row.graph_id, row) for row in _records(await self._read.open_rows(missing))
            )
        return {
            root: row.graph_id for root, row in heads.items() if row.graph_id in visible
        }

    async def places(
        self, people: tuple[str, ...], bounds: RetrievalBounds,
    ) -> tuple[GraphRow, ...]:
        async with asyncio.timeout_at(self._read._deadline):
            keys = await home_work_place_ids(
                self._read._conn, self._scope.unit, people, bounds.since, bounds.until,
                self._read._time.event_ceiling,
            )
        return _live(await self._read.open_rows(keys))

    async def gathering(
        self, triggers: tuple[tuple[str, int], ...], time: GraphReadTime,
    ) -> tuple[GraphRow, ...]:
        async with asyncio.timeout_at(self._read._deadline):
            keys = await preceding_gathering_ids(
                self._read._conn, self._scope.unit, triggers, _ANCHOR_BUDGET.candidates,
            )
        rows = _live(await self._read.open_rows(keys))
        return tuple(row for row in rows if time.admits_seed(row.event_time))

    async def _earlier_verdicts(self, claimed: tuple[str, ...]) -> tuple[str, ...]:
        admitted = _records(await self._read.open_rows(claimed, projection="structure"))
        keys = await preceding_verdict_ids(
            self._read._conn,
            self._scope.unit,
            tuple(row.graph_id for row in admitted if row.source == "intention_verdict"),
            _ANCHOR_BUDGET.candidates,
        )
        earlier = _records(await self._read.open_rows(keys, projection="structure"))
        return tuple(row.graph_id for row in earlier)

    async def _touched_intentions(self, refs: tuple[str, ...]) -> tuple[frozenset[str], bool]:
        # A full batch can have more links than one read holds: it is read in halves, never
        # refused. The second answer is whether one row alone had more.
        if not refs:
            return frozenset(), False
        links, ends = await self._read.edge_batch(refs)
        if links.status == "partial" and len(refs) > 1:
            half = len(refs) // 2
            first, first_cut = await self._touched_intentions(refs[:half])
            second, second_cut = await self._touched_intentions(refs[half:])
            return first | second, first_cut or second_cut
        if links.status == "unavailable":
            _records(links)
        return frozenset(
            key for key, row in ends.items() if row.kind == "intention" and row.state == "open"
        ), links.status == "partial"

    async def review(self, data: ReviewInput, now: datetime) -> _Seeds:
        selected = await review_anchors(self._read, data, now, self._scope)
        return _Seeds(
            (*selected.due, *(ref for ref, _ in selected.evidence)),
            review_due=selected.due,
            review_evidence=selected.evidence,
            review_next=selected.cursor,
            required_since=selected.since,
            partial=selected.partial,
        )

    async def pointers(
        self,
        rooms: tuple[str, ...],
        people: tuple[str, ...],
    ) -> dict[tuple[str, str], str]:
        pointers, _, _ = await self.pass_keys(rooms, people, 0)
        return pointers

    async def _matters(self) -> tuple[OpenMatter, ...]:
        held = await open_matters(
            self._read._conn, self._scope.unit, self._read._time.clock, _ANCHOR_BUDGET.candidates)
        shown = await self._read._read_structure(tuple(matter.id for matter in held))
        return tuple(matter for matter in held if matter.id in shown)[:MATTERS_SHOWN + 1]

    async def pass_keys(
        self,
        rooms: tuple[str, ...],
        people: tuple[str, ...],
        standing_limit: int,
    ) -> tuple[dict[tuple[str, str], str], dict[str, str], tuple[str, ...]]:
        """Resolve pointers by reference, each room entity to its room, and Standing's rows.

        Registration keys a room by each conversation ID it answers to; a pass
        names it once, by its room key. The primary ID's entity is the room's own.
        """
        room_refs = {
            ref: key for ref, key in sorted(
                self._scope.room_keys.items(), key=lambda item: split_room(item[1])[1] != item[0],
            ) if key in rooms and split_room(ref)[0] is None
        }
        aliases = tuple(
            ref for ref, key in self._scope.room_keys.items() if key == self._scope.room
        )
        if self._scope.whole_unit:
            aliases = tuple(sorted(self._scope.search_rooms or ()))
        result, standing = await self._read.anchor_keys(
            tuple(
                dict.fromkeys(
                    (
                        ("unit", self._scope.unit),
                        ("nora", "nora"),
                        *(("identity", ref) for ref in people),
                        *(("room", ref) for ref in room_refs),
                    )
                )
            ),
            standing_rooms=aliases if standing_limit else None,
        )
        by_pointer: dict[tuple[str, str], str] = {
            (row.kind, row.ref): row.graph_id for row in _records(result)
        }
        room_ids: dict[str, str] = {}
        for ref, key in room_refs.items():
            if (id_ := by_pointer.pop(("room", ref), None)) is not None:
                by_pointer.setdefault(("room", key), id_)
                room_ids[id_] = key
        return by_pointer, room_ids, standing[:standing_limit]


_Row = TypeVar("_Row")


def _gone(row: GraphRow) -> bool:
    return row.revoked or row.deleted_source


async def _structure(read: SqlGraphRead, ids: tuple[str, ...]) -> tuple[GraphRow, ...]:
    size = _ANCHOR_BUDGET.anchors
    pages = (ids[at:at + size] for at in range(0, len(ids), size))
    opened = [await read.open_rows(page, projection="structure") for page in pages]
    return tuple([row for page in opened
                  for row in (page.values if page.rows_withheld else _records(page))])


def _opened(result: GraphReadResult[GraphRow]) -> tuple[GraphRow, ...]:
    # These per-row outcomes omit the payload, and cost their own row. Other failures stop the pass.
    if result.cause in ROW_UNAVAILABLE:
        return tuple(row for row in result.values if row.image is not None)
    return _records(result)


def _live(result: GraphReadResult[GraphRow]) -> tuple[GraphRow, ...]:
    return tuple(row for row in _opened(result) if row.state == "live" and row.image is not None)


def _records(result: GraphReadResult[_Row]) -> tuple[_Row, ...]:
    if result.status != "ok":
        cause = "anchor_read_failed" if result.cause == "statement_failed" else result.cause
        raise RetrievalUnavailableError(cause or "anchor_read_bound")
    return result.values


def _identities(image: Mapping[str, object], source: str = "") -> tuple[str, ...]:
    keys = image.get("persons" if source in DEPLOYED_ROLLUP_PERSONS else "identities")
    return (
        tuple(person for person in keys if isinstance(person, str) and person)
        if (isinstance(keys, (list, tuple)))
        else ()
    )
