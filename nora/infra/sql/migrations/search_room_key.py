"""Maintain and prepare the stored room projection for both search indexes."""

import asyncio
import time

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

ROOM_KEY_GUARD = "ck_graph_search_lineage_room"
ROOM_KEY_PREDICATE = "lineage_room IS NOT NULL AND lineage_room = nora_graph_lineage_room(lineage)"
ROOM_KEY_AVAILABLE = sa.text("""
    SELECT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = to_regclass('graph_search') AND attname = 'lineage_room'
          AND NOT attisdropped
    )
""")
ROOM_KEY_MISSING = sa.text("SELECT EXISTS (SELECT 1 FROM graph_search WHERE lineage_room IS NULL)")

LINEAGE_ROOM_FUNCTION = """
    CREATE OR REPLACE FUNCTION nora_graph_lineage_room(lineage jsonb)
    RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
        SELECT CASE
            WHEN CASE WHEN jsonb_typeof(entry) = 'array'
                      THEN jsonb_array_length(entry) = 3 ELSE false END
              AND entry->0 = '"message"'::jsonb
              AND jsonb_typeof(entry->1) IN ('null', 'string')
              AND jsonb_typeof(entry->2) = 'string'
            THEN entry->>2
            ELSE ''
        END
        FROM (SELECT coalesce(lineage->'row'->0, lineage->0) AS entry) head
    $$
"""

VECTOR_ROOM_INDEX = "idx_graph_search_vector_room_key"
VECTOR_TIME_INDEX = "idx_graph_search_vector_room_time"
LEXICAL_ROOM_INDEX = "idx_graph_search_lexical_room_key"
LEXICAL_TIME_INDEX = "idx_graph_search_lexical_room_time"
_VECTOR_TIME_DDL = """
    CREATE INDEX CONCURRENTLY idx_graph_search_vector_room_time ON graph_search
        (unit, embedding_model, lineage_room, (coalesce(occurred_at, asserted_at)) DESC, graph_id)
        INCLUDE (occurred_at, asserted_at) WHERE embedding IS NOT NULL
"""
_LEXICAL_TIME_DDL = """
    CREATE INDEX CONCURRENTLY idx_graph_search_lexical_room_time ON graph_search
        (unit, lineage_room, (coalesce(occurred_at, asserted_at)) DESC, graph_id)
        INCLUDE (occurred_at, asserted_at) WHERE table_name IS NOT NULL
"""
_REPLACEMENT_INDEXES = {
    VECTOR_ROOM_INDEX: """
        CREATE INDEX CONCURRENTLY idx_graph_search_vector_room_key ON graph_search
            (unit, embedding_model, lineage_room, graph_id) WHERE embedding IS NOT NULL
    """,
    LEXICAL_ROOM_INDEX: """
        CREATE INDEX CONCURRENTLY idx_graph_search_lexical_room_key ON graph_search
            (unit, lineage_room, exposure, origin_room, occurred_at, graph_id)
            WHERE table_name IS NOT NULL
    """,
}
_OLD_INDEXES = {
    "idx_graph_search_lineage_room": """
        CREATE INDEX CONCURRENTLY idx_graph_search_lineage_room ON graph_search
            (unit, embedding_model, nora_graph_lineage_room(lineage), graph_id)
            WHERE embedding IS NOT NULL
    """,
    "idx_graph_search_lexical_room": """
        CREATE INDEX CONCURRENTLY idx_graph_search_lexical_room ON graph_search
            (unit, nora_graph_lineage_room(lineage), exposure, origin_room, occurred_at, graph_id)
            WHERE table_name IS NOT NULL
    """,
}
_PAGE_ROWS = 256
_RETRY_SECONDS = 120


def install_room_key(conn: sa.Connection) -> bool:
    if conn.scalar(ROOM_KEY_AVAILABLE):
        return False
    conn.exec_driver_sql("SET LOCAL lock_timeout = '750ms'")
    conn.exec_driver_sql(LINEAGE_ROOM_FUNCTION)
    conn.exec_driver_sql("ALTER TABLE graph_search ADD COLUMN lineage_room text")
    conn.exec_driver_sql("""
        CREATE FUNCTION nora_graph_search_room_key() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.lineage_room := nora_graph_lineage_room(NEW.lineage);
            RETURN NEW;
        END
        $$
    """)
    conn.exec_driver_sql("""
        CREATE TRIGGER graph_search_room_key
        BEFORE INSERT OR UPDATE ON graph_search
        FOR EACH ROW EXECUTE FUNCTION nora_graph_search_room_key()
    """)
    conn.exec_driver_sql(
        f"ALTER TABLE graph_search ADD CONSTRAINT {ROOM_KEY_GUARD} "
        f"CHECK ({ROOM_KEY_PREDICATE}) NOT VALID",
    )
    return True


def remove_room_key(conn: sa.Connection) -> None:
    if conn.scalar(ROOM_KEY_AVAILABLE):
        conn.exec_driver_sql("DROP TRIGGER graph_search_room_key ON graph_search")
        conn.exec_driver_sql("DROP FUNCTION nora_graph_search_room_key()")
        conn.exec_driver_sql("ALTER TABLE graph_search DROP COLUMN lineage_room")


