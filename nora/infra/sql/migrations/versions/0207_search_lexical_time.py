"""Activate newest-first lexical scope reads."""

from alembic import op

from nora.infra.sql.migrations.search_room_key import (
    lexical_time_index_ready,
    replace_room_indexes,
)

revision = "0207_search_lexical_time"
down_revision = "0206_search_room_key_ready"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not lexical_time_index_ready(op.get_bind()):
        with op.get_context().autocommit_block():
            replace_room_indexes(op.get_bind(), lexical_time=True)
    if not lexical_time_index_ready(op.get_bind()):
        raise RuntimeError("the newest-first lexical room index is unavailable")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        replace_room_indexes(op.get_bind())
