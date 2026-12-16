"""Index the links registration moves when it copies a derived place or corridor per unit."""

import sqlalchemy as sa
from alembic import op

revision = "0228_presence_link_index"
down_revision = "0227_delivery_fulfilment"
branch_labels = None
depends_on = None

INDEXES = {
    "idx_presence_stays_place": ("presence_stays", "place_id"),
    "idx_presence_trips_corridor": ("presence_trips", "corridor_id"),
}


def _ready(name: str) -> bool | None:
    ready = op.get_bind().scalar(sa.text("""
        SELECT indisvalid AND indisready FROM pg_index WHERE indexrelid = to_regclass(:name)
    """), {"name": name})
    return None if ready is None else bool(ready)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            for name, (table, column) in INDEXES.items():
                ready = _ready(name)
                if ready is False:
                    op.drop_index(name, postgresql_concurrently=True)
                if ready is not True:
                    op.create_index(name, table, [column], postgresql_concurrently=True)
                if _ready(name) is not True:
                    raise RuntimeError(f"{name} is invalid")
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            for name in INDEXES:
                op.drop_index(name, postgresql_concurrently=True, if_exists=True)
        finally:
            op.execute("RESET lock_timeout")
