"""Add what the reads and changes of connections need beside the credentials' custody.

`host_connection` says which services the host's own files hold a credential for. The function is
the one way a member of `nora_credential_door` records what somebody asked of a connection:
`managed_operation` keeps its history in `row_history`, which the door may not write.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0226_connections"
down_revision = "0225_credential_custody"
branch_labels = None
depends_on = None

_DOOR, _OPENER = "nora_credential_door", "nora_credential_opener"
_ASK = "nora_ask_connection(text, text, text, jsonb)"

#: It records a request that is still open and can end none, or say anything else of it.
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
    ):
        op.execute(statement)


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_ASK}")
    op.drop_table("host_connection")
    op.drop_column("connection", "account_name")
