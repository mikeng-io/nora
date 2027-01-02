"""In-memory peer of the member-authority read: the same clearance over fake rows."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from nora.memory import (
    REVISIONS_FOLLOWED,
    REVISIONS_UNREAD,
    DeedAccount,
    EdgeType,
    GraphReadBudget,
    GraphReadResult,
    GraphRow,
    GraphStop,
    MemberScope,
    ReadProjection,
    may_leave,
    on_a_page,
    room_refs,
    told_as_account,
)


class FakeMemberRead:
    """One viewer's member read over a fixed set of rows, judged by their clearance."""

    def __init__(
        self, scope: MemberScope, snapshot: Any, rows: tuple[GraphRow, ...],
        revoked: frozenset[str], budget: GraphReadBudget, zone: ZoneInfo,
    ) -> None:
        self.scope = scope
        self.snapshot = snapshot
        self.zone = zone
        self._rows = {row.graph_id: row for row in rows}
        self._revoked = revoked
        self._budget = budget
        self.closed = False

    def _admitted(self, key: str, *, account: bool = False) -> GraphRow | None:
        row = self._rows.get(key)
        if row is None or row.state == "hidden" or key in self._revoked:
            return None
        image, clearance = _image(row), self.scope.clearance
        held = told_as_account(row.source, image) if account and row.source == "graph_deed" else (
            on_a_page(row.source, image, viewer_ids=self.scope.viewer_ids, private=clearance.here)
            and (not self.scope.outside or may_leave(row.source, image)))
        return row if held and clearance.permits(
            image.get("lineage"), origin=row.origin_room, source=row.source, record=key) else None

    def _result(self, values: tuple[Any, ...], asked: int) -> GraphReadResult[Any]:
        if self.closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        cap = min(self._budget.anchors, self._budget.candidates)
        if asked > cap or len(values) > self._budget.rows:
            return GraphReadResult("ok", values[: self._budget.rows],
                                   GraphStop("open", "candidates"))
        return GraphReadResult("ok", values)

    async def open_rows(
        self, graph_ids: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[GraphRow]:
        cap = min(self._budget.anchors, self._budget.candidates)
        picked = []
        for key in dict.fromkeys(graph_ids[:cap]):
            row = self._admitted(key)
            if row is None or (row.edge is not None and not all(
                self._admitted(end) for end in (row.edge.source, row.edge.target)
            )):
                continue
            picked.append(_structure(row) if projection == "structure" else row)
        return self._result(tuple(picked), len(graph_ids))

    async def edge_batch(
        self, endpoints: tuple[str, ...], types: tuple[EdgeType, ...] = (),
    ) -> tuple[GraphReadResult[GraphRow], dict[str, GraphRow]]:
        keys = set(endpoints)
        linked = tuple(
            key for key, row in sorted(self._rows.items())
            if row.edge is not None and (not types or row.edge.type in types)
            and keys & {row.edge.source, row.edge.target}
        )
        edges = await self.open_rows(linked, projection="structure")
        ends = {end for row in edges.values if row.edge is not None
                for end in (row.edge.source, row.edge.target)}
        shown = {key: row for key in ends if (row := self._admitted(key)) is not None}
        return edges, shown

    async def anchor_candidates(
        self, room: str | None = None, *, with_event: bool = False,
    ) -> GraphReadResult[GraphRow]:
        if room is not None:
            raise NotImplementedError("no test reads one room's threads from memory")
        # The engine's candidates: open intentions and live situations, judged as read.
        open_rows = tuple(key for key, row in sorted(self._rows.items()) if (
            row.kind == "intention" and row.state == "open") or (
            row.part == "situation" and row.state == "live")
            if not with_event or (row.image or {}).get("event") is not None)
        return await self.open_rows(open_rows)

    async def deed_accounts(
        self, intentions: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[DeedAccount]:
        wanted = set() if self.scope.outside else set(intentions)
        accounts = []
        for key, row in sorted(self._rows.items()):
            image = row.image or {}
            if row.source != "graph_deed" or image.get("intention_id") not in wanted:
                continue
            if self._admitted(key, account=True) is None:
                continue
            content = projection == "content"
            accounts.append(DeedAccount(
                intention=str(image["intention_id"]),
                text=_text(image.get("text")) if content else None,
                outcome=_text(image.get("outcome")) if content else None,
                incomplete=content and image.get("incomplete") is True,
                at=row.event_time or row.asserted_at,
            ))
        return self._result(tuple(accounts), 0)

    async def changed_by(
        self, intentions: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, str]]:
        askers = {}
        for key in dict.fromkeys(() if self.scope.outside else intentions):
            row = self._admitted(key)
            if (row is None or row.kind != "intention" or not row.replaces
                    or (row.image or {}).get("occasion") != "called"):
                continue
            if row.ended_at is not None and row.ended_at > row.asserted_at:
                continue
            called_by = {(o.image or {})["content"]["by"] for o in self._rows.values()
                         if o.source == "nora_pass_output"
                         and (o.image or {}).get("output_kind") == "started"
                         and (o.image or {}).get("pass") == (row.image or {}).get("pass")}
            cited = [self._rows[e.edge.target] for e in self._rows.values()
                     if e.edge is not None and e.edge.type == "cites" and e.edge.source == key
                     and e.edge.target in called_by and e.edge.target in self._rows]
            for said in cited:
                if (person := _text((said.image or {}).get("person_id"))) is not None:
                    askers[key] = person
        return self._result(tuple(askers.items()), 0)

    async def current(
        self, graph_ids: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, GraphRow]]:
        successors = {row.replaces: key for key, row in self._rows.items() if row.replaces}
        pairs, cut = [], False
        for key in dict.fromkeys(graph_ids):
            row = self._admitted(key)
            for _ in range(REVISIONS_FOLLOWED + 1):
                following = successors.get(row.graph_id) if row is not None else None
                if following is None or self._admitted(following) is None:
                    break
                row = self._admitted(following)
            else:
                cut, row = True, None
            if row is not None and row.state != "superseded":
                pairs.append((key, _structure(row)))
        result = self._result(tuple(pairs), len(dict.fromkeys(graph_ids)))
        return replace(result, status="partial", cause=REVISIONS_UNREAD) if cut else result

    async def items_since(
        self, room: str, since: tuple[datetime, ...],
    ) -> GraphReadResult[int | None]:
        if self.closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        refs = self.scope.clearance.rooms.intersection(
            room_refs(self.scope, self.scope.known.get(room, "")))
        if not refs or not since:
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
        times = [
            row.event_time for key, row in self._rows.items()
            if row.kind == "item" and row.origin_room in refs and row.event_time is not None
            and self._admitted(key) is not None
        ]
        return GraphReadResult("ok", tuple(sum(at > start for at in times) for start in since))

    def from_direct_room(self, row: GraphRow) -> bool:
        return row.origin_room in self.scope.clearance.here


def _structure(row: GraphRow) -> GraphRow:
    """What the engine's structure read returns: the row's own fields, never its image."""
    return replace(row, image=None)


def _image(row: GraphRow) -> dict[str, Any]:
    return {**(row.image or {}), "exposure": row.exposure, "origin_room": row.origin_room,
            "part": row.part, "state": row.state, "kind": row.kind}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None
