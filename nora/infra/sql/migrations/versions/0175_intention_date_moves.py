"""Count the date moves an intention made without news since the last news."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0175_intention_date_moves"
down_revision = "0174_document_operation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "intention",
        sa.Column("date_moves", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_check_constraint("ck_intention_date_moves", "intention", "date_moves >= 0")


def downgrade() -> None:
    op.drop_constraint("ck_intention_date_moves", "intention", type_="check")
    op.drop_column("intention", "date_moves")
