"""Record the names a roster read listed for each member."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0225_room_roster_names"
down_revision = "0224_location_exposure"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("room_roster", sa.Column("member_names", pg.JSONB(), nullable=True))
    op.create_check_constraint(
        "room_roster_member_names_check", "room_roster", "status = 'ok' OR member_names IS NULL",
    )


def downgrade() -> None:
    op.drop_constraint("room_roster_member_names_check", "room_roster", type_="check")
    op.drop_column("room_roster", "member_names")
