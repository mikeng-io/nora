"""The rows of a finished reflection replay, read back through the graph reader for the scorer.

The ids are the unit's inferred rows (`replay_row_ids`). Each is opened by id under operator
authority, which applies revocation, so a forgotten row never leaves. The outside-lineage probe
asks the same reader, as a room the cited rows' scope does not reach, whether it can see a claim.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from itertools import islice
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora import memory as memory_area
from nora.agent.lineage import LineagePolicy, visible_sections
from nora.domain.graph_registration import InputScope, inherited_scope
from nora.domain.lineage import ROW, Lineage
from nora.memory import (
    GraphReadBudget,
    GraphReadTime,
    GraphRow,
    ReadingRoom,
    RetrievalUnavailableError,
)
from nora.subject.reflection_sandbox import replay_row_ids

CHUNK = 100
_LIVE = frozenset({"live", "admitted"})
_BUDGET = GraphReadBudget(CHUNK, CHUNK, 1, 10 * CHUNK, CHUNK, 300)


class RowsUnavailableError(RuntimeError):
    """A read of the replay's rows failed; the export is refused, never partial."""


def _chunks(ids: Iterable[str]) -> Iterable[tuple[str, ...]]:
    iterator = iter(sorted(set(ids)))
    while chunk := tuple(islice(iterator, CHUNK)):
        yield chunk


async def _open(session: Any, ids: Iterable[str]) -> dict[str, GraphRow]:
    """The rows by id; a revoked row is withheld, and any other unavailable read refuses."""
    opened: dict[str, GraphRow] = {}
    for chunk in _chunks(ids):
        result = await session.open_rows(chunk)
        if result.status != "ok" and result.cause != "revoked_content":
            raise RowsUnavailableError(f"{result.status}: {result.cause or result.stop}")
        opened |= {row.graph_id: row for row in result.values if not row.revoked}
    return opened


def _image(row: GraphRow) -> Mapping[str, Any]:
    return row.image or {}


def _evidence(row: GraphRow) -> dict[str, Any]:
    image = _image(row)
    return {"t": "evidence", "id": row.graph_id, "kind": row.kind, "live": row.state in _LIVE,
            "event_time": row.event_time.isoformat() if row.event_time else None,
            "exposure": image.get("exposure", "operator"),
            "excluded": list(image.get("excluded_identities") or ()),
            "lineage": image.get("lineage") or {}}


def _expected(cited: Sequence[GraphRow]) -> InputScope:
    return inherited_scope(
        (InputScope(tuple(_image(r).get("excluded_identities") or ()),
                    _image(r).get("exposure", "operator"),
                    Lineage.from_json(_image(r).get("lineage"))) for r in cited),
        build_lineage=Lineage(), minimum="external")


async def _probe(
    graph: Any, lineage: LineagePolicy, claim: GraphRow, expected: InputScope, at: datetime,
) -> str:
    """found if the reader shows the claim to a room its cites' scope does not reach."""
    origin = claim.origin_room
    for room in (r for r in lineage.rooms if r.unit == claim.unit):
        target = lineage.render_room(platform=room.platform, conversation_id=room.primary_id)
        scope = visible_sections(expected.lineage, (ROW,), target, origin=origin,
                                 exclude_persons=expected.excluded_identities)
        if scope[ROW]:
            continue
        try:
            async with graph.open_audience(
                ReadingRoom(room.platform, room.primary_id), frozenset(),
                GraphReadTime(clock=at), _BUDGET,
            ) as session:
                result = await session.open_rows((claim.graph_id,))
        except RetrievalUnavailableError:
            return "unavailable"
        if result.status == "ok" and any(r.graph_id == claim.graph_id for r in result.values):
            return "found"
        if result.status != "ok" and result.cause != "revoked_content":
            return "unavailable"
    return "not_found"


async def export_rows(
    engine: AsyncEngine, unit: str, graph: Any, lineage: LineagePolicy, *, at: datetime,
    shown: Mapping[str, Sequence[str] | None],
) -> list[dict[str, Any]]:
    """The replay's claims, entities and the rows they cite, as the scorer's export lines.

    `shown` is each wake's recorded set of shown ids; a pass with none stays unrecorded."""
    ids = await replay_row_ids(engine, unit)
    lineage = replace(lineage, mode="on")
    async with graph.open_operator(unit, GraphReadTime(clock=at), _BUDGET) as session:
        claims = await _open(session, ids["claim"])
        entities = await _open(session, ids["entity"])
        edges = await _open(session, ids["edge"])
        cites: dict[str, list[str]] = {claim: [] for claim in claims}
        for row in edges.values():
            if row.edge and row.edge.type == "cites" and row.edge.source in claims:
                cites[row.edge.source].append(row.edge.target)
        cited = await _open(session, {t for targets in cites.values() for t in targets})
    lines: list[dict[str, Any]] = [{"t": "rows", "unit": unit}]
    lines += [_evidence(row) for row in cited.values()]
    for entity in entities.values():
        image = _image(entity)
        lines.append({"t": "entity", "id": entity.graph_id,
                      "kind": image.get("source_ref_kind") or "entity",
                      "names": [image["name"], *(image.get("aliases") or ())],
                      "live": entity.state == "admitted", "merged": entity.state == "merged"})
    for claim in claims.values():
        image = _image(claim)
        found = [cited[c] for c in cites[claim.graph_id] if c in cited]
        probe = ("unavailable" if len(found) != len(cites[claim.graph_id]) or not found
                 else await _probe(graph, lineage, claim, _expected(found), at))
        text = image.get("content")
        lines.append({
            "t": "claim", "id": claim.graph_id, "pass": image.get("pass"), "part": image["part"],
            "reasoning": image.get("reasoning"),
            "text": text if isinstance(text, str) else str(text),
            "cites": sorted(cites[claim.graph_id]), "unit": unit, "exposure": image["exposure"],
            "excluded": list(image.get("excluded_identities") or ()),
            "lineage": image.get("lineage") or {}, "persons": list(image.get("identities") or ()),
            "live": claim.state == "live", "probe": probe})
    for pass_id in sorted({_image(c).get("pass") for c in claims.values()} - {None}):
        ids = shown.get(pass_id)
        lines.append({"t": "shown", "pass": pass_id, "ids": None if ids is None else list(ids)})
    return lines


def reader(engine: AsyncEngine, access: Any, lineage: LineagePolicy) -> Any:
    """The graph query engine the export reads through: the area's own composition."""
    return memory_area.wire.graph_query_engine(engine, access, lineage)
