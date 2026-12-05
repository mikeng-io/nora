"""Validate the room lineage index before activating the hybrid reader."""

from importlib import import_module

from alembic import op

from nora.infra.sql.migrations.search_room_key import ROOM_KEY_AVAILABLE

revision = "0200_search_lineage_ready"
down_revision = "0199_search_lineage_room"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().scalar(ROOM_KEY_AVAILABLE):
        return
    access = import_module("nora.infra.sql.migrations.versions.0199_search_lineage_room")
    if access.index_ready() is not True:
        raise RuntimeError("the search lineage room index is not ready")


def downgrade() -> None:
    """Keep the index available at the online build revision."""
