"""Let a claim be a sighting, and keep with each perception attempt what looking for faces found.

`social_perception.faces` is null where nobody looked, as while recognition is off."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0187_sightings"
down_revision = "0186_recognition_notice"
branch_labels = None
depends_on = None

_PARTS = "'fact', 'trait', 'guess', 'lesson', 'situation', 'grade', 'skill'"


def upgrade() -> None:
    op.drop_constraint("ck_claim_part", "claim", type_="check")
    op.create_check_constraint("ck_claim_part", "claim", f"part IN ({_PARTS}, 'sighting')")
    op.add_column("social_perception", sa.Column("faces", sa.Text))
    op.create_check_constraint(
        "ck_social_perception_faces", "social_perception",
        "faces IN ('found', 'nothing_found', 'unavailable')",
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.exec_driver_sql(
        "SELECT EXISTS (SELECT FROM claim WHERE part = 'sighting')"
    ).scalar_one():
        raise RuntimeError("sightings must be removed before downgrade")
    op.drop_constraint("ck_social_perception_faces", "social_perception", type_="check")
    op.drop_column("social_perception", "faces")
    op.drop_constraint("ck_claim_part", "claim", type_="check")
    op.create_check_constraint("ck_claim_part", "claim", f"part IN ({_PARTS})")
