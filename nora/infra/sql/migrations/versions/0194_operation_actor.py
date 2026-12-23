"""Who asked for a management operation: `managed_operation.actor`, a person's id, empty for a
service and for every operation recorded before.

One nullable column without a default, so no row is rewritten and the lock is momentary.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0194_operation_actor"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("managed_operation", sa.Column("actor", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("managed_operation", "actor")
