"""Keep a call's failure class and the kinds and identity of the inputs its pass took up.

The claim itself changes hands on retry. No old row can tell which of its inputs were shown.
"""

import sqlalchemy as sa
from alembic import op

revision = "0238_activity_reasons"
down_revision = "0236_unnamed_on_lists"
branch_labels = None
depends_on = None


def upgrade() -> None:
    timeout = op.get_bind().exec_driver_sql("SHOW lock_timeout").scalar_one()
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.add_column("model_call", sa.Column("error_type", sa.Text))
    op.add_column("model_call", sa.Column("wake_key", sa.Text))
    op.add_column("model_call", sa.Column("wake_kinds", sa.ARRAY(sa.Text)))
    op.create_check_constraint("ck_model_call_inputs", "model_call",
                               "pass_id IS NOT NULL OR (wake_key IS NULL AND wake_kinds IS NULL)")
    op.create_index("model_call_wake", "model_call", ["unit_key", "wake_key", "at"],
                    postgresql_where=sa.text("wake_key IS NOT NULL"))
    for table in ("claim", "intention"):
        op.create_index(f"idx_{table}_pass", table, ["unit", "pass"])
    op.get_bind().exec_driver_sql("SELECT set_config('lock_timeout', %s, true)", (timeout,))


def downgrade() -> None:
    for table in ("claim", "intention"):
        op.drop_index(f"idx_{table}_pass", table)
    op.drop_index("model_call_wake", "model_call")
    op.drop_constraint("ck_model_call_inputs", "model_call")
    for column in ("wake_kinds", "wake_key", "error_type"):
        op.drop_column("model_call", column)
