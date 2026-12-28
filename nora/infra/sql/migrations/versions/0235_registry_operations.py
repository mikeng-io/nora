"""What changing groups, servers and rooms needs: the action `manage_rooms` in a statement, a mark
for what somebody took away, and since when and for whom something waits. No row is changed."""

from __future__ import annotations

from alembic import op

revision = "0235_registry_operations"
down_revision = "0234_first_account"
branch_labels = None
depends_on = None

_ACTIONS = "'speak','view','direct','manage_members','manage_grants'"


_OWN_ACTIONS = "'manage_settings','manage_credentials'"


def _action_check(actions: str) -> None:
    op.execute("ALTER TABLE access_statement DROP CONSTRAINT ck_access_statement_action")
    op.execute("ALTER TABLE access_statement ADD CONSTRAINT ck_access_statement_action "
               f"CHECK (action IN ({actions}))")


def _state_check(states: str) -> None:
    op.execute("ALTER TABLE resource DROP CONSTRAINT ck_resource_state")
    op.execute("ALTER TABLE resource ADD CONSTRAINT ck_resource_state "
               f"CHECK (state IN ({states}))")


def upgrade() -> None:
    _action_check(f"{_ACTIONS},'manage_rooms',{_OWN_ACTIONS},'delegate'")
    _state_check("'active', 'waiting', 'retired', 'removed'")
    op.execute("""
        ALTER TABLE resource ADD COLUMN waiting_since timestamptz, ADD COLUMN waiting_for text;
        ALTER TABLE resource ADD CONSTRAINT ck_resource_waits_for CHECK (
            (state = 'waiting') = (waiting_since IS NOT NULL)
            AND (state = 'waiting') = (waiting_for IS NOT NULL))""")


def downgrade() -> None:
    """Refused by the checks while a row says what the earlier schema has no word for."""
    _action_check(f"{_ACTIONS},{_OWN_ACTIONS},'delegate'")
    op.execute("ALTER TABLE resource DROP COLUMN waiting_since, DROP COLUMN waiting_for")
    _state_check("'active', 'waiting', 'retired'")
