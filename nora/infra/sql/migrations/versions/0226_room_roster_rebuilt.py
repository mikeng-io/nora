"""Mark a roster row rebuilt from messages rather than read from the platform."""

import sqlalchemy as sa
from alembic import op

revision = "0226_room_roster_rebuilt"
down_revision = "0225_room_roster_names"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("room_roster", sa.Column(
        "rebuilt", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("room_roster", "rebuilt")
