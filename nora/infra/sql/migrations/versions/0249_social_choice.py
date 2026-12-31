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

_NAME = "ck_person_consent_consent"


def _allow(*consents: str) -> None:
    # The running Nora writes this table: be tried again rather than hold it up.
    op.execute("SET LOCAL lock_timeout = '750ms'")
    # A restore may have left the table without the constraint, or with this one already.
    op.execute(f"ALTER TABLE person_consent DROP CONSTRAINT IF EXISTS {_NAME}")
    op.create_check_constraint(
        _NAME, "person_consent", f"consent IN ({', '.join(map(repr, consents))})")


def upgrade() -> None:
    _allow("recognition", "social")


def downgrade() -> None:
    op.execute("DELETE FROM person_consent WHERE consent = 'social'")
    _allow("recognition")
