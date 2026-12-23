"""Offers and their picks: observations of one object, as a poll and its votes are."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0204_offers"
down_revision = "0203_drafts"
branch_labels = None
depends_on = None

_KINDS = "'reaction','message_metadata','poll','room','membership','pin','artifact'"
_TABLE, _CHECK = "platform_observation", "ck_platform_observation_kind"


def upgrade() -> None:
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.create_check_constraint(_CHECK, _TABLE, f"source_kind IN ({_KINDS},'offer')")
    op.create_index("idx_platform_observation_pick", _TABLE, ["event_id"],
                    postgresql_where=sa.text("source_kind = 'offer'"))


def downgrade() -> None:
    if op.get_bind().exec_driver_sql(
        "SELECT EXISTS (SELECT FROM platform_observation WHERE source_kind = 'offer')"
    ).scalar_one():
        raise RuntimeError("offers must be removed before downgrade")
    op.drop_index("idx_platform_observation_pick", table_name=_TABLE)
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.create_check_constraint(_CHECK, _TABLE, f"source_kind IN ({_KINDS})")
