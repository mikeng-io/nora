"""Add `compute_job_lease`: the owning process and expiry of each open compute job.

A new table only, so `compute_jobs` is not rewritten. Rows that exist before it have no lease,
and the first recovery treats them as ownerless, as a restart did before.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0184_compute_job_lease"
down_revision = "0183_portal_operation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "compute_job_lease",
        sa.Column("job_id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner", sa.Text, nullable=False),
        sa.Column("leased_until", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("compute_job_lease")
