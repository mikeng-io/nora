"""Route inserts from compatible writers before the reader cutover."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "0187_query_validate"
down_revision = "0186_query_access"
branch_labels = None
depends_on = None

_KINDS = ("claim", "edge", "entity", "intention")
_AGGREGATES = (
    "presence_stays", "presence_trips", "presence_derived_places", "presence_occupancy",
    "presence_place_rhythm", "presence_corridors", "rollup_colocation", "rollup_outing",
    "rollup_response", "rollup_tie", "rollup_daybook", "presence_places",
    "platform_object_state", "claim_support", "intention_verdict", "lesson_tally",
)


def upgrade() -> None:
    access = import_module("nora.infra.sql.migrations.versions.0186_query_access")
    sources = (
        *((table, table, "id") for table in _KINDS),
        *((table, "aggregate" if table in _AGGREGATES else "item", "graph_id")
          for table in access._GRAPH_SOURCES),
    )
    probes = " UNION ALL ".join(
        f"SELECT '{table}' AS route WHERE NEW.kind = '{kind}' AND EXISTS "  # noqa: S608
        f"(SELECT FROM {table} WHERE unit = NEW.unit AND {key} = NEW.id)"
        for table, kind, key in sources
    )
    op.execute("SET LOCAL lock_timeout = '750ms'")
    # The old registry insert precedes the source write in the same transaction.
    op.execute(f"""  # noqa: S608 -- probes are generated only from the frozen migration catalog
        CREATE FUNCTION nora_graph_route_compatible_insert() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            candidates text[];
            history_setting text;
        BEGIN
            IF NOT EXISTS (SELECT FROM registry WHERE id = NEW.id AND unit = NEW.unit
                           AND table_name IS NULL) THEN
                RETURN NULL;
            END IF;
            SELECT array_agg(route) INTO candidates FROM ({probes}) possible;
            IF cardinality(candidates) = 1 THEN
                history_setting := current_setting('nora.row_history', true);
                PERFORM set_config('nora.row_history', 'off', true);
                UPDATE registry SET table_name = candidates[1]
                    WHERE id = NEW.id AND unit = NEW.unit AND table_name IS NULL;
                PERFORM set_config('nora.row_history', coalesce(history_setting, ''), true);
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER graph_route_compatible_insert AFTER INSERT ON registry
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.table_name IS NULL)
            EXECUTE FUNCTION nora_graph_route_compatible_insert()
    """)


def validate() -> None:
    names = import_module("nora.infra.sql.migrations.versions.0186_query_access").INDEX_NAMES
    conn = op.get_bind()
    invalid = conn.scalar(sa.text("""
        SELECT count(*) FROM unnest(CAST(:names AS text[])) AS n(name)
          LEFT JOIN pg_index i ON i.indexrelid = to_regclass(n.name)
         WHERE i.indisvalid IS DISTINCT FROM TRUE OR i.indisready IS DISTINCT FROM TRUE
    """), {"names": list(names)})
    missing = conn.scalar(sa.text("SELECT count(*) FROM registry WHERE table_name IS NULL"))
    if missing or invalid:
        raise RuntimeError(
            f"graph query preparation incomplete: {missing} missing routes, {invalid} invalid "
            "indexes. Run python -m nora.infra.sql.graph_query_prepare before startup."
        )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("DROP TRIGGER graph_route_compatible_insert ON registry")
    op.execute("DROP FUNCTION nora_graph_route_compatible_insert()")
