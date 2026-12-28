"""The store part: what every writer of the graph does on its connection, in its transaction.

Advisory locks are taken in one order: a person's, the unit's claims (`lock_claim_unit`), a room's
exchanges, the unit's lessons, and, after the rows a write replaces, the unit's deliveries.
`SqlCognitiveGraph` holds the rest: planes and inherited scope, revision base, item pointers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import dependent_claims
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import EDGES, basis_legal

Row = Mapping[str, Any]


async def lock_lessons(conn: AsyncConnection, unit: str) -> None:
    """Let no other write count or change the unit's lessons and learned skills until commit."""
    await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
        sa.func.hashtextextended(f"lesson:unit:{unit}", 0),
    )))


async def register(conn: AsyncConnection, rows: Sequence[Row]) -> None:
    """Give rows that are about to be written their place in the registry, all in one statement."""
    await conn.execute(sa.insert(REGISTRY), [
        {**{name: row[name] for name in ("id", "unit", "kind")}, "table_name": row["kind"]}
        for row in rows
    ])


async def write_edges(
    conn: AsyncConnection, edges: Sequence[Row], kinds: Mapping[str, str],
) -> None:
    """Register and write edges. `kinds` says what the ends are, as far as the caller knows them,
    and each of those is checked. An edge its type does not allow is the caller's fault and
    raises ValueError."""
    for edge in edges:
        type_, source, target = edge["type"], kinds.get(edge["src_id"]), kinds.get(edge["dst_id"])
        if (not basis_legal(type_, edge["basis"])
                or (source is not None and source not in EDGES[type_].source_kinds)
                or (target is not None and target not in EDGES[type_].target_kinds)):
            raise ValueError(f"no {edge['basis']} {type_} edge may join {source} and {target}")
    if edges:
        await register(conn, edges)
        await conn.execute(sa.insert(EDGE), edges)


async def note_dependents(
    conn: AsyncConnection, *, unit: str, base: str, revision: str, room: str | None,
    at: datetime | None,
) -> None:
    """Have what was concluded from `base` weighed again, now that `revision` replaces it."""
    dependents = await dependent_claims(conn, unit, base)
    if dependents:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit, "dependency", base, await written_at(conn, at), "admission",
            room=room, revision_id=revision, dependents=dependents, occurrence=revision,
        ))


async def written_at(conn: AsyncConnection, at: datetime | None) -> datetime:
    """The time a write is at: the one it was given, or its transaction's."""
    return at or (await conn.execute(sa.select(sa.func.now()))).scalar_one()
