"""Expand older prepared search tables with the shared scalar room key."""

from alembic import op

from nora.infra.sql.migrations.search_room_key import install_room_key, remove_room_key

revision = "0205_search_room_key"
down_revision = "0204_search_lexical_room_ready"
branch_labels = None
depends_on = None


def upgrade() -> None:
    install_room_key(op.get_bind())


def downgrade() -> None:
    remove_room_key(op.get_bind())
