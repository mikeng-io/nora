"""Build the lexical room range index without holding off writers."""

import sqlalchemy as sa
from alembic import op

from nora.infra.sql.migrations.search_room_key import ROOM_KEY_AVAILABLE

revision = "0203_search_lexical_room"
down_revision = "0202_search_short_vector_ready"
branch_labels = None
depends_on = None

INDEX = "idx_graph_search_lexical_room"


def index_ready() -> bool | None:
    ready = op.get_bind().scalar(sa.text("""
        SELECT indisvalid AND indisready FROM pg_index
        WHERE indexrelid = to_regclass(:name)
    """), {"name": INDEX})
    return None if ready is None else bool(ready)


def upgrade() -> None:
    if op.get_bind().scalar(ROOM_KEY_AVAILABLE):
        return
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            ready = index_ready()
            if ready is False:
                op.drop_index(INDEX, postgresql_concurrently=True)
            if ready is not True:
                op.create_index(
                    INDEX, "graph_search", (
                        "unit", sa.text("nora_graph_lineage_room(lineage)"),
                        "exposure", "origin_room", "occurred_at", "graph_id",
                    ), postgresql_where=sa.text("table_name IS NOT NULL"),
                    postgresql_concurrently=True,
                )
            if index_ready() is not True:
                raise RuntimeError("the lexical room range index is invalid")
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            op.drop_index(INDEX, postgresql_concurrently=True, if_exists=True)
        finally:
            op.execute("RESET lock_timeout")
