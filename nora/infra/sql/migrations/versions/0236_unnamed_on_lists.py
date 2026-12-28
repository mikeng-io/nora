"""How many on an accepted member list are nobody Nora knows. A list accepted before has no count,
which is not zero: its rooms read as not wholly known until it is read again."""

from __future__ import annotations

from alembic import op

revision = "0236_unnamed_on_lists"
down_revision = "0235_registry_operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE managed_observation ADD COLUMN unnamed integer, ADD COLUMN platform text;
        ALTER TABLE managed_observation
            ADD CONSTRAINT ck_managed_observation_unnamed CHECK (unnamed >= 0)""")


def downgrade() -> None:
    op.execute("ALTER TABLE managed_observation DROP COLUMN unnamed, DROP COLUMN platform")
