"""Seek the vector search window through the room-key index."""

from alembic import op

from nora.infra.sql.migrations.search_room_key import (
    replace_room_indexes,
    vector_time_index_ready,
)

revision = "0208_search_vector_time"
down_revision = "0207_search_lexical_time"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not vector_time_index_ready(op.get_bind()):
        with op.get_context().autocommit_block():
            replace_room_indexes(op.get_bind(), lexical_time=True, vector_time=True)
    if not vector_time_index_ready(op.get_bind()):
        raise RuntimeError("the vector room and time index is unavailable")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        replace_room_indexes(op.get_bind(), lexical_time=True)
