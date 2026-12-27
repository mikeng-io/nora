"""Let a text search leave out rows of closed rooms from the index alone."""

from __future__ import annotations

from alembic import op

revision = "0227_search_room_written_in"
down_revision = "0226_registry_tables"
branch_labels = None
depends_on = None

_INDEX = "idx_graph_search_lexical_room_time"


def _rebuild(carried: str) -> None:
    op.execute(f"DROP INDEX {_INDEX}")
    op.execute(f"""
        CREATE INDEX {_INDEX} ON graph_search
            (unit, lineage_room, (coalesce(occurred_at, asserted_at)) DESC, graph_id)
            INCLUDE ({carried}) WHERE table_name IS NOT NULL
    """)


def upgrade() -> None:
    _rebuild("occurred_at, asserted_at, origin_room, table_name")


def downgrade() -> None:
    _rebuild("occurred_at, asserted_at")
