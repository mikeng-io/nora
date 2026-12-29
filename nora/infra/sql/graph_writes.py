"""The store part: what every writer of the graph does on its connection, in its transaction.

Advisory locks are taken in one order: a person's, the unit's claims (`lock_claim_unit`), a room's
exchanges, the unit's lessons, and, after the rows a write replaces, the unit's deliveries.
`SqlCognitiveGraph` holds the rest: planes and inherited scope, revision base, item pointers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import dependent_claims
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import EDGES, basis_legal

Row = Mapping[str, Any]
#: What is taken anew when an edge is written again. Its ends, type and maker never change.
_RENEWED = ("origin_room", "identities", "exposure", "lineage", "occurred_at", "asserted_at",
            "state")


async def lock_lessons(conn: AsyncConnection, unit: str) -> None:
    """Let no other write count or change the unit's lessons and learned skills until commit."""
    await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
        sa.func.hashtextextended(f"lesson:unit:{unit}", 0),
    )))


async def register(
    conn: AsyncConnection, rows: Sequence[Row], *, at: datetime | None = None,
) -> None:
    """Give rows that are about to be written their place in the registry, all in one statement,
    as of `at` or now. A row that has its place keeps it as it is."""
    since = {} if at is None else {"registered_at": at}
    await conn.execute(insert(REGISTRY).values([
        {"id": row["id"], "unit": row["unit"], "kind": row["kind"], "table_name": row["kind"],
         **since} for row in rows
    ]).on_conflict_do_nothing())


def check_edge(type_: str, basis: str, source: str | None, target: str | None) -> None:
    """Raise ValueError when no such edge may join these kinds; None is an end not known."""
    if (not basis_legal(type_, basis)
            or (source is not None and source not in EDGES[type_].source_kinds)
            or (target is not None and target not in EDGES[type_].target_kinds)):
        raise ValueError(f"no {basis} {type_} edge may join {source} and {target}")


async def write_edges(
    conn: AsyncConnection, edges: Sequence[Row], kinds: Mapping[str, str], *,
    registered_at: datetime | None = None,
) -> None:
    """Register and write edges, all with the same columns; one that is there is renewed where it
    differs. `kinds` says what the ends are, as far as the caller knows them, and each of those is
    checked: an edge its type does not allow is the caller's fault."""
    for edge in edges:
        check_edge(edge["type"], edge["basis"], kinds.get(edge["src_id"]),
                   kinds.get(edge["dst_id"]))
    if not edges:
        return
    await register(conn, edges, at=registered_at)
    statement, e = insert(EDGE).values(edges), EDGE.c
    renewed = [name for name in _RENEWED if name in edges[0]]
    await conn.execute(statement.on_conflict_do_update(
        index_elements=("id", "unit"), set_={name: statement.excluded[name] for name in renewed},
        where=sa.tuple_(*(e[name] for name in renewed)).is_distinct_from(
            sa.tuple_(*(statement.excluded[name] for name in renewed)),
        ),
    ))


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
