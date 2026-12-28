"""The member authority's session: what one signed-in person may be shown of one unit.

Authority comes from managed access answered once per read (`viewer_scopes`), never from
the caller, and never from `lineage_snapshot` or `read_room`, which hold the managed
mutation lock while they ask: a read waits for no writer. Rows come back as the engine
returns them; masking coordinates and screening text is the consumer's job.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from types import MappingProxyType
from typing import Any, Literal, Protocol, TypeVar

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import links_in
from nora.domain.acquaintances import closed_to
from nora.domain.lineage import RoomFacts, room_key
from nora.domain.managed import CheckResult
from nora.domain.whatsapp_jid import direct_identifier
from nora.memory.adapters.lesson_tally import skill_tally_within
from nora.memory.adapters.query_engine_classes import read_classed_rows
from nora.memory.adapters.query_engine_clock import withheld_content
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_holdings import (
    holding_lines,
    message_facts,
    message_media,
    newest_media,
    note_ids,
    open_rows_range,
    window_rows,
)
from nora.memory.adapters.query_engine_ranges import (
    change_askers,
    deed_ids_serving,
    newest_room_items,
    open_anchor_ids,
    recorded_room_kinds,
    stop_ids,
    unsent_rows,
)
from nora.memory.adapters.query_engine_refusals import hides_somebody
from nora.memory.adapters.query_engine_rows import KIND_TABLES, GraphReadError, RowRoute
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.query_engine_sightings import sighted_people
from nora.memory.adapters.query_engine_skills import any_live_skill, grounded_skills, live_skills
from nora.memory.adapters.query_engine_told import told_rows
from nora.memory.adapters.retrieval_scope import opted_out_rows
from nora.memory.adapters.room_sightings import RoomSightings
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.holdings import Window, is_open_holding, sent_as
from nora.memory.domain.member_scope import (
    MemberScope,
    Place,
    decide_rooms,
    deed_account_permits,
    evidence_rooms,
    full_room_refs,
    member_permits,
    place_room,
    room_refs,
    sighting_permits,
    skill_account_permits,
    stored_room_refs,
)
from nora.memory.domain.query_engine import (
    DeedAccount,
    GraphEdge,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    GraphStop,
    MessageMedia,
    ReadProjection,
    SkillAccount,
)
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.skill_admission import SKILL_PART, stored_skill


class MemberScopeSnapshot(Protocol):
    """One viewer's managed access, as `viewer_scopes` answers it."""

    @property
    def units(self) -> frozenset[str]: ...

    @property
    def rooms(self) -> frozenset[tuple[str, str]]: ...

    @property
    def direct_units(self) -> frozenset[str]: ...

    @property
    def room_units(self) -> Mapping[tuple[str, str], str]: ...


_T = TypeVar("_T")

MemberAccess = Callable[[str], Awaitable[MemberScopeSnapshot | CheckResult]]


class UnitRoomIndex(Protocol):
    """Every room known in a unit, read without waiting on a writer."""

    access: IdentityAccess

    async def unit_room_index(
        self, unit: str,
    ) -> tuple[tuple[RoomFacts, ...], dict[str, str], frozenset[str]]: ...


