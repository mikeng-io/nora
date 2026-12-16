"""Activate readers only after the shared room key and its access paths are ready."""

from alembic import op

from nora.infra.sql.migrations.search_room_key import (
    ROOM_KEY_GUARD,
    ROOM_KEY_MISSING,
    replace_room_indexes,
    room_indexes_ready,
)

revision = "0206_search_room_key_ready"
down_revision = "0205_search_room_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().scalar(ROOM_KEY_MISSING):
        raise RuntimeError("search room-key preparation is incomplete")
    if not room_indexes_ready(op.get_bind()):
        # Empty databases can run the ordinary migration chain directly.
        # Populated online cutovers build replacements during preparation.
        with op.get_context().autocommit_block():
            replace_room_indexes(op.get_bind())
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute(f"ALTER TABLE graph_search VALIDATE CONSTRAINT {ROOM_KEY_GUARD}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        replace_room_indexes(op.get_bind(), restore_old=True)