async def backfill_room_key(engine: AsyncEngine) -> None:
    """Fill older prepared databases in bounded, retryable batches."""
    after: tuple[str, str] | None = None
    deadline = time.monotonic() + _RETRY_SECONDS
    while True:
        seek = "" if after is None else "AND (graph_id, unit) > (:graph_id, :unit)"
        params = {} if after is None else {"graph_id": after[0], "unit": after[1]}
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
                await conn.exec_driver_sql("SET LOCAL lock_timeout = '750ms'")
                await conn.exec_driver_sql("SET LOCAL statement_timeout = '750ms'")
                last = (await conn.execute(sa.text(f"""
                    WITH page AS MATERIALIZED (
                        SELECT graph_id, unit FROM graph_search WHERE lineage_room IS NULL {seek}
                        ORDER BY graph_id, unit LIMIT :size
                    ), updated AS (
                        UPDATE graph_search AS search SET lineage_room = NULL FROM page
                        WHERE (search.graph_id, search.unit) = (page.graph_id, page.unit)
                          AND search.lineage_room IS NULL
                        RETURNING search.graph_id
                    )
                    SELECT graph_id, unit FROM page ORDER BY graph_id DESC, unit DESC LIMIT 1
                """), {**params, "size": _PAGE_ROWS})).one_or_none()  # noqa: S608 -- fixed keyset
        except sa.exc.DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) not in {"55P03", "57014"} or (
                time.monotonic() >= deadline
            ):
                raise
            await asyncio.sleep(0.25)
            continue
        if last is None:
            return
        after = last.graph_id, last.unit
        deadline = time.monotonic() + _RETRY_SECONDS


def _index_ready(conn: sa.Connection, name: str) -> bool | None:
    ready = conn.scalar(sa.text("""
        SELECT indisvalid AND indisready AND indislive FROM pg_index
        WHERE indrelid = 'graph_search'::regclass AND indexrelid = to_regclass(:name)
    """), {"name": name})
    return None if ready is None else bool(ready)


def lexical_time_index_ready(conn: sa.Connection) -> bool:
    return (
        _index_ready(conn, LEXICAL_TIME_INDEX) is True
        and _index_ready(conn, LEXICAL_ROOM_INDEX) is None
    )


def vector_time_index_ready(conn: sa.Connection) -> bool:
    return (
        _index_ready(conn, VECTOR_TIME_INDEX) is True
        and _index_ready(conn, VECTOR_ROOM_INDEX) is None
    )


def room_indexes_ready(conn: sa.Connection) -> bool:
    return (
        (_index_ready(conn, VECTOR_ROOM_INDEX) is True or vector_time_index_ready(conn))
        and (_index_ready(conn, LEXICAL_ROOM_INDEX) is True or lexical_time_index_ready(conn))
        and all(_index_ready(conn, name) is None for name in _OLD_INDEXES)
    )


def replace_room_indexes(
    conn: sa.Connection, *, restore_old: bool = False, lexical_time: bool = False,
    vector_time: bool = False,
) -> None:
    """Build and validate replacements on an autocommit migration connection."""
    stored_indexes = _REPLACEMENT_INDEXES | {
        LEXICAL_TIME_INDEX: _LEXICAL_TIME_DDL, VECTOR_TIME_INDEX: _VECTOR_TIME_DDL,
    }
    lexical = LEXICAL_TIME_INDEX if lexical_time else LEXICAL_ROOM_INDEX
    vector = VECTOR_TIME_INDEX if vector_time else VECTOR_ROOM_INDEX
    room_indexes = {key: stored_indexes[key] for key in (vector, lexical)}
    create = _OLD_INDEXES if restore_old else room_indexes
    known = _OLD_INDEXES.keys() | stored_indexes.keys()
    saved_worker_count = conn.scalar(sa.text("SHOW max_parallel_maintenance_workers"))
    saved_timeout = conn.scalar(sa.text("SHOW lock_timeout"))
    conn.exec_driver_sql("SET max_parallel_maintenance_workers = 0")
    conn.exec_driver_sql("SET lock_timeout = '750ms'")
    try:
        quote = conn.dialect.identifier_preparer.quote
        for name, ddl in create.items():
            if _index_ready(conn, name) is False:
                conn.exec_driver_sql(f"DROP INDEX CONCURRENTLY {quote(name)}")
            if _index_ready(conn, name) is not True:
                conn.exec_driver_sql(ddl)
            if _index_ready(conn, name) is not True:
                raise RuntimeError(f"search room index is invalid: {name}")
        for name in sorted(known - create.keys()):
            conn.exec_driver_sql(f"DROP INDEX CONCURRENTLY IF EXISTS {quote(name)}")
        if restore_old:
            conn.exec_driver_sql("""
                CREATE STATISTICS IF NOT EXISTS stat_graph_search_lineage_room
                ON (nora_graph_lineage_room(lineage)) FROM graph_search
            """)
        else:
            conn.exec_driver_sql("DROP STATISTICS IF EXISTS stat_graph_search_lineage_room")
    finally:
        conn.execute(
            sa.text("SELECT set_config('max_parallel_maintenance_workers', :saved, false)"),
            {"saved": saved_worker_count},
        )
        conn.execute(sa.text("SELECT set_config('lock_timeout', :saved, false)"),
                     {"saved": saved_timeout})
