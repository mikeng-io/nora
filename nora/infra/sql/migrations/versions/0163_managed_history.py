"""Baseline: the schema and seeded rows of migrations 0001 to 0163 in one step.

Migrations 0001 to 0163 were squashed into `0163_managed_history.sql`, a pg_dump of
a database the former chain built to this revision. The revision id is kept, so
a database already at or past it runs nothing here. The former files stay in git
history; there is no downgrade below the baseline.
"""

from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0163_managed_history"
down_revision = None
branch_labels = None
depends_on = None

_SQL = Path(__file__).with_suffix(".sql")


def upgrade() -> None:
    bind = op.get_bind()
    checks = bind.exec_driver_sql("SHOW check_function_bodies").scalar_one()
    # pg_dump orders functions before the tables their bodies name.
    bind.exec_driver_sql("SET LOCAL check_function_bodies = off")
    bind.exec_driver_sql(_SQL.read_text(encoding="utf-8"))
    bind.execute(sa.text("SELECT set_config('check_function_bodies', :value, true)"),
                 {"value": checks})


def downgrade() -> None:
    raise RuntimeError("0163_managed_history is the baseline; there is nothing below it")
