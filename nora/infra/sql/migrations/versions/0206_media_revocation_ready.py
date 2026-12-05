"""Activate unit-scoped attachment reads only after live keys are prepared."""

import sqlalchemy as sa
from alembic import op

revision = "0206_media_revocation_ready"
down_revision = "0205_media_revocation_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    missing = conn.scalar(sa.text("""
        SELECT EXISTS (
            SELECT unit, sha256, owner_kind, owner_id FROM graph_media_revocation_candidates
            EXCEPT SELECT unit, sha256, owner_kind, owner_id FROM graph_media_revocation
        )
    """))
    if missing:
        raise RuntimeError(
            "media revocation preparation is incomplete. "
            "Run python -m nora.infra.sql.graph_query_prepare --reader-indexes before startup."
        )


def downgrade() -> None:
    pass