async def member_scope(
    viewer_access: MemberAccess, index: UnitRoomIndex, unit: str, viewer: str,
) -> tuple[MemberScope, MemberScopeSnapshot]:
    """Mint the member's scope in `unit` from one answer of managed access and every room
    known in the unit, before any snapshot opens; either unread makes it unavailable."""
    access = index.access
    if access.is_file_backend:
        # A direct room records no owner: only managed identity keeps its address with one person.
        raise RetrievalUnavailableError("member_access_unavailable")
    try:
        snapshot = await viewer_access(viewer)
        presented = await access.presented_by(viewer)
        if isinstance(snapshot, CheckResult) or presented is None:
            raise RetrievalUnavailableError("member_access_unavailable")
        family, mine = presented
        rooms, refs, direct_refs = await index.unit_room_index(unit)
        links = await links_in(access, unit)
    except RetrievalUnavailableError:
        raise
    except Exception as exc:
        raise RetrievalUnavailableError("member_access_unavailable") from exc
    known = full_room_refs(rooms)
    direct_rooms = frozenset(refs[ref] for ref in direct_refs)
    own = frozenset(
        key for room in rooms
        if (key := room_key(room.platform, room.primary_id)) in direct_rooms
        and any((room.platform, direct_identifier(room.platform, ref)) in mine for ref in room.ids)
    )
    readable = unit in snapshot.units
    viewable = frozenset(
        found for (platform, ref), owner in snapshot.room_units.items()
        if owner == unit and readable and (found := known.get(room_key(platform, ref)))
    )
    location = frozenset(
        room_key(room.platform, room.primary_id) for room in rooms if room.location
    )
    scope = MemberScope(
        unit=unit, viewer=viewer, viewer_ids=frozenset((viewer, *family)),
        rooms=viewable - direct_rooms, direct=readable and unit in snapshot.direct_units,
        location_rooms=location, known=MappingProxyType(dict(known)),
        direct_rooms=direct_rooms, own_rooms=own,
        before=closed_to(links, frozenset({viewer, *family})),
    )
    return scope, snapshot


