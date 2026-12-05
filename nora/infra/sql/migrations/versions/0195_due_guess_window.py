"""Build the due guess access path before the reader cutover."""

import sqlalchemy as sa
from alembic import op

revision = "0195_due_guess_window"
down_revision = "0194_claim_revocations_ready"
branch_labels = None
depends_on = None

INDEX = "idx_q_due_guess_window"
PREDICATE = "part = 'guess' AND state IN ('live', 'awaiting_weighing')"


def index_ready() -> bool | None:
    ready = op.get_bind().scalar(sa.text("""
        SELECT indisvalid AND indisready FROM pg_index
        WHERE indexrelid = to_regclass(:name)
    """), {"name": INDEX})
    return None if ready is None else bool(ready)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            ready = index_ready()
            if ready is False:
                op.drop_index(INDEX, postgresql_concurrently=True)
            if ready is not True:
                op.create_index(
                    INDEX, "claim", ("unit", "window_end", "id"),
                    postgresql_where=sa.text(PREDICATE), postgresql_concurrently=True,
                )
            if index_ready() is not True:
                raise RuntimeError("the due guess window index is invalid")
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            op.drop_index(INDEX, postgresql_concurrently=True, if_exists=True)
        finally:
            op.execute("RESET lock_timeout")
