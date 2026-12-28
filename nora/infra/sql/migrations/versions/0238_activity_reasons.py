"""Keep why a call failed, what its pass took up, and which later pass took that up again.

What was recorded before stays without: nothing can tell it now. The indexes on the claims and the
intentions count what a pass wrote down.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0238_activity_reasons"
down_revision = "0237_history_kept_from_processes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The running Nora writes these tables: give up and be tried again rather than hold it up.
    timeout = op.get_bind().exec_driver_sql("SHOW lock_timeout").scalar_one()
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.add_column("model_call", sa.Column("error_type", sa.Text))
    op.add_column("model_call", sa.Column("woken_by", pg.JSONB))
    op.add_column("model_call", sa.Column("taken_up_by", sa.Text))
    op.create_check_constraint(
        "ck_model_call_of_a_pass", "model_call",
        "pass_id IS NOT NULL OR (woken_by IS NULL AND taken_up_by IS NULL)")
    op.create_index("model_call_taken_up_by", "model_call", ["taken_up_by"],
                    postgresql_where=sa.text("taken_up_by IS NOT NULL"))
    for table in ("claim", "intention"):
        op.create_index(f"idx_{table}_pass", table, ["unit", "pass"])
    op.get_bind().exec_driver_sql("SELECT set_config('lock_timeout', %s, true)", (timeout,))


def downgrade() -> None:
    for table in ("claim", "intention"):
        op.drop_index(f"idx_{table}_pass", table)
    op.drop_index("model_call_taken_up_by", "model_call")
    op.drop_constraint("ck_model_call_of_a_pass", "model_call")
    for column in ("taken_up_by", "woken_by", "error_type"):
        op.drop_column("model_call", column)
