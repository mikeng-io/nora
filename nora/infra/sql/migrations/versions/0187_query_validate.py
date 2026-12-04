"""Validate the online graph access expansion and route backfill."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "0187_query_validate"
down_revision = "0186_query_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    names = import_module("nora.infra.sql.migrations.versions.0186_query_access").INDEX_NAMES
    conn = op.get_bind()
    invalid = conn.scalar(sa.text("""
        SELECT count(*) FROM unnest(CAST(:names AS text[])) AS n(name)
          LEFT JOIN pg_index i ON i.indexrelid = to_regclass(n.name)
         WHERE i.indisvalid IS DISTINCT FROM TRUE OR i.indisready IS DISTINCT FROM TRUE
    """), {"names": list(names)})
    missing = conn.scalar(sa.text("SELECT count(*) FROM registry WHERE table_name IS NULL"))
    if missing or invalid:
        raise RuntimeError(
            f"graph query preparation incomplete: {missing} missing routes, {invalid} invalid "
            "indexes. Run python -m nora.infra.sql.graph_query_prepare before startup."
        )


def downgrade() -> None:
    """The preceding revision keeps the nullable routes and indexes."""
