"""Add `model_price.operation_id`, the operation that set a price. It is empty for the makers' list
prices and for what was set before this, and who set those is not known.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0233_price_operation"
down_revision = "0232_connections"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_price", sa.Column("operation_id", sa.Text))


def downgrade() -> None:
    op.drop_column("model_price", "operation_id")