class _MemberSession(SqlGraphRead):
    """The engine session under the member authority: every row passes `member_permits`."""

    def __init__(
        self,
        conn: Any,
        scope: MemberScope,
        snapshot: MemberScopeSnapshot,
        access: IdentityAccess,
        time: GraphReadTime,
        budget: GraphReadBudget,
        deadline: float,
    ) -> None:
        if time.system_at is not None or time.event_ceiling is not None:
            raise RetrievalUnavailableError("member_history_unavailable")
        super().__init__(conn, scope.unit, "member", time, budget, deadline)
        self.scope = scope
        self.snapshot = snapshot
        self._identity = access
        self._places: dict[str, Place] = {}
        self._unplaced: set[str] = set()
        self._unsent: set[str] = set()
        self._asked: set[str] = set()
        self._accounts = False
        self._sightings = False
        self.room_sightings = RoomSightings(conn, scope.unit, access)
        self.reuse_retrieval_work()

    @contextmanager
    def _telling(self, what: Literal["_accounts", "_sightings"]) -> Iterator[None]:
        """Rows admitted for what is told of them alone are never taken for rows to be shown."""
        held, self._reuse = self._reuse, None
        setattr(self, what, True)
        try:
            yield
        finally:
            setattr(self, what, False)
            self._reuse = held

    def from_direct_room(self, row: GraphRow) -> bool:
        """Whether an admitted row was said in a direct room (its holder's own)."""
        place = self._places.get(row.origin_room or "")
        return place is not None and place[1] is not None

    def _place(self, ref: str) -> None:
        if ref in self._places or ref in self._unplaced:
            return
        placed = place_room(self.scope, ref)
        if placed is None:
            self._unplaced.add(ref)
        else:
            self._places[ref] = placed

    async def _read_live(
        self, ids: tuple[str, ...], tables: Mapping[str, str],
    ) -> dict[str, tuple[RowRoute, Mapping[str, Any], bool]]:
        """The rows of `ids` the member may see, each decided as the first of its class."""
        rows = await read_classed_rows(self._conn, self._unit, ids, tables)
        await self._ask_unsent(rows.versions)
        heads = rows.heads(self._unsent, self.scope.before.records)
        first = frozenset(heads.values())
        seen = await self._admit(
            {key: rows.routes[key] for key in first},
            {key: rows.versions[key] for key in first if key in rows.versions})
        return {key: (route, rows.versions[key][0] if key in rows.versions else {}, held[2])
                for key, route in rows.routes.items()
                if (held := seen.get(heads[key])) is not None}

    async def _finish(
        self, chosen: tuple[str, ...],
        admitted: Mapping[str, tuple[RowRoute, Mapping[str, Any], bool]],
        projection: ReadProjection,
    ) -> list[tuple[GraphRow, str | None]]:
        """A row's shape was read with its limits; all else is as of a row with its content."""
        if projection != "shape":
            return await super()._finish(chosen, admitted, projection)
        rows: list[tuple[GraphRow, str | None]] = []
        for key in chosen:
            route, image, removed = admitted[key]
            if route.tombstoned:
                continue
            if removed or "reasoning" not in image:
                raise GraphReadError("row_shape_unavailable")
            withheld = withheld_content(image)
            rows.append((self._project(
                route, image, None if withheld else image, removed=False), withheld))
        return rows

    def know_tables(self, tables: Mapping[str, str]) -> None:
        """The table of each id a statement of this read named, so that it is not looked up."""
        if self._reuse is not None:
            self._reuse.tables.update(tables)

    async def _ask_unsent(
        self, versions: Mapping[str, tuple[Mapping[str, Any], bool]],
    ) -> None:
        """Which of `versions` were never delivered, asked once of each."""
        # Only a message, or what is of one, can be; most rows here are lines and claims.
        keys = tuple(key for key, (image, revoked) in versions.items()
                     if not revoked and key not in self._asked
                     and image.get("kind") not in KIND_TABLES)
        self._unsent |= await unsent_rows(self._conn, self._unit, keys)
        self._asked.update(keys)

    async def _load_social_preferences(
        self, versions: Mapping[str, tuple[Mapping[str, Any], bool]],
    ) -> set[str]:
        try:
            blocked = await opted_out_rows(self._identity, versions, self._social)
        except Exception as exc:
            raise GraphReadError("access_view_unavailable") from exc
        await self._ask_unsent(versions)
        for image, _ in versions.values():
            for ref in evidence_rooms(image.get("origin_room"), image.get("lineage")) or ():
                self._place(ref)
        return blocked

    def _permits(
        self, route: RowRoute, image: Mapping[str, Any], removed: bool, *, social_blocked: bool,
    ) -> bool:
        if route.tombstoned:
            # The engine answers a retention tombstone to every authority; a presentation
            # decides what it shows of one (query-engine.md «Authority»).
            return not removed
        self._links_missed += hides_somebody(self.scope.before, route.source, image)
        if not self.scope.before.permits((), route.graph_id, route.source):
            return False
        if self._accounts and image.get("part") == SKILL_PART:
            return skill_account_permits(
                self.scope, image=image, places=self._places, removed=removed,
                social_blocked=social_blocked,
            )
        if self._accounts and route.source == "graph_deed":
            return deed_account_permits(
                self.scope, image=image, places=self._places, removed=removed,
                social_blocked=social_blocked,
            )
        if self._sightings and route.source == "claim":
            return sighting_permits(image, removed=removed, social_blocked=social_blocked)
        return member_permits(
            self.scope, source=route.source, image=image, places=self._places,
            removed=removed, social_blocked=social_blocked, unsent=route.graph_id in self._unsent,
        )

    async def anchor_candidates(
        self, room: str | None = None, *, with_event: bool = False,
    ) -> GraphReadResult[GraphRow]:
        """The unit's open intentions and open situations the member may see, with content; with
        `room`, a room key, only those from that shared room, and `with_event`, only those that
        say when they take place."""
        cap = self._budget.candidates
        refs = stored_room_refs(self.scope) if room is None else (
            room_refs(self.scope, room) if room in self.scope.rooms else ())
        try:
            async with asyncio.timeout_at(self._deadline):
                kinds = await open_anchor_ids(
                    self._conn, self._unit, self._time.clock, cap + 1, refs, roomless=room is None,
                    with_event=with_event,
                )
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        self.know_tables({key: table for table, ids in zip(
            ("intention", "claim"), kinds, strict=True) for key in ids})
        rows: list[GraphRow] = []
        partial, withheld = False, None
        for ids in kinds:
            opened = await self.open_rows(ids[:cap])
            if opened.status == "unavailable" and not opened.rows_withheld:
                return opened
            withheld = withheld or opened.cause
            rows.extend(opened.values)
            partial = partial or opened.status == "partial" or len(ids) > cap
        if withheld is not None:
            return GraphReadResult("unavailable", tuple(rows), cause=withheld)
        if partial:
            return GraphReadResult("partial", tuple(rows), GraphStop("range", "candidates"))
        return GraphReadResult("ok", tuple(rows))

    async def stopped(self, intentions: tuple[str, ...]) -> GraphReadResult[str]:
        """Those of `intentions` a person's own stop ended, where the member may see the stop."""
        try:
            async with asyncio.timeout_at(self._deadline):
                stops = await stop_ids(self._conn, self._unit, intentions)
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        opened = await self.open_rows(tuple(stops), projection="structure")
        return GraphReadResult(
            opened.status,
            tuple(stops[row.graph_id] for row in opened.values if not row.deleted_source),
            opened.stop, cause=opened.cause,
        )

    async def deed_accounts(
        self, intentions: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[DeedAccount]:
        """The accounts of deeds that served `intentions`, newest first; the deed rows
        themselves never leave this read."""
        cap = min(self._budget.candidates, self._budget.rows)
        try:
            async with asyncio.timeout_at(self._deadline):
                served = dict(await deed_ids_serving(
                    self._conn, self._unit, intentions, cap + 1, stored_room_refs(self.scope),
                ))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        ids = tuple(served)
        with self._telling("_accounts"):
            opened = await self.open_rows(ids[:cap], projection=projection)
        accounts = tuple(
            _account(row, served[row.graph_id]) for row in opened.values
            if row.source == "graph_deed" and not row.deleted_source
        )
        if opened.status == "unavailable":
            return GraphReadResult("unavailable", accounts, cause=opened.cause)
        return _capped(
            GraphReadResult(opened.status, accounts, opened.stop), len(ids) > cap, "range",
        )

    async def sighted(
        self, posts: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, tuple[str, ...]]]:
        """Of each of `posts` the member may see, the ids of the people its live sightings name;
        the sighting rows themselves never leave this read."""
        opened = await self.open_rows(posts, projection="structure")
        if opened.status != "ok":
            return GraphReadResult("unavailable", cause=opened.cause or "posts_unread")
        try:
            with self._telling("_sightings"):
                async with asyncio.timeout_at(self._deadline):
                    people = await sighted_people(
                        self, {row.graph_id: row for row in opened.values})
        except RetrievalUnavailableError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return GraphReadResult("ok", tuple(
            (post, found["sighted"]) for post, found in people.items()))

    async def changed_by(
        self, intentions: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, str]]:
        """Of the intentions the member may see: (id, the person whose request the revision
        answers), whether or not they may see the request."""
        opened = await self.open_rows(intentions, projection="structure")
        if opened.status == "unavailable":
            return GraphReadResult("unavailable", cause=opened.cause)
        seen = tuple(row.graph_id for row in opened.values if row.kind == "intention")
        try:
            async with asyncio.timeout_at(self._deadline):
                askers = await change_askers(self._conn, self._unit, seen) if seen else {}
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return GraphReadResult(opened.status, tuple(askers.items()), opened.stop)

    async def learned_skills(self) -> GraphReadResult[SkillAccount]:
        """The accounts of the unit's live learned skills, newest first, of which the member may
        be told the skill, every row it was learned from, and what counts for or against it."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        with self._telling("_accounts"):
            return await self._learned_skills()

    async def _learned_skills(self) -> GraphReadResult[SkillAccount]:
        cap, now = min(self._budget.candidates, self._budget.rows), self._time.clock
        try:
            async with asyncio.timeout_at(self._deadline):
                if not await any_live_skill(self._conn, self._unit):
                    return GraphReadResult("ok")
                heads = await live_skills(self._conn, self._unit, now, cap + 1)
                found = await grounded_skills(
                    self, heads[:cap], self._budget.rows, cap, lambda head: True)
                accounts = []
                for head, (id_, skill, cited) in found:
                    if head.asserted_at is None:
                        return GraphReadResult("unavailable", cause="learned_skills_unread")
                    stored = stored_skill(skill.name, skill.when_to_load, skill.body, skill.tools)
                    support, contradiction = await skill_tally_within(
                        self._conn, self._unit,
                        {"id": id_, "content": stored, "asserted_at": head.asserted_at}, now,
                        self._account_permitted,
                    )
                    accounts.append(SkillAccount(
                        skill.name, skill.when_to_load, skill.tools, head.asserted_at,
                        len(cited), support, contradiction,
                    ))
        except RetrievalUnavailableError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return _capped(GraphReadResult("ok", tuple(accounts)), len(heads) > cap, "range")

    def _account_permitted(self, image: Mapping[str, Any]) -> bool:
        """Whether a verdict, deed or answer may count in what the member is told."""
        for ref in evidence_rooms(image.get("origin_room"), image.get("lineage")) or ():
            self._place(ref)
        return deed_account_permits(
            self.scope, image=image, places=self._places, removed=False, social_blocked=False)

    async def current(self, graph_ids: tuple[str, ...]) -> GraphReadResult[tuple[str, GraphRow]]:
        """Each visible id's current revision, ended ones included: (asked id, current row)."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        keys = tuple(dict.fromkeys(graph_ids))[: min(self._budget.anchors, self._budget.candidates)]
        try:
            async with asyncio.timeout_at(self._deadline):
                roots = {row.graph_id: row for row, _ in await self._open(keys, "structure")}
                current, incomplete = await advance_revisions(self, roots)
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        pairs = tuple(
            (root, row) for root, row in current.items()
            if row.state != "superseded" and not row.deleted_source
        )
        if incomplete:
            return GraphReadResult("partial", pairs, GraphStop("revisions", "revision_hops"))
        over = len(dict.fromkeys(graph_ids)) > len(keys)
        return _capped(GraphReadResult("ok", pairs), over, "revisions")

    async def holdings(
        self, span: Window, after: tuple[datetime, str] | None, limit: int,
    ) -> GraphReadResult[GraphRow]:
        """The rows of every kind the member may be sent in `span`, newest first, after
        `after`: at most `limit + 1`, so a caller knows whether more follow."""
        return await window_rows(self, span, after, limit, lambda row: sent_as(row) is not None)

    async def open_holdings(
        self, after: str | None, limit: int,
    ) -> GraphReadResult[GraphRow]:
        """The open intentions and open situations the member may be sent, by id, however old."""
        return await open_rows_range(self, after, limit, is_open_holding)

    async def holding_lines(self, sources: tuple[str, ...]) -> GraphReadResult[GraphEdge]:
        return await holding_lines(self, sources)

    async def holding_messages(
        self, native_ids: tuple[int, ...],
    ) -> GraphReadResult[tuple[int, bool, bool, str | None]]:
        """Of each message an admitted row names: (id, whether it is Nora's, whether removed,
        its graph id)."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        try:
            async with asyncio.timeout_at(self._deadline):
                facts = await message_facts(self._conn, self._unit, native_ids)
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return GraphReadResult("ok", tuple((key, *fact) for key, fact in facts.items()))

    async def message_media(
        self, native_ids: tuple[int, ...],
    ) -> GraphReadResult[MessageMedia]:
        """The pictures and films the messages of admitted rows carried, none admitted yet."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        try:
            async with asyncio.timeout_at(self._deadline):
                found = await message_media(self._conn, self._unit, native_ids)
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return GraphReadResult("ok", found)

    async def newest_media(
        self, graph_ids: tuple[str, ...], each: int,
    ) -> GraphReadResult[tuple[str, int, MessageMedia]]:
        """As the statement of that name, in a part of its own: where it fails or is slow, the
        rest of the read goes on."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        # Postgres ends it, for a statement that is cancelled from here takes its connection along.
        left = self._deadline - asyncio.get_running_loop().time()
        limit = sa.text("SELECT set_config('statement_timeout', :to, true)")
        try:
            async with asyncio.timeout_at(self._deadline), self._conn.begin_nested():
                was = await self._conn.scalar(sa.text("SHOW statement_timeout"))
                await self._conn.execute(limit, {"to": str(max(1, int(left * 500)))})
                found = await newest_media(self._conn, self._unit, graph_ids, each)
                await self._conn.execute(limit, {"to": was})
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return GraphReadResult("ok", found)

    async def told_as(self, graph_ids: tuple[str, ...]) -> GraphReadResult[tuple[str, str]]:
        """Each visible id with the id of the row it is told as: its own, or the one row it only
        holds. One that says nothing is missing."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        try:
            async with asyncio.timeout_at(self._deadline):
                rows = self._structural_rows(await self._read_structure(graph_ids))
                told = await told_rows(self, rows)
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return GraphReadResult("ok", tuple(
            (key, told[key].graph_id) for key in graph_ids if key in told))

    async def holding_notes(
        self, targets: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, str]]:
        """The live claims about each of `targets` the member may see, newest first."""
        return await note_ids(self, targets)

    async def items_since(
        self, ref: str, since: tuple[datetime, ...],
    ) -> GraphReadResult[int | None]:
        """Items the member may see after each of `since`, in a shared room they may view, from
        one read of the newest; one older than all that read counts as None."""
        place = place_room(self.scope, ref)
        shared = place is not None and place[1] is None and place[0] in self.scope.rooms
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        if place is None or not shared or not since:
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
        room = room_refs(self.scope, place[0])
        cap = self._budget.candidates
        try:
            async with asyncio.timeout_at(self._deadline):
                items = await newest_room_items(
                    self._conn, self._unit, room, min(since), self._time.clock, cap + 1,
                )
                self.know_tables({key: table for key, _, table in items[:cap]})
                admitted = await self._open(tuple(key for key, *_ in items[:cap]), "structure")
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        shown = {row.graph_id for row, _ in admitted if not row.deleted_source}
        times = [at for key, at, _ in items[:cap] if key in shown]
        # Past the cap only what arrived after the oldest item read is counted whole.
        floor = items[cap - 1][1] if len(items) > cap else None
        totals = tuple(
            None if floor is not None and start < floor
            else sum(at > start for at in times) for start in since
        )
        if None in totals:
            return GraphReadResult("partial", totals, GraphStop("range", "candidates"))
        return GraphReadResult("ok", totals)


