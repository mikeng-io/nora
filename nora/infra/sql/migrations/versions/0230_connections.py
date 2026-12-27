"""Add the services whose credential the host's own files hold, and how a connection is asked for.

The door asks through a function; a trigger leaves the rest of such an operation to the main
process. `row_history` is written with its owner's rights, so a process's own login needs none on
it. `nora_process` has no right and no member until the host makes logins."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0230_connections"
down_revision = "0229_setting_request"
branch_labels = None
depends_on = None

_DOOR, _OPENER = "nora_credential_door", "nora_credential_opener"

#: Another database of the server may be making the same role at this moment.
_GROUP = """
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nora_process') THEN
        CREATE ROLE nora_process NOLOGIN;
    END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
END $$
"""
_ASK = "nora_ask_connection(text, text, text, jsonb)"

_KINDS = ("'give_credential', 'accept_account', 'leave_connecting', "
          "'pause_connection', 'resume_connection', 'disconnect'")

#: The door writes the operations on people itself, so its right on the table is not enough to
#: tell. The function below runs as the table's owner. The catalog is named in full: a login's own
#: temporary table of that name would come first.
_MAIN_ALONE = """
CREATE FUNCTION nora_connection_operation_is_mains() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF ((TG_OP <> 'DELETE' AND NEW.kind IN (of_a_connection))
        OR (TG_OP <> 'INSERT' AND OLD.kind IN (of_a_connection)))
        AND NOT pg_catalog.pg_has_role(current_user, 'nora_credential_opener', 'MEMBER')
        AND NOT pg_catalog.pg_has_role(current_user, (
            SELECT relowner FROM pg_catalog.pg_class WHERE oid = TG_RELID), 'MEMBER') THEN
        RAISE EXCEPTION 'the main process alone records what became of a connection'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$
""".replace("of_a_connection", _KINDS)

_FUNCTION = """
CREATE FUNCTION nora_ask_connection(p_id text, p_kind text, p_person text, p_asked jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN (of_a_connection) THEN
        RAISE EXCEPTION 'this kind is not asked of a connection'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO managed_operation (operation_id, kind, state, snapshot, actor)
    VALUES (p_id, p_kind, 'pending', p_asked, p_person)
    ON CONFLICT (operation_id) DO NOTHING;
    RETURN FOUND;
END
$$
""".replace("of_a_connection", _KINDS)


def upgrade() -> None:
    op.add_column("connection", sa.Column("account_name", sa.Text))
    op.create_table(
        "host_connection",
        sa.Column("service", sa.Text, primary_key=True),
        sa.Column("account_name", sa.Text),
        sa.CheckConstraint("btrim(service) <> ''", name="host_connection_service_check"),
    )
    for statement in (
        _GROUP,
        _FUNCTION,
        f"REVOKE ALL ON FUNCTION {_ASK} FROM PUBLIC",
        f"GRANT EXECUTE ON FUNCTION {_ASK} TO {_DOOR}",
        f"GRANT SELECT ON host_connection TO {_DOOR}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON host_connection TO {_OPENER}",
        f"GRANT UPDATE (account_name) ON connection TO {_OPENER}",
        _MAIN_ALONE,
        "CREATE TRIGGER connection_operation_is_mains BEFORE INSERT OR UPDATE OR DELETE "
        "ON managed_operation FOR EACH ROW EXECUTE FUNCTION nora_connection_operation_is_mains()",
        "ALTER FUNCTION nora_row_history() SECURITY DEFINER",
        # Else a login hangs it on a table of its own, named like a real one, and writes history.
        # A trigger that is there fires without this right.
        "REVOKE EXECUTE ON FUNCTION nora_row_history() FROM PUBLIC",
    ):
        op.execute(statement)


def downgrade() -> None:
    op.execute("GRANT EXECUTE ON FUNCTION nora_row_history() TO PUBLIC")
    op.execute("ALTER FUNCTION nora_row_history() SECURITY INVOKER")
    op.execute("DROP TRIGGER connection_operation_is_mains ON managed_operation")
    op.execute("DROP FUNCTION nora_connection_operation_is_mains()")
    op.execute(f"DROP FUNCTION {_ASK}")
    op.drop_table("host_connection")
    op.drop_column("connection", "account_name")
