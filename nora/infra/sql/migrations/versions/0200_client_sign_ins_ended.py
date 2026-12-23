"""Count how often all of a person's client sign-ins were ended, so an older approval is refused."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0200_client_sign_ins_ended"
down_revision = "0199_thread_stop"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("managed_person", sa.Column(
        "client_sign_ins_ended", sa.BigInteger, nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("managed_person", "client_sign_ins_ended")
