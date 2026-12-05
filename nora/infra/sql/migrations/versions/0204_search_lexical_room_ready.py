"""Require the lexical room range index at activation."""

from importlib import import_module

revision = "0204_search_lexical_room_ready"
down_revision = "0203_search_lexical_room"
branch_labels = None
depends_on = None


def upgrade() -> None:
    access = import_module("nora.infra.sql.migrations.versions.0203_search_lexical_room")
    if access.index_ready() is not True:
        raise RuntimeError("the lexical room range index is not ready")


def downgrade() -> None:
    """Keep the index available at the online build revision."""
