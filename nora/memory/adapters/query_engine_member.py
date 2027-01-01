"""The member authority's session: what one signed-in person may be shown of one unit.

What they may be shown is their own clearance (`RetrievalAccess.of_oneself`), asked once per
read and never given by the caller: the store is searched within its rooms, and each row found is
asked about again. Rows come back as the engine returns them; masking coordinates and screening
text is the consumer's job.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from datetime import datetime
from functools import partial
from types import MappingProxyType
from typing import Any, Literal, Protocol, TypeVar

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.domain.clearance import Clearance
from nora.domain.lineage import RoomFacts, room_key
from nora.domain.managed import CheckResult
from nora.memory.adapters.lesson_tally import skill_tally_within
from nora.memory.adapters.query_engine_classes import read_classed_rows
from nora.memory.adapters.query_engine_clock import withheld_content
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_holdings import (
    but_withheld,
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
    newer_than,
    newest_room_items,
    open_anchor_ids,
    stop_ids,
    unsent_rows,
)
from nora.memory.adapters.query_engine_refusals import link_carries
from nora.memory.adapters.query_engine_rows import KIND_TABLES, GraphReadError, RowRoute
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.query_engine_sightings import sighted_people
from nora.memory.adapters.query_engine_skills import any_live_skill, grounded_skills, live_skills
from nora.memory.adapters.query_engine_standing import standing_ids
from nora.memory.adapters.query_engine_told import told_rows
from nora.memory.adapters.query_engine_walk import around, current_found, matching
from nora.memory.adapters.retrieval_scope import opted_out_rows
from nora.memory.adapters.room_sightings import RoomSightings
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.holdings import Window, is_open_holding, sent_as
from nora.memory.domain.member_scope import MemberScope, room_refs
from nora.memory.domain.page_limits import (
    may_leave,
    on_a_page,
    told_as_account,
    told_beside_a_picture,
)
from nora.memory.domain.query_engine import (
    LINKS_UNREAD,
    REVISIONS_UNREAD,
    DeedAccount,
    GraphEdge,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    GraphStep,
    GraphStop,
    MessageMedia,
    ReadProjection,
    ShownWords,
    SkillAccount,
)
from nora.memory.domain.retrieval import (
    Meaning,
    QuerySearch,
    RetrievalScope,
    RetrievalUnavailableError,
)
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
_STATEMENT_LIMIT = sa.text("SELECT set_config('statement_timeout', :to, true)")

MemberAccess = Callable[[str], Awaitable[MemberScopeSnapshot | CheckResult]]


class PageAccess(Protocol):
    """What one person may be shown of a unit, and every room known in it."""

    access: IdentityAccess

    async def of_oneself(self, unit: str, person: str) -> Clearance: ...

    async def unit_room_index(
        self, unit: str,
    ) -> tuple[tuple[RoomFacts, ...], dict[str, str], frozenset[str]]: ...


async def member_scope(
    viewer_access: MemberAccess, pages: PageAccess, unit: str, viewer: str, *,
    outside: bool = False,
) -> tuple[MemberScope, MemberScopeSnapshot]:
    """Mint the member's scope in `unit` before any snapshot opens; what is unread of it makes it
    unavailable. The answer of managed access is asked first: whoever compares it afterwards then
    learns of a change between the two."""
    try:
        snapshot = await viewer_access(viewer)
        presented = await pages.access.presented_by(viewer)
        if isinstance(snapshot, CheckResult) or presented is None:
            raise RetrievalUnavailableError("member_access_unavailable")
        _, keys, private = await pages.unit_room_index(unit)
    except RetrievalUnavailableError:
        raise
    except Exception as exc:
        raise RetrievalUnavailableError("member_access_unavailable") from exc
    clearance = await pages.of_oneself(unit, viewer)
    if outside:
        clearance = clearance.for_outside()
    known = {ref: key for ref, key in keys.items() if ref not in private}
    return MemberScope(
        unit=unit, viewer_ids=frozenset((viewer, *presented[0])), clearance=clearance,
        known=MappingProxyType(known), outside=outside,
        viewed=frozenset(
            key for (platform, ref), owner in snapshot.room_units.items()
            if owner == unit and (key := known.get(room_key(platform, ref))) is not None),
    ), snapshot


class _MemberSession(SqlGraphRead):
    """The member authority's session: each row is for a page, and the member may know it."""

    def __init__(
        self,
        conn: Any,
        scope: MemberScope,
        snapshot: MemberScopeSnapshot,
        access: IdentityAccess,
        time: GraphReadTime,
        budget: GraphReadBudget,
        deadline: float,
        search: QuerySearch,
        meaning: Meaning,
    ) -> None:
        if time.system_at is not None or time.event_ceiling is not None:
            raise RetrievalUnavailableError("member_history_unavailable")
        super().__init__(conn, scope.unit, "member", time, budget, deadline)
        self.scope = scope
        self.search, self.meaning = search, meaning
        self._clearance = scope.clearance
        self.snapshot = snapshot
        self._identity = access
        self._unsent: set[str] = set()
        self._asked: set[str] = set()
        self._accounts = False
        self._sightings = False
        self.room_sightings = RoomSightings(conn, scope.unit, access)
        self.reuse_retrieval_work()

    @property
    def search_scope(self) -> RetrievalScope:
        """What the member may be shown, as a search takes it: it is of no room."""
        return RetrievalScope(self._unit, "", False, frozenset(), frozenset(), None, {},
                              clearance=self.scope.clearance)

    @asynccontextmanager
    async def apart(self, *, search: bool = False) -> AsyncIterator[None]:
        """A part of its own: where it fails or is slow, the rest of the read goes on. A `search`
        is not begun once the time a read has for those is over."""
        async with asyncio.timeout_at(self._deadline), self._conn.begin_nested():
            was = await self._conn.scalar(sa.text("SHOW statement_timeout"))
            await self._end_by(self.scan_deadline if search else self._deadline)
            yield
            await self._conn.execute(_STATEMENT_LIMIT, {"to": was})

    async def begin_scan(self) -> None:
        await self._end_by(self.scan_deadline)

    async def _end_by(self, deadline: float) -> None:
        """Let Postgres end a slow statement at half of what is left until `deadline`."""
        # One that is cancelled from here takes its connection along, and all that was found.
        left = deadline - asyncio.get_running_loop().time()
        if left <= 0:
            raise RetrievalUnavailableError("no_time_left")
        await self._conn.execute(_STATEMENT_LIMIT, {"to": str(max(1, int(left * 500)))})

    def _asks_about(self, people: frozenset[str]) -> bool:
        return bool(people)  # Whose play the member may know is asked of each row.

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
        """Whether an admitted row was said in the viewer's own private chat."""
        return row.origin_room in self.scope.clearance.here

    def searched(self, room: str | None = None) -> tuple[str, ...]:
        """The references the store is searched for: of every room the viewer may be shown, or of
        the shared one with the key `room` if they may be shown it."""
        rooms = self.scope.clearance.rooms
        return tuple(sorted(rooms)) if room is None else tuple(
            ref for ref in room_refs(self.scope, room) if ref in rooms)

    async def _read_live(
        self, ids: tuple[str, ...], tables: Mapping[str, str],
    ) -> dict[str, tuple[RowRoute, Mapping[str, Any], bool]]:
        """The rows of `ids` the member may see, each decided as the first of its class."""
        rows = await read_classed_rows(self._conn, self._unit, ids, tables)
        await self._ask_unsent(rows.versions)
        heads = rows.heads(self._unsent, self.scope.clearance.before.records)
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

    async def opted_out(self) -> frozenset[str]:
        """Everybody who turned social reading off, under each id of theirs. Raises when unread."""
        await self._identity.refresh_aliases()
        return await self._identity.social_off_ids(
            {person.person_id for person in self._identity.known_refs()})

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
        return blocked

    def _permits(
        self, route: RowRoute, image: Mapping[str, Any], removed: bool, *, social_blocked: bool,
    ) -> bool:
        if route.tombstoned:
            # The engine answers a retention tombstone to every authority; a presentation
            # decides what it shows of one (query-engine.md «Authority»).
            return not removed
        if removed or social_blocked or route.graph_id in self._unsent or (
                not self._on_page(route.source, image)):
            return False
        return self._cleared(route.source, image, route.graph_id)

    def _on_page(self, source: str, image: Mapping[str, Any]) -> bool:
        if self._accounts and (source == "graph_deed" or image.get("part") == SKILL_PART):
            return self._told_as_account(source, image)
        if self._sightings and source == "claim":
            return told_beside_a_picture(image)
        return on_a_page(source, image, viewer_ids=self.scope.viewer_ids,
                         private=self.scope.clearance.here) and (
                             not self.scope.outside or may_leave(source, image))

    def _told_as_account(self, source: str, image: Mapping[str, Any]) -> bool:
        # An internal row never leaves, and an account tells what its rows say.
        return told_as_account(source, image) and (
            not self.scope.outside or image.get("exposure") == "external")

    def _cleared(self, source: str, image: Mapping[str, Any], record: str | None) -> bool:
        clearance, lineage = self.scope.clearance, image.get("lineage")
        about: dict[str, Any] = {
            "origin": image.get("origin_room"), "source": source, "record": record}
        if clearance.permits(lineage, pointer=image.get("pointer_kind") is not None, **about):
            return True
        self._links_missed += clearance.unsure(lineage, **about)
        return False

    async def anchor_candidates(
        self, room: str | None = None, *, with_event: bool = False,
    ) -> GraphReadResult[GraphRow]:
        """The unit's open intentions and open situations the member may see, with content; with
        `room`, a room key, only those from that shared room, and `with_event`, only those that
        say when they take place."""
        cap = self._budget.candidates
        refs = self.searched(room)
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
        stop, withheld = None, None
        for ids in kinds:
            opened = await self.open_rows(ids[:cap])
            if opened.status == "unavailable" and not opened.rows_withheld:
                return opened
            withheld = withheld or opened.cause
            rows.extend(opened.values)
            if opened.stop or len(ids) > cap:
                stop = GraphStop("range", "candidates")
        return but_withheld(tuple(rows), withheld, stop)

    async def stopped(self, intentions: tuple[str, ...]) -> GraphReadResult[str]:
        """Those of `intentions` a person's own stop ended, where the member may see the stop."""
        try:
            async with asyncio.timeout_at(self._deadline):
                stops = await stop_ids(self._conn, self._unit, intentions)
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        opened = await self.open_rows(tuple(stops), projection="structure")
        return opened.carrying(tuple(
            stops[row.graph_id] for row in opened.values if not row.deleted_source))

    async def deed_accounts(
        self, intentions: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[DeedAccount]:
        """The accounts of deeds that served `intentions`, newest first; the deed rows
        themselves never leave this read, and to an MCP client there are none."""
        if self.scope.outside:
            return GraphReadResult("ok")
        cap = min(self._budget.candidates, self._budget.rows)
        try:
            async with asyncio.timeout_at(self._deadline):
                served = dict(await deed_ids_serving(
                    self._conn, self._unit, intentions, cap + 1, self.searched(),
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
        return _capped(opened.carrying(accounts), len(ids) > cap, "range")

    async def sighted(
        self, posts: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, tuple[str, ...]]]:
        """Of each of `posts` the member may see, the ids of the people its live sightings name;
        the sighting rows themselves never leave this read, and an MCP client is told of none."""
        if self.scope.outside:
            return GraphReadResult("ok")
        opened = await self.open_rows(posts, projection="structure")
        if not opened.whole:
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
        answers), whether or not they may see the request. It may be one of a private chat, so an
        MCP client is told of nobody."""
        if self.scope.outside:
            return GraphReadResult("ok")
        opened = await self.open_rows(intentions, projection="structure")
        if opened.status == "unavailable":
            return GraphReadResult("unavailable", cause=opened.cause)
        seen = tuple(row.graph_id for row in opened.values if row.kind == "intention")
        try:
            async with asyncio.timeout_at(self._deadline):
                askers = await change_askers(self._conn, self._unit, seen) if seen else {}
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return opened.carrying(tuple(askers.items()))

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
        missed = self._links_missed
        cleared = self._told_as_account("graph_deed", image) and self._cleared(
            "graph_deed", image, None)
        if self._links_missed > missed:  # A count that is short would not say so.
            raise RetrievalUnavailableError(LINKS_UNREAD)
        return cleared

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
        over = len(dict.fromkeys(graph_ids)) > len(keys)
        return _capped(GraphReadResult(
            "partial" if incomplete else "ok", pairs,
            cause=REVISIONS_UNREAD if incomplete else None), over, "revisions")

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
        try:
            async with self.apart():
                found = await newest_media(
                    self._conn, self._unit, graph_ids, each, self.searched(),
                    partial(link_carries, self))
        except RetrievalUnavailableError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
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

    async def standing(self, versions: tuple[str, ...]) -> GraphReadResult[str]:
        """Those of `versions`, all of them admitted, where everything they came from is known
        and still stands as it was said."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        try:
            async with asyncio.timeout_at(self._deadline):
                found = await standing_ids(self._conn, self._unit, versions)
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return GraphReadResult("ok", found)

    async def items_since(
        self, ref: str, since: tuple[datetime, ...],
    ) -> GraphReadResult[int | None]:
        """Items the member may see after each of `since`, in a shared room they may view, from
        one read of the newest; one older than all that read counts as None."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        room = self.searched(self.scope.known.get(ref, ""))
        if not room or not since:
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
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
        totals = newer_than(items, shown, since, cap)
        if None in totals:
            return GraphReadResult("ok", totals, GraphStop("range", "candidates"))
        return GraphReadResult("ok", totals)


class SqlMemberRead:
    """A member read's whole surface: no key or page operation reaches it, its ranges are the
    holdings and what people did online, and its search is that of a query over holdings, so nothing
    can call one that asks no clearance."""

    def __init__(self, session: _MemberSession) -> None:
        self._session = session
        self.scope = session.scope
        self.snapshot = session.snapshot

    async def open_rows(
        self, graph_ids: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[GraphRow]:
        return await self._session.open_rows(graph_ids, projection=projection)

    def activity_rows(
        self, people: frozenset[str], start: datetime, end: datetime,
    ) -> AsyncIterator[GraphRow]:
        return self._session.activity_rows(people, start, end)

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

    async def standing(self, versions: tuple[str, ...]) -> GraphReadResult[str]:
        return await self._session.standing(versions)

    async def learned_skills(self) -> GraphReadResult[SkillAccount]:
        return await self._session.learned_skills()

    @property
    def left_out(self) -> str | None:
        return self._session.left_out

    async def current_found(self, graph_ids: tuple[str, ...]) -> GraphReadResult[GraphRow]:
        return await current_found(self._session, graph_ids)

    async def by_words(
        self, words: str, places: int, shown: ShownWords,
    ) -> GraphReadResult[GraphRow]:
        return await matching(
            self._session, words, places, shown, titles=self._session.search.titles)

    async def by_meaning(
        self, words: str, places: int, shown: ShownWords,
    ) -> GraphReadResult[GraphRow]:
        meaning = self._session.meaning
        if not meaning.asked:
            return GraphReadResult("partial", cause="meaning_not_asked")
        return GraphReadResult("ok") if meaning.vector is None else await matching(
            self._session, words, places, shown, embedding=meaning.vector,
            model=self._session.search.model)

    async def around(
        self, rows: tuple[str, ...], seen: Collection[str], places: int,
    ) -> GraphReadResult[GraphStep]:
        return await around(self._session, rows, seen, places)

    async def opted_out(self) -> frozenset[str]:
        return await self._session.opted_out()

    def from_direct_room(self, row: GraphRow) -> bool:
        return self._session.from_direct_room(row)

    def close(self) -> None:
        self._session.close()


def member_read(
    conn: Any, scope: MemberScope, snapshot: MemberScopeSnapshot, access: IdentityAccess,
    time: GraphReadTime, budget: GraphReadBudget, deadline: float,
    search: QuerySearch = QuerySearch(),  # noqa: B008 — frozen, and it holds nothing
    meaning: Meaning = Meaning(),  # noqa: B008 — the same
) -> SqlMemberRead:
    return SqlMemberRead(_MemberSession(
        conn, scope, snapshot, access, time, budget, deadline, search, meaning))


def _capped(result: GraphReadResult[_T], over: bool, operation: Any) -> GraphReadResult[_T]:
    if result.stop or not over:
        return result
    return replace(result, stop=GraphStop(operation, "candidates"))


def _account(row: GraphRow, intention: str) -> DeedAccount:
    image = row.image or {}
    text, outcome = image.get("text"), image.get("outcome")
    return DeedAccount(
        intention=intention,
        text=text if isinstance(text, str) else None,
        outcome=outcome if isinstance(outcome, str) else None,
        incomplete=image.get("incomplete") is True, at=row.event_time or row.asserted_at,
    )
