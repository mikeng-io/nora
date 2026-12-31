"""Take in the answers to being recognised that a restore kept for `person_consent`.

`scripts/restore_database.sh` may restore a dump from before that table was there. What people
answered since then waits in `person_consent_kept` until the table exists, so that an older dump
never makes a no unsaid. No other database has that table, and nothing is done there.
"""

from __future__ import annotations

from alembic import op

revision = "0214_answers_kept_by_a_restore"
down_revision = "0213_channel_category"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF to_regclass('public.person_consent_kept') IS NOT NULL THEN
                -- What waits may be a consent that only a later migration allows and checks.
                ALTER TABLE person_consent
                    DROP CONSTRAINT IF EXISTS ck_person_consent_consent;
                INSERT INTO person_consent (person_id, consent, state, set_by, set_at)
                    SELECT person_id, consent, state, set_by, set_at FROM person_consent_kept
                    ON CONFLICT (person_id, consent) DO UPDATE SET state = excluded.state,
                        set_by = excluded.set_by, set_at = excluded.set_at
                    WHERE excluded.state = 'off' AND person_consent.set_at < excluded.set_at;
                DROP TABLE person_consent_kept;
            END IF;
        END $$
    """)


def downgrade() -> None:
    """The answers stay in `person_consent`, whose own migration removes them."""
