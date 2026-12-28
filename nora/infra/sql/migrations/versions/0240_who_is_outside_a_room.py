"""Keep who on a recorded member list may not read the room, as a Discord list is its server's.

What was recorded before stays without: nothing can tell it now.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0240_who_is_outside_a_room"
down_revision = "0239_generated_ids"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The running Nora writes this table: give up and be tried again rather than hold it up.
    timeout = op.get_bind().exec_driver_sql("SHOW lock_timeout").scalar_one()
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.add_column("room_roster", sa.Column("outside", pg.JSONB))
    op.create_check_constraint(
        "room_roster_outside_check", "room_roster", "status = 'ok' OR outside IS NULL")
    op.get_bind().exec_driver_sql("SELECT set_config('lock_timeout', %s, true)", (timeout,))


def downgrade() -> None:
    op.drop_constraint("room_roster_outside_check", "room_roster")
    op.drop_column("room_roster", "outside")
