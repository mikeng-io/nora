"""Rebuild the searchable projection from a unit's stored graph rows."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH_PLANES
from nora.infra.sql.schema import METADATA
from nora.memory.domain.registration import SEARCHABLE_SOURCES


def _projection(name: str, fields: tuple[str, ...]) -> str:
    table = METADATA.tables[name]
    identity = "graph_id" if "graph_id" in table.c else "id"
    columns = ", ".join(f"'{field}'" for field in fields)
    return (
        f"SELECT p.graph_id, p.unit, p.text, {', '.join(f'p.{k}' for k in GRAPH_SEARCH_PLANES)} "  # noqa: S608
        f"FROM {name} AS source CROSS JOIN LATERAL nora_graph_search_project("
        f"source.unit, source.{identity}, '{name}', to_jsonb(source), ARRAY[{columns}]) p "
        f"WHERE source.unit = :unit AND source.{identity} IS NOT NULL"
    )


def _projection_sql() -> str:
    return " UNION ALL ".join(
        _projection(name, fields) for name, fields in SEARCHABLE_SOURCES.items()
    )


async def projected_graph_search_rows(
    conn: AsyncConnection, unit: str,
) -> tuple[tuple[object, ...], ...]:
    """The scoped text and planes a rebuild would write before any worker state."""
    rows = await conn.execute(sa.text(
        f"SELECT * FROM ({_projection_sql()}) AS source "  # noqa: S608
        "WHERE text IS NOT NULL ORDER BY unit, graph_id"
    ), {"unit": unit})
    return tuple(tuple(r) for r in rows)


async def rebuild_graph_search(conn: AsyncConnection, unit: str) -> None:
    """Reconcile a sandbox unit without blocking writes to whole source tables."""
    paths = [
        f"SELECT {key} AS graph_id, '{name}' AS table_name FROM {name} WHERE unit = :unit"  # noqa: S608
        for name in SEARCHABLE_SOURCES
        for key in ("graph_id" if "graph_id" in METADATA.tables[name].c else "id",)
    ]
    paths.append(
        "SELECT s.graph_id, coalesce(s.table_name, r.table_name) "
        "FROM graph_search s JOIN registry r ON (s.graph_id, s.unit) = (r.id, r.unit) "
        "WHERE s.unit = :unit"
    )
    statement = sa.text(
        "SELECT nora_graph_search_refresh(:unit, graph_id, table_name) "  # noqa: S608
        f"FROM ({' UNION '.join(paths)}) keys WHERE graph_id IS NOT NULL "
        "ORDER BY graph_id, table_name"
    )
    await conn.execute(statement, {"unit": unit})
