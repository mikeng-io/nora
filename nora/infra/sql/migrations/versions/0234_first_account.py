"""Claiming a first account: who waits, for the bridges, and a one-time code on any platform."""

from __future__ import annotations

from alembic import op

revision = "0234_first_account"
down_revision = "0233_price_operation"
branch_labels = None
depends_on = None

#: What the bridges' access list may know of the journal: until when somebody waits, and which
#: accounts were claimed. The journal itself holds much more, so its reader is given this alone.
_VIEW = """
CREATE VIEW first_account_door AS
    SELECT snapshot->>'until' AS waits_until, NULL AS platform, NULL AS value
      FROM managed_operation
     WHERE kind = 'first_account_wait' AND state = 'pending'
    UNION
    SELECT NULL, held.platform, held.value
      FROM managed_operation said
      JOIN managed_account account ON account.account_id::text = said.snapshot->>'account_id'
       AND account.person_id = said.snapshot->>'person_id' AND account.state = 'bound'
      JOIN managed_identifier held ON held.account_id = account.account_id
     WHERE said.kind = 'claim_first_account'
"""
#: The provisioning grants it too, but only at the next release: the role is older than the view.
_GRANT = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nora_access_reader') THEN
        GRANT SELECT ON first_account_door TO nora_access_reader;
    END IF;
END $$
"""


def _platforms(rule: str) -> None:
    op.drop_constraint("ck_otp_challenge_platform", "otp_challenge", type_="check")
    op.create_check_constraint("ck_otp_challenge_platform", "otp_challenge", rule)


def upgrade() -> None:
    op.execute("CREATE INDEX idx_managed_operation_claims ON managed_operation (created_at) "
               "WHERE kind = 'claim_first_account'")
    op.execute(_VIEW)
    op.execute(_GRANT)
    _platforms("platform IN ('signal', 'whatsapp') OR purpose = 'adopt' "
               "AND platform IN ('discord', 'instagram', 'telegram')")


def downgrade() -> None:
    op.execute("DELETE FROM otp_challenge WHERE platform NOT IN ('signal', 'whatsapp')")
    _platforms("platform IN ('signal', 'whatsapp')")
    op.execute("DROP VIEW first_account_door")
    op.drop_index("idx_managed_operation_claims", "managed_operation")
