"""In-memory peer of the bounded graph-query port."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from math import sqrt
from typing import Any, TypeVar

from nora.domain.lineage import RoomFacts, room_key
from nora.domain.managed import CheckResult
from nora.memory import (
    EXACT_VECTOR_SCOPE_ROWS,
    LEXICAL_SCOPE_ROWS,
    EdgeType,
    EntityGraphKey,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    GraphStop,
    MemberScope,
    MessageGraphKey,
    PointerKind,
    ReadAuthority,
    ReadBound,
    ReadingRoom,
    ReadOperation,
    ReadProjection,
    RetrievalUnavailableError,
    decide_rooms,
    full_room_refs,
)
from nora.testing.graph_member_read import FakeMemberRead

_Row = TypeVar("_Row")


@dataclass(frozen=True, slots=True)
class FakeGraphVersion:
    row: GraphRow
    recorded_at: datetime
    superseded_at: datetime | None = None
    audience_rooms: frozenset[str] | None = None
    text: str = ""
    embedding: tuple[float, ...] = ()
    embedding_model: str | None = None


class FakeGraphQueryEngine:
    def __init__(
        self, rooms: Mapping[tuple[str, str], str], *,
        direct_rooms: frozenset[tuple[str, str]] = frozenset(),
        viewer_access: Callable[[str], Awaitable[Any]] | None = None,
        holders: Mapping[tuple[str, str], str] | None = None,
        also_ids: Mapping[tuple[str, str], frozenset[str]] | None = None,
    ) -> None:
        self._rooms = dict(rooms)
        # A room's further ids, by its first: a row may name it by any of them.
        self._also_ids = dict(also_ids or {})
        self._direct_rooms = direct_rooms
        self._viewer_access = viewer_access
        self._holders = dict(holders or {})
        self.versions: list[FakeGraphVersion] = []
        self.revocations: set[tuple[str, str]] = set()
        self.history_available = True
        self.search_available = True

    @asynccontextmanager
    async def open_audience(
        self,
        room: ReadingRoom,
        concerns: frozenset[str],
        time: GraphReadTime,
        budget: GraphReadBudget,
    ) -> AsyncIterator[_FakeGraphRead]:
        unit = (
            room.expected_unit if room.whole_unit
            else self._rooms.get((room.platform, room.conversation_id))
        )
        if unit is None or room.expected_unit not in (None, unit):
            raise RetrievalUnavailableError("reading_room_unavailable")
        read = _FakeGraphRead(
            unit,
            room.conversation_id,
            time,
            budget,
            tuple(self.versions),
            frozenset(self.revocations),
            self.history_available,
            self.search_available,
            room_keys=frozenset(
                key for (platform, ref), owner in self._rooms.items() if owner == unit
                for key in (ref, f"{platform}:{ref}")
            ) if room.whole_unit else None,
            direct_keys=frozenset(
                key for platform, ref in self._direct_rooms
                if self._rooms.get((platform, ref)) == unit
                for key in (ref, f"{platform}:{ref}")
            ),
        )
        try:
            yield read
        finally:
            read.closed = True

    @asynccontextmanager
    async def open_mechanical(
        self,
        unit: str,
        time: GraphReadTime,
        budget: GraphReadBudget,
    ) -> AsyncIterator[_FakeGraphRead]:
        async with self._open_unit(unit, "mechanical", time, budget) as read:
            yield read

    @asynccontextmanager
    async def open_operator(
        self,
        unit: str,
        time: GraphReadTime,
        budget: GraphReadBudget,
    ) -> AsyncIterator[_FakeGraphRead]:
        async with self._open_unit(unit, "operator", time, budget) as read:
            yield read

    @asynccontextmanager
    async def open_member(
        self, unit: str, viewer: str, time: GraphReadTime, budget: GraphReadBudget,
    ) -> AsyncIterator[FakeMemberRead]:
        if self._viewer_access is None or not unit or not viewer:
            raise RetrievalUnavailableError("member_authority_unavailable")
        try:
            snapshot = await self._viewer_access(viewer)
        except Exception as exc:
            raise RetrievalUnavailableError("member_access_unavailable") from exc
        if isinstance(snapshot, CheckResult):
            raise RetrievalUnavailableError("member_access_unavailable")
        known = full_room_refs(
            RoomFacts(platform, frozenset({ref, *self._also_ids.get((platform, ref), ())}),
                      owner, None, primary_id=ref)
            for (platform, ref), owner in self._rooms.items() if owner == unit
        )
        direct = frozenset(room_key(*room) for room in self._direct_rooms
                           if self._rooms.get(room) == unit)
        readable = unit in snapshot.units
        viewable = frozenset(
            found for (platform, ref), owner in snapshot.room_units.items()
            if owner == unit and readable and (found := known.get(room_key(platform, ref)))
        )
        scope = MemberScope(
            unit=unit, viewer=viewer, viewer_ids=frozenset({viewer}), rooms=viewable - direct,
            direct=readable and unit in snapshot.direct_units, known=known,
            direct_rooms=direct, own_rooms=frozenset(
                room_key(*room) for room, holder in self._holders.items() if holder == viewer
            ) & direct,
        )
        # What each room is comes from its recorded lines, hidden ones too, as in the engine.
        recorded: dict[str, frozenset[str]] = {}
        for version in self.versions:
            row, said = version.row, (version.row.image or {}).get("conversation_type")
            key = known.get(row.origin_room or "")
            if row.unit == unit and row.source == "messages" and said in ("dm", "group") and key:
                recorded[key] = recorded.get(key, frozenset()) | {str(said)}
        scope = decide_rooms(scope, recorded)
        rows = tuple(
            version.row for version in self.versions
            if version.row.unit == unit and version.superseded_at is None
        )
        revoked = frozenset(key for owner, key in self.revocations if owner == unit)
        read = FakeMemberRead(scope, snapshot, rows, revoked, budget)
        try:
            yield read
        finally:
            read.closed = True

    @asynccontextmanager
    async def _open_unit(
        self,
        unit: str,
        authority: ReadAuthority,
        time: GraphReadTime,
        budget: GraphReadBudget,
        *,
        subject: str | None = None,
    ) -> AsyncIterator[_FakeGraphRead]:
        if not unit or authority == "audience" or (authority == "subject" and not subject):
            raise RetrievalUnavailableError("reading_authority_unavailable")
        read = _FakeGraphRead(
            unit,
            None,
            time,
            budget,
            tuple(self.versions),
            frozenset(self.revocations),
            self.history_available,
            self.search_available,
            authority=authority,
            subject=subject,
        )
        try:
            yield read
        finally:
            read.closed = True


class _FakeGraphRead:
    def __init__(
        self,
        unit: str,
        room: str | None,
        time: GraphReadTime,
        budget: GraphReadBudget,
        versions: tuple[FakeGraphVersion, ...],
        revocations: frozenset[tuple[str, str]],
        history: bool,
        search: bool,
        *,
        authority: ReadAuthority = "audience",
        subject: str | None = None,
        room_keys: frozenset[str] | None = None,
        direct_keys: frozenset[str] = frozenset(),
    ) -> None:
        self._authority = authority
        self._room_keys = room_keys
        self._direct_keys = direct_keys
        self._subject = subject
        self._unit = unit
        self._room = room
        self._time = time
        self._budget = budget
        self._history = history
        self._search = search
        at = time.system_at
        self._versions = {
            version.row.graph_id: version
            for version in versions
            if version.row.unit == unit
            and (
                (
                    version.recorded_at <= at
                    and (version.superseded_at is None or at < version.superseded_at)
                )
                if at is not None
                else version.superseded_at is None
            )
        }
        self._revocations = revocations
        self.closed = False

    @property
    def unit(self) -> str:
        return self._unit

    def _eligible(self, key: str) -> FakeGraphVersion | None:
        version = self._versions.get(key)
        if version is None:
            return None
        row = version.row
        ceiling = self._time.event_ceiling
        removed = row.state == "hidden" or (self._unit, key) in self._revocations
        if (removed and self._authority in ("audience", "subject")) or (
            ceiling is not None and row.event_time is not None and row.event_time > ceiling
        ):
            return None
        if row.exposure == "operator" and self._authority != "operator":
            return None
        if self._authority == "subject" and self._subject not in _identities(row):
            return None
        if (
            self._authority == "audience"
            and self._room_keys is None
            and version.audience_rooms is not None
            and self._room not in version.audience_rooms
        ):
            return None
        if self._room_keys is not None:
            origin = row.origin_room
            if origin is not None and origin not in self._room_keys:
                return None
            if origin is None and row.source in ("messages", "graph_exchange"):
                return None
            direct = origin in self._direct_keys or (
                (row.image or {}).get("conversation_type") == "dm"
            )
            if direct and row.kind != "claim":
                return None
        return version

    def _result(
        self,
        values: tuple[_Row, ...],
        operation: ReadOperation,
        *,
        cap: int | None = None,
        candidate_count: int = 0,
    ) -> GraphReadResult[_Row]:
        if self.closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        if not self._history and self._time.system_at is not None:
            return GraphReadResult("unavailable", cause="history_index_unavailable")
        picked = values[: self._budget.rows]
        if cap is not None and candidate_count > cap:
            bound: ReadBound = "anchors" if cap == self._budget.anchors else "candidates"
            return GraphReadResult("partial", picked, GraphStop(operation, bound))
        if len(values) > self._budget.rows:
            return GraphReadResult("partial", picked, GraphStop(operation, "rows"))
        return GraphReadResult("ok", picked)

    async def open_rows(
        self,
        graph_ids: tuple[str, ...],
        *,
        projection: ReadProjection = "content",
    ) -> GraphReadResult[GraphRow]:
        cap = min(self._budget.anchors, self._budget.candidates)
        picked = []
        for key in dict.fromkeys(graph_ids[:cap]):
            if (version := self._eligible(key)) is None:
                continue
            row = version.row
            if row.edge is not None and not all(
                self._eligible(end) is not None for end in (row.edge.source, row.edge.target)
            ):
                continue
            removed = row.state == "hidden" or (self._unit, key) in self._revocations
            if projection == "content" and removed:
                return GraphReadResult(
                    "unavailable", (replace(row, image=None),), cause="revoked_content"
                )
            if projection == "structure":
                picked.append(replace(row, image=None))
            elif not row.deleted_source:
                picked.append(row)
        return self._result(tuple(picked), "open", cap=cap, candidate_count=len(graph_ids))

    async def resolve_rows(
        self,
        graph_ids: tuple[str, ...],
        *,
        retain_inactive_anchor: bool = True,
    ) -> GraphReadResult[GraphRow]:
        cap = min(self._budget.anchors, self._budget.candidates)
        picked: dict[str, GraphRow] = {}
        reaches = {
            version.row.replaces: version.row.graph_id
            for version in self._versions.values()
            if version.row.replaces is not None
        }
        cut = False
        for key in dict.fromkeys(graph_ids[:cap]):
            root = self._eligible(key)
            if root is None:
                continue
            row = root.row
            for hop in range(self._budget.revision_hops + 1):
                successor_id = reaches.get(row.graph_id)
                successor = self._eligible(successor_id) if successor_id else None
                if successor is None:
                    break
                if hop == self._budget.revision_hops:
                    cut = True
                    break
                row = successor.row
            if row.state not in {"retired", "ended", "superseded", "merged", "tombstoned"} or (
                retain_inactive_anchor and row.graph_id == key and row.state in {"ended", "retired"}
            ):
                picked[row.graph_id] = replace(row, image=None)
        if cut:
            return GraphReadResult("partial", tuple(picked.values())[: self._budget.rows],
                                   GraphStop("revisions", "revision_hops"))
        return self._result(
            tuple(picked.values()),
            "revisions",
            cap=cap,
            candidate_count=len(graph_ids),
        )

    async def edges(
        self,
        endpoints: tuple[str, ...],
        types: tuple[EdgeType, ...] = (),
    ) -> GraphReadResult[GraphRow]:
        cap = min(self._budget.anchors, self._budget.edges)
        keys = set(endpoints[:cap])
        linked = []
        for key, version in sorted(self._versions.items()):
            edge = version.row.edge
            if (
                edge is not None
                and (not types or edge.type in types)
                and keys
                & {
                    edge.source,
                    edge.target,
                }
            ):
                linked.append(key)
        result = await self.open_rows(tuple(linked[:cap]))
        if result.status == "ok" and (len(linked) > cap or len(endpoints) > cap):
            return GraphReadResult("partial", result.values, GraphStop("edges", "edges"))
        return result

    async def lexical(self, query: str) -> GraphReadResult[GraphRow]:
        def score(candidate: FakeGraphVersion) -> float:
            return _similarity(candidate.text, query)

        return self._ranked("lexical", score, lambda version: score(version) >= 0.3)

    async def vector(self, embedding: list[float], model: str) -> GraphReadResult[GraphRow]:
        def score(candidate: FakeGraphVersion) -> float:
            return _cosine(candidate.embedding, embedding)

        return self._ranked("vector", score, lambda row: row.embedding_model == model)

    def _ranked(self, operation, score, matches):
        if not self._search or self._time.system_at is not None:
            cause = (
                "history_search_index_unavailable"
                if self._time.system_at is not None
                else "search_index_unavailable"
            )
            return GraphReadResult("unavailable", cause=cause)
        scoped = tuple(
            v
            for v in self._versions.values()
            if not (
                (v.row.exposure == "operator" and self._authority == "audience")
                or (
                    self._time.event_ceiling is not None
                    and v.row.event_time is not None
                    and v.row.event_time > self._time.event_ceiling
                )
            )
        )
        cap = self._budget.candidates
        if operation == "lexical":
            cap = LEXICAL_SCOPE_ROWS
            candidates = sorted((v for v in scoped if v.text), key=_lexical_event_order)
            if len(candidates) > cap and self._room is None:
                return GraphReadResult("unavailable", cause="lexical_all_rooms_index_unavailable")
            examined = sorted(candidates[:cap], key=lambda v: (-score(v), v.row.graph_id))
        else:
            candidates = sorted(
                (v for v in scoped if matches(v)),
                key=lambda v: (-score(v), v.row.graph_id),
            )
            examined = candidates
            if len(candidates) <= EXACT_VECTOR_SCOPE_ROWS:
                cap = EXACT_VECTOR_SCOPE_ROWS
        rows = tuple(
            replace(version.row, image=None)
            for version in examined[:cap]
            if matches(version)
            and self._eligible(version.row.graph_id) is not None
            and not version.row.deleted_source
        )
        if operation == "vector":
            values = rows[:self._budget.rows]
            if len(candidates) > cap and len(values) < self._budget.rows:
                return GraphReadResult("partial", values, GraphStop("vector", "candidates"))
            return GraphReadResult("ok", values)
        values = rows[:self._budget.rows]
        if len(candidates) > cap:
            return GraphReadResult("partial", values, GraphStop("lexical", "breadth"))
        return GraphReadResult("ok", values)

    async def message_keys(self, ids: tuple[int, ...]) -> GraphReadResult[MessageGraphKey]:
        allowed = set(ids[: self._budget.anchors])
        keys = tuple(
            MessageGraphKey(native, key)
            for key, version in self._versions.items()
            if version.row.source == "messages"
            and version.row.image is not None
            and isinstance(native := version.row.image.get("id"), int)
            and native in allowed
            and self._eligible(key) is not None
        )
        return self._result(keys, "range", cap=self._budget.anchors, candidate_count=len(ids))

    async def entity_keys(
        self,
        pointers: tuple[tuple[PointerKind, str], ...],
    ) -> GraphReadResult[EntityGraphKey]:
        allowed = set(pointers[: self._budget.anchors])
        keys = []
        for key, version in self._versions.items():
            row = version.row
            if row.source != "entity" or row.state != "admitted" or row.image is None:
                continue
            pointer = row.image.get("pointer_kind"), row.image.get("pointer_ref")
            if pointer in allowed and self._eligible(key) is not None:
                keys.append(EntityGraphKey(*pointer, key))
        return self._result(
            tuple(keys), "range", cap=self._budget.anchors, candidate_count=len(pointers)
        )

    async def later_items(self, claim: str, until: datetime) -> GraphReadResult[GraphRow]:
        root = self._eligible(claim)
        if root is None:
            return self._result((), "range")
        start = root.row.asserted_at or root.row.event_time
        if start is None:
            return GraphReadResult("unavailable", cause="claim_evidence_unavailable")
        known = tuple(v.row for key, v in self._versions.items() if self._eligible(key))
        subjects = {
            r.edge.target
            for r in known
            if r.edge is not None and r.edge.source == claim and r.edge.type == "about"
        }
        identities = {
            r.pointer[1]
            for r in known
            if r.graph_id in subjects and r.pointer is not None and r.pointer[0] == "identity"
        }
        witnessed = {
            r.edge.source
            for r in known
            if r.edge is not None and r.edge.target in subjects and r.edge.type == "about"
        }
        candidates = tuple(
            row
            for row in known
            if row.kind == "item"
            and row.state == "live"
            and (stamp := row.asserted_at or row.event_time)
            and start < stamp <= until
            and (
                row.graph_id in witnessed
                or (
                    row.source == "messages"
                    and row.image is not None
                    and identities.intersection(_identities(row))
                )
            )
        )
        ordered = tuple(
            sorted(
                candidates,
                key=lambda r: (-(r.asserted_at or r.event_time or start).timestamp(), r.graph_id),
            )
        )
        return self._result(ordered, "range")

    async def room_item_count(
        self,
        room: str,
        since: datetime,
        until: datetime,
    ) -> GraphReadResult[int]:
        if room != self._room:
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
        keys = [
            key
            for key, v in self._versions.items()
            if v.row.image is not None
            and v.row.image.get("origin_room") == room
            and v.row.kind == "item"
            and v.row.event_time is not None
            and since < v.row.event_time <= min(until, self._time.event_ceiling or until)
        ]
        cap = self._budget.candidates
        count = sum(self._eligible(key) is not None for key in keys[:cap])
        if len(keys) > cap:
            return GraphReadResult("partial", (count,), GraphStop("range", "candidates"))
        return self._result((count,), "range")


def _identities(row: GraphRow) -> tuple[str, ...]:
    identities = (row.image or {}).get("identities")
    if not isinstance(identities, (tuple, list)):
        return ()
    return tuple(person for person in identities if isinstance(person, str))


def _lexical_event_order(version: FakeGraphVersion) -> tuple[bool, float, str]:
    row = version.row
    at = row.event_time or row.asserted_at
    return (
        at is not None,
        -at.timestamp() if at is not None else 0,
        row.graph_id,
    )


def _similarity(left: str, right: str) -> float:
    def trigrams(text: str) -> set[str]:
        return {
            word[i : i + 3]
            for token in text.casefold().split()
            if token
            for word in ("  " + token + " ",)
            for i in range(len(word) - 2)
        }

    a, b = trigrams(left), trigrams(right)
    return len(a & b) / len(a | b) if a or b else 0.0


def _cosine(left: tuple[float, ...], right: list[float]) -> float:
    scale = sqrt(sum(x * x for x in left) * sum(x * x for x in right))
    return sum(x * y for x, y in zip(left, right, strict=True)) / scale if scale else -1.0
