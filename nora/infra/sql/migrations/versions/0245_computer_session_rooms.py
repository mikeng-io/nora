"""Each room has its own open computer session, on a computer that several rooms share."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0245_computer_session_rooms"
down_revision = "0244_graph_words"
branch_labels = None
depends_on = None

_OPEN = sa.text("status = 'open'")


# After a rollback commands run but sessions go unrecorded; `alembic downgrade` to 0244 restores it
def upgrade() -> None:
    op.create_index(
        "uq_computer_sessions_open_room", "computer_sessions",
        ["scope", "platform", "conversation_id"], unique=True, postgresql_where=_OPEN)
    op.drop_index("uq_computer_sessions_open_scope", "computer_sessions")


def downgrade() -> None:
    # One session of a computer stays open: the one that was used last.
    op.execute("""
        UPDATE computer_sessions s
           SET status = 'expired', expired_at = now(), expired_reason = 'idle', updated_at = now()
         WHERE status = 'open' AND EXISTS (
            SELECT 1 FROM computer_sessions o WHERE o.status = 'open' AND o.scope = s.scope
               AND (o.last_activity_at, o.id) > (s.last_activity_at, s.id))""")
    op.create_index("uq_computer_sessions_open_scope", "computer_sessions", ["scope"],
                    unique=True, postgresql_where=_OPEN)
    op.drop_index("uq_computer_sessions_open_room", "computer_sessions")
