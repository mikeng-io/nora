"""Index a message-room requirement from the existing graph search lineage."""

import sqlalchemy as sa
from alembic import op

revision = "0199_search_lineage_room"
down_revision = "0198_aggregate_revocations_ready"
branch_labels = None
depends_on = None

INDEX = "idx_graph_search_lineage_room"


def index_ready() -> bool | None:
    ready = op.get_bind().scalar(sa.text("""
        SELECT indisvalid AND indisready FROM pg_index
        WHERE indexrelid = to_regclass(:name)
    """), {"name": INDEX})
    return None if ready is None else bool(ready)


def upgrade() -> None:
    # Index only a well-formed first entry from the row section. Unknown,
    # malformed, and more complex requirements still reach full admission.
    op.execute("""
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
    """)
    # The partial index's expression statistics are unavailable to general
    # selectivity estimates. Collect the room distribution on the table so
    # the planner can distinguish a dense scope from a rare room.
    op.execute("""
        CREATE STATISTICS IF NOT EXISTS stat_graph_search_lineage_room
        ON (nora_graph_lineage_room(lineage)) FROM graph_search
    """)
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            ready = index_ready()
            if ready is False:
                op.drop_index(INDEX, postgresql_concurrently=True)
            if ready is not True:
                op.create_index(
                    INDEX, "graph_search",
                    ("unit", "embedding_model", sa.text("nora_graph_lineage_room(lineage)"),
                     "graph_id"),
                    postgresql_where=sa.text("embedding IS NOT NULL"),
                    postgresql_concurrently=True,
                )
            if index_ready() is not True:
                raise RuntimeError("the search lineage room index is invalid")
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            op.drop_index(INDEX, postgresql_concurrently=True, if_exists=True)
        finally:
            op.execute("RESET lock_timeout")
    op.execute("DROP STATISTICS stat_graph_search_lineage_room")
    op.execute("DROP FUNCTION nora_graph_lineage_room(jsonb)")
