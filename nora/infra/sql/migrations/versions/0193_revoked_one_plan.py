"""Plan `nora_graph_revoked` once per session. A graph read asks it for every row, and Postgres
may otherwise plan it again on each call, which costs several times what the answer does.

One row of `pg_proc` changes and no table is read or locked. `CREATE OR REPLACE` drops the
setting, so a later revision that replaces the function states it again.
"""

from __future__ import annotations

from alembic import op

revision = "0193_revoked_one_plan"
down_revision = "0192_group_music"
branch_labels = None
depends_on = None

_FUNCTION = "ALTER FUNCTION nora_graph_revoked(text, text, text, text)"


def upgrade() -> None:
    op.execute(f"{_FUNCTION} SET plan_cache_mode = 'force_generic_plan'")


def downgrade() -> None:
    op.execute(f"{_FUNCTION} RESET plan_cache_mode")
