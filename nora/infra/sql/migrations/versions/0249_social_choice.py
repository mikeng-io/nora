"""Let `person_consent` hold whether somebody's own social accounts are read.

The answers themselves come from the sign-in service, so Nora takes them in when she starts
(`nora.people.app.person_facts`). Until then nobody has one, and none is unknown, never a yes.
"""

from __future__ import annotations

from alembic import op

revision = "0249_social_choice"
down_revision = "0248_jobs_by_end"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The running Nora writes this table: be tried again rather than hold it up.
    op.execute("SET LOCAL lock_timeout = '750ms'")
    # A restore, or a way back, may have left the table without the constraint or with this one.
    op.execute("ALTER TABLE person_consent DROP CONSTRAINT IF EXISTS ck_person_consent_consent")
    op.create_check_constraint(
        "ck_person_consent_consent", "person_consent", "consent IN ('recognition', 'social')")


def downgrade() -> None:
    """The answers stay, for nothing else holds a choice made since; an older Nora reads none."""
