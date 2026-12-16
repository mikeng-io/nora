"""Validate the indexed access paths required by the graph reader."""

from importlib import import_module

revision = "0196_query_reader_ready"
down_revision = "0195_due_guess_window"
branch_labels = None
depends_on = None


def upgrade() -> None:
    access = import_module("nora.infra.sql.migrations.versions.0195_due_guess_window")
    if access.index_ready() is not True:
        raise RuntimeError("the due guess window index is not ready for graph reads")


def downgrade() -> None:
    """The online index remains available at the preceding revision."""
