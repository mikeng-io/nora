"""Retain unknown fulfilment on old acts whose replies could be heads-ups."""

import sqlalchemy as sa
from alembic import op

revision = "0227_delivery_fulfilment"
down_revision = "0226_room_roster_rebuilt"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("nora_act", sa.Column("fulfils", sa.Boolean))


def downgrade() -> None:
    op.drop_column("nora_act", "fulfils")
