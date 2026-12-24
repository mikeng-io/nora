"""Index `presence_fixes` by person, in the order of the positions and of their recording.

The fold pages through a person's fixes as they were recorded, and a presence event reads the ones
on either side of its boundary, both from every circle. `idx_presence_member_ts` starts with the
circle, so each of these reads went through the person's whole history.
"""

from __future__ import annotations

from alembic import op

revision = "0211_presence_person_indexes"
down_revision = "0210_work_hold"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("idx_presence_person_ts", "presence_fixes", ["person_id", "ts"])
    op.create_index("idx_presence_person_recorded", "presence_fixes",
                    ["person_id", "recorded_at", "id"])


def downgrade() -> None:
    op.drop_index("idx_presence_person_recorded", table_name="presence_fixes")
    op.drop_index("idx_presence_person_ts", table_name="presence_fixes")
