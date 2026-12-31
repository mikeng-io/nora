"""Find the background jobs that ended lately without reading every job there was."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0248_jobs_by_end"
down_revision = "0247_draft_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The running Nora writes this table: be tried again rather than hold it up.
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.create_index("idx_compute_jobs_ended", "compute_jobs",
                    [sa.text("(COALESCE(completed_at, created_at))")])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.drop_index("idx_compute_jobs_ended", "compute_jobs")
