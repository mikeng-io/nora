"""Let the bridges' access list read the access statements, which it answers from."""

from __future__ import annotations

from alembic import op

revision = "0250_access_reader_statements"
down_revision = "0249_social_choice"
branch_labels = None
depends_on = None

#: The provisioning grants it too, but not every installation runs that again with a release.
_GRANT = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nora_access_reader') THEN
        GRANT SELECT ON access_statement TO nora_access_reader;
    END IF;
END $$
"""


def upgrade() -> None:
    op.execute(_GRANT)


def downgrade() -> None:
    """The right stays: an older release reads nothing with it, and the way forward needs it."""
