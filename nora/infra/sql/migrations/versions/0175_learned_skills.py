"""Keep learned skills as claims of their unit, list a unit's live ones by an index, and record a
refused skill as a tension."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0175_learned_skills"
down_revision = "0174_document_operation"
branch_labels = None
depends_on = None

_PARTS = "'fact', 'trait', 'guess', 'lesson', 'situation', 'grade'"


def upgrade() -> None:
    op.drop_constraint("ck_claim_part", "claim", type_="check")
    op.create_check_constraint("ck_claim_part", "claim", f"part IN ({_PARTS}, 'skill')")
    op.drop_constraint("ck_self_tension_source", "self_tension", type_="check")
    op.create_check_constraint(
        "ck_self_tension_source", "self_tension", "source IN ('lesson', 'skill')",
    )
    op.create_index(
        "idx_q_live_skill", "claim", ["unit", sa.text("asserted_at DESC"), "id"],
        postgresql_where=sa.text("part = 'skill' AND state = 'live'"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.exec_driver_sql("SELECT EXISTS (SELECT FROM claim WHERE part = 'skill')").scalar_one():
        raise RuntimeError("learned skills must be removed before downgrade")
    if bind.exec_driver_sql(
        "SELECT EXISTS (SELECT FROM self_tension WHERE source = 'skill')"
    ).scalar_one():
        raise RuntimeError("skill tensions must be removed before downgrade")
    op.drop_index("idx_q_live_skill", table_name="claim")
    op.drop_constraint("ck_self_tension_source", "self_tension", type_="check")
    op.create_check_constraint("ck_self_tension_source", "self_tension", "source IN ('lesson')")
    op.drop_constraint("ck_claim_part", "claim", type_="check")
    op.create_check_constraint("ck_claim_part", "claim", f"part IN ({_PARTS})")
