"""Require synchronized search planes at graph query cutover."""

import sqlalchemy as sa
from alembic import op

revision = "0190_search_scope_ready"
down_revision = "0189_search_scope_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    missing = op.get_bind().scalar(sa.text(
        "SELECT count(*) FROM graph_search WHERE table_name IS NULL"
    ))
    if missing:
        raise RuntimeError(
            f"graph search preparation incomplete: {missing} old projections. "
            "Run python -m nora.infra.sql.graph_query_prepare before startup."
        )


def downgrade() -> None:
    """The preceding revision keeps the search planes and revocation guards."""
