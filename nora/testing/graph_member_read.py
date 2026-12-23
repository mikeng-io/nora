"""In-memory peer of the member-authority read: the member rule over fake graph rows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from nora.memory import (
    DeedAccount,
    EdgeType,
    GraphReadBudget,
    GraphReadResult,
    GraphRow,
    GraphStop,
    MemberScope,
    Place,
    ReadProjection,
    deed_account_permits,
    evidence_rooms,
    member_permits,
    place_room,
)


class FakeMemberRead:
    """One viewer's member read over a fixed set of rows, judged by the shared member rule."""

    def __init__(
        self, scope: MemberScope, snapshot: Any, rows: tuple[GraphRow, ...],
        revoked: frozenset[str], budget: GraphReadBudget,
    ) -> None:
        self.scope = scope
        self.snapshot = snapshot
        self._rows = {row.graph_id: row for row in rows}
        self._revoked = revoked
        self._budget = budget
        self.closed = False

    def _places(self, image: Mapping[str, Any]) -> dict[str, Place]:
        refs = evidence_rooms(image.get("origin_room"), image.get("lineage")) or ()
        return {ref: placed for ref in refs if (placed := place_room(self.scope, ref)) is not None}

    def _admitted(self, key: str, *, account: bool = False) -> GraphRow | None:
        row = self._rows.get(key)
        if row is None:
            return None
        image = _image(row)
        removed = row.state == "hidden" or key in self._revoked
        if account and row.source == "graph_deed":
            allowed = deed_account_permits(
                self.scope, image=image, places=self._places(image), removed=removed,
                social_blocked=False,
            )
        else:
            allowed = member_permits(
                self.scope, source=row.source, image=image, places=self._places(image),
                removed=removed, social_blocked=False,
            )
        return row if allowed else None

    def _result(self, values: tuple[Any, ...], asked: int) -> GraphReadResult[Any]:
        if self.closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        cap = min(self._budget.anchors, self._budget.candidates)
        if asked > cap or len(values) > self._budget.rows:
            return GraphReadResult("partial", values[: self._budget.rows],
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
        wanted = set(intentions)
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
        for key in dict.fromkeys(intentions):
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
        pairs = []
        for key in dict.fromkeys(graph_ids):
            row = self._admitted(key)
            for _ in range(self._budget.revision_hops):
                following = successors.get(row.graph_id) if row is not None else None
                if following is None or self._admitted(following) is None:
                    break
                row = self._admitted(following)
            if row is not None and row.state != "superseded":
                pairs.append((key, _structure(row)))
        return self._result(tuple(pairs), len(dict.fromkeys(graph_ids)))

    async def items_since(
        self, room: str, since: tuple[datetime, ...],
    ) -> GraphReadResult[int | None]:
        placed = place_room(self.scope, room)
        if self.closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        shared = placed is not None and placed[1] is None and placed[0] in self.scope.rooms
        if not shared or not since:
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
        times = [
            row.event_time for key, row in self._rows.items()
            if row.kind == "item" and row.origin_room is not None
            and place_room(self.scope, row.origin_room) == placed and row.event_time is not None
            and self._admitted(key) is not None
        ]
        return GraphReadResult("ok", tuple(sum(at > start for at in times) for start in since))

    def from_direct_room(self, row: GraphRow) -> bool:
        placed = place_room(self.scope, row.origin_room or "")
        return placed is not None and placed[1] is not None


def _structure(row: GraphRow) -> GraphRow:
    """What the engine's structure read returns: the row's own fields, never its image."""
    return replace(row, image=None)


def _image(row: GraphRow) -> dict[str, Any]:
    return {**(row.image or {}), "exposure": row.exposure, "origin_room": row.origin_room,
            "part": row.part, "state": row.state, "kind": row.kind}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None
