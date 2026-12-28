"""Let a room's note hold what a description in `policy.toml` holds: that has no limit of its own,
and one that was refused cost every group and room its name.
"""

import sqlalchemy as sa
from alembic import op

revision = "0242_longer_room_notes"
down_revision = "0241_audit_log"
branch_labels = None
depends_on = None


def _most(letters: int) -> None:
    op.drop_constraint("ck_room_note", "room")
    op.create_check_constraint(
        "ck_room_note", "room", f"btrim(note) <> '' AND length(note) <= {letters}")


def upgrade() -> None:
    _most(500)


def downgrade() -> None:
    op.execute(sa.text("UPDATE room SET note = btrim(left(note, 200)) WHERE length(note) > 200"))
    _most(200)
