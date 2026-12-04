"""Index search scope and the replay bootstrap range online."""

from typing import cast

import sqlalchemy as sa
from alembic import op

revision = "0189_search_scope_index"
down_revision = "0188_graph_search_scope"
branch_labels = None
depends_on = None

_INDEXES = (
    ("idx_graph_search_scope", "graph_search",
     ["unit", "exposure", "origin_room", "occurred_at", "graph_id"], None),
    ("idx_q_registry_ready", "registry", ["unit", "id"],
     "kind = 'item' AND state = 'live' AND table_name IS DISTINCT FROM 'source_health'"),
)


def _valid(name: str) -> bool | None:
    return cast(bool | None, op.get_bind().scalar(sa.text(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:index)"
    ), {"index": name}))


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            for name, table, columns, predicate in _INDEXES:
                valid = _valid(name)
                if valid is False:
                    op.drop_index(name, postgresql_concurrently=True)
                if valid is not True:
                    op.create_index(name, table, columns, postgresql_concurrently=True,
                                    postgresql_where=sa.text(predicate) if predicate else None)
                if _valid(name) is not True:
                    raise RuntimeError(f"graph index is invalid: {name}")
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            for name, _, _, _ in reversed(_INDEXES):
                op.drop_index(name, postgresql_concurrently=True, if_exists=True)
        finally:
            op.execute("RESET lock_timeout")
