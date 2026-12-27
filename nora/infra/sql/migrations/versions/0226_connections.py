"""Add the services whose credential the host's own files hold, and how a connection is asked for.

The function is the one way a member of `nora_credential_door` writes in `managed_operation`: what
it records is open. The trigger that keeps `row_history` runs with its owner's rights from here on,
so that a process with a login of its own needs none on that table."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0226_connections"
down_revision = "0225_credential_custody"
branch_labels = None
depends_on = None

_DOOR, _OPENER = "nora_credential_door", "nora_credential_opener"
_ASK = "nora_ask_connection(text, text, text, jsonb)"

_FUNCTION = """
CREATE FUNCTION nora_ask_connection(p_id text, p_kind text, p_person text, p_asked jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('give_credential', 'accept_account', 'leave_connecting',
                      'pause_connection', 'resume_connection', 'disconnect') THEN
        RAISE EXCEPTION 'this kind is not asked of a connection'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO managed_operation (operation_id, kind, state, snapshot, actor)
    VALUES (p_id, p_kind, 'pending', p_asked, p_person)
    ON CONFLICT (operation_id) DO NOTHING;
    RETURN FOUND;
END
$$
"""


def upgrade() -> None:
    op.add_column("connection", sa.Column("account_name", sa.Text))
    op.create_table(
        "host_connection",
        sa.Column("service", sa.Text, primary_key=True),
        sa.Column("account_name", sa.Text),
        sa.CheckConstraint("btrim(service) <> ''", name="host_connection_service_check"),
    )
    for statement in (
        _FUNCTION,
        f"REVOKE ALL ON FUNCTION {_ASK} FROM PUBLIC",
        f"GRANT EXECUTE ON FUNCTION {_ASK} TO {_DOOR}",
        f"GRANT SELECT ON host_connection TO {_DOOR}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON host_connection TO {_OPENER}",
        f"GRANT UPDATE (account_name) ON connection TO {_OPENER}",
        "ALTER FUNCTION nora_row_history() SECURITY DEFINER",
    ):
        op.execute(statement)


def downgrade() -> None:
    op.execute("ALTER FUNCTION nora_row_history() SECURITY INVOKER")
    op.execute(f"DROP FUNCTION {_ASK}")
    op.drop_table("host_connection")
    op.drop_column("connection", "account_name")
