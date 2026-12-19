"""Rebuild the searchable projection from a unit's stored graph rows."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH_PLANES
from nora.infra.sql.schema import METADATA
from nora.memory.adapters.query_engine_rows import media_reading
from nora.memory.domain.registration import EPISODE_SOURCES, SEARCHABLE_SOURCES


def _media_projection() -> str:
    planes = ", ".join(f"p.{key}" for key in GRAPH_SEARCH_PLANES)
    reading = media_reading(sa.literal_column("item.sha256"), None).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True},
    )
    return (
        "SELECT p.graph_id, p.unit, coalesce(p.text, '') AS text, " + planes +  # noqa: S608
        " FROM media_item AS item "
        "CROSS JOIN LATERAL nora_graph_search_project("
        "item.unit, item.graph_id, 'media_item', "
        f"to_jsonb(item) || {reading}, "
        "ARRAY['title', 'description']) p "
        "WHERE item.unit = :unit AND item.graph_id IS NOT NULL "
        "AND item.state = 'live' "
        "AND EXISTS (SELECT FROM registry WHERE registry.unit = item.unit "
        "AND registry.id = item.graph_id AND registry.state = 'live') "
        "AND NOT nora_media_revoked(item.unit, item.sha256) "
        "AND NOT nora_graph_revoked(item.unit, item.graph_id, 'messages', "
        "item.message_id::text)"
    )


def _projection(name: str, fields: tuple[str, ...]) -> str:
    if name == "media_item":
        return _media_projection()
    table = METADATA.tables[name]
    identity = "graph_id" if "graph_id" in table.c else "id"
    columns = ", ".join(f"'{field}'" for field in fields)
    current = (
        " AND source.build_id = (SELECT id FROM rollup_build WHERE status = 'current')"
        if "build_id" in table.c else ""
    )
    image = (
        f"nora_graph_episode_image('{name}', source.unit, source.graph_id)"
        if name in EPISODE_SOURCES else "to_jsonb(source)"
    )
    if name == "activity_event":
        current = " AND source.event = 'milestone'"
    if name == "nora_act_outcome":
        image = "nora_document_image(source.unit, source.graph_id)"
    return (
        f"SELECT p.graph_id, p.unit, p.text, {', '.join(f'p.{k}' for k in GRAPH_SEARCH_PLANES)} "  # noqa: S608
        f"FROM {name} AS source CROSS JOIN LATERAL nora_graph_search_project("
        f"source.unit, source.{identity}, '{name}', {image}, ARRAY[{columns}]) p "
        f"WHERE source.unit = :unit AND source.{identity} IS NOT NULL{current}"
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