class SqlMemberRead:
    """A member read's whole surface: no search, key or page operation reaches it, and its one
    range is the holdings range, so nothing can call one outside the member rule's reads."""

    def __init__(self, session: _MemberSession) -> None:
        self._session = session
        self.scope = session.scope
        self.snapshot = session.snapshot

    async def open_rows(
        self, graph_ids: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[GraphRow]:
        return await self._session.open_rows(graph_ids, projection=projection)

    async def edge_batch(
        self, endpoints: tuple[str, ...], types: tuple[EdgeType, ...] = (),
    ) -> tuple[GraphReadResult[GraphRow], dict[str, GraphRow]]:
        return await self._session.edge_batch(endpoints, types)

    async def anchor_candidates(
        self, room: str | None = None, *, with_event: bool = False,
    ) -> GraphReadResult[GraphRow]:
        return await self._session.anchor_candidates(room, with_event=with_event)

    async def stopped(self, intentions: tuple[str, ...]) -> GraphReadResult[str]:
        return await self._session.stopped(intentions)

    async def deed_accounts(
        self, intentions: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[DeedAccount]:
        return await self._session.deed_accounts(intentions, projection=projection)

    async def sighted(
        self, posts: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, tuple[str, ...]]]:
        return await self._session.sighted(posts)

    async def changed_by(
        self, intentions: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, str]]:
        return await self._session.changed_by(intentions)

    async def current(self, graph_ids: tuple[str, ...]) -> GraphReadResult[tuple[str, GraphRow]]:
        return await self._session.current(graph_ids)

    async def items_since(
        self, ref: str, since: tuple[datetime, ...],
    ) -> GraphReadResult[int | None]:
        return await self._session.items_since(ref, since)

    async def holdings(
        self, span: Window, after: tuple[datetime, str] | None, limit: int,
    ) -> GraphReadResult[GraphRow]:
        return await self._session.holdings(span, after, limit)

    async def open_holdings(self, after: str | None, limit: int) -> GraphReadResult[GraphRow]:
        return await self._session.open_holdings(after, limit)

    async def holding_lines(self, sources: tuple[str, ...]) -> GraphReadResult[GraphEdge]:
        return await self._session.holding_lines(sources)

    async def holding_messages(
        self, native_ids: tuple[int, ...],
    ) -> GraphReadResult[tuple[int, bool, bool, str | None]]:
        return await self._session.holding_messages(native_ids)

    async def message_media(
        self, native_ids: tuple[int, ...],
    ) -> GraphReadResult[MessageMedia]:
        return await self._session.message_media(native_ids)

    async def newest_media(
        self, graph_ids: tuple[str, ...], each: int,
    ) -> GraphReadResult[tuple[str, int, MessageMedia]]:
        return await self._session.newest_media(graph_ids, each)

    async def told_as(self, graph_ids: tuple[str, ...]) -> GraphReadResult[tuple[str, str]]:
        return await self._session.told_as(graph_ids)

    async def holding_notes(
        self, targets: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, str]]:
        return await self._session.holding_notes(targets)

    async def learned_skills(self) -> GraphReadResult[SkillAccount]:
        return await self._session.learned_skills()

    def from_direct_room(self, row: GraphRow) -> bool:
        return self._session.from_direct_room(row)

    def close(self) -> None:
        self._session.close()


