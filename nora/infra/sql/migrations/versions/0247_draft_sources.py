"""Keep what Nora had looked up for a draft's words, for it is asked about again when they go.

A draft made before stays without: what it rests on is not known, so it is not sent.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0247_draft_sources"
down_revision = "0246_document_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The running Nora writes this table: be tried again rather than hold it up.
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.add_column("drafts", sa.Column("sources", pg.JSONB))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.drop_column("drafts", "sources")
