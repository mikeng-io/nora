"""Index the search projection's unit, audience and time planes online."""

from typing import cast

import sqlalchemy as sa
from alembic import op

revision = "0189_search_scope_index"
down_revision = "0188_graph_search_scope"
branch_labels = None
depends_on = None

_NAME = "idx_graph_search_scope"


def _valid() -> bool | None:
    return cast(bool | None, op.get_bind().scalar(sa.text(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:index)"
    ), {"index": _NAME}))


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            valid = _valid()
            if valid is False:
                op.drop_index(_NAME, postgresql_concurrently=True)
            if valid is not True:
                op.create_index(
                    _NAME, "graph_search", ["unit", "exposure", "origin_room",
                                           "occurred_at", "graph_id"],
                    postgresql_concurrently=True,
                )
            if _valid() is not True:
                raise RuntimeError("graph search scope index is invalid")
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            op.drop_index(_NAME, postgresql_concurrently=True, if_exists=True)
        finally:
            op.execute("RESET lock_timeout")