async def decided_scope(conn: Any, scope: MemberScope) -> MemberScope:
    """The scope with each listed room decided from its recorded lines, read in the snapshot."""
    refs = tuple(sorted({(platform, ref) for platform, _, ref in (
        key.partition(":") for key in scope.known)}))
    recorded: dict[str, frozenset[str]] = {}
    for (platform, ref), kinds in (await recorded_room_kinds(conn, refs)).items():
        key = scope.known[room_key(platform, ref)]
        recorded[key] = recorded.get(key, frozenset()) | kinds
    return decide_rooms(scope, recorded)


def member_read(
    conn: Any, scope: MemberScope, snapshot: MemberScopeSnapshot, access: IdentityAccess,
    time: GraphReadTime, budget: GraphReadBudget, deadline: float,
) -> SqlMemberRead:
    return SqlMemberRead(_MemberSession(conn, scope, snapshot, access, time, budget, deadline))


def _capped(result: GraphReadResult[_T], over: bool, operation: Any) -> GraphReadResult[_T]:
    if result.status != "ok" or not over:
        return result
    return GraphReadResult("partial", result.values, GraphStop(operation, "candidates"))


def _account(row: GraphRow, intention: str) -> DeedAccount:
    image = row.image or {}
    text, outcome = image.get("text"), image.get("outcome")
    return DeedAccount(
        intention=intention,
        text=text if isinstance(text, str) else None,
        outcome=outcome if isinstance(outcome, str) else None,
        incomplete=image.get("incomplete") is True, at=row.event_time or row.asserted_at,
    )
