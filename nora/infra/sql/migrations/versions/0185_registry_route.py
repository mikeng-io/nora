"""Expand registry routing so existing writers can run during online backfill."""

import sqlalchemy as sa
from alembic import op

revision = "0185_registry_route"
down_revision = "0184_presence_fix_unit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.add_column("registry", sa.Column("table_name", sa.Text))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.drop_column("registry", "table_name")
