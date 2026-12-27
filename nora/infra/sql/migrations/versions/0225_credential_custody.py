"""Add `connection`, `credential` and `credential_event`, and the two roles that may use them.

The roles hold rights and cannot log in: a deployment makes each process's own login a member of
one. They belong to the server, not to this database, so their names are the same in each of its
databases, a copy or a restore keeps its rights, and going back leaves them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0225_credential_custody"
down_revision = "0224_source_health_stretch"
branch_labels = None
depends_on = None

_DOOR, _OPENER = "nora_credential_door", "nora_credential_opener"

#: Another database of the server may be making the same role at this moment.
_ROLE = """
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
        CREATE ROLE {role} NOLOGIN;
    END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
END $$
"""

_EVENT_COLUMNS = "service, name, version, act, person_id, process, failure"
_RIGHTS = (
    # The door asks for a connection and cannot say whose account it is.
    f"GRANT SELECT, INSERT (service, operation_id) ON connection TO {_DOOR}",
    # It cannot read one back, not even that it is there: what it may tell is in the record.
    "GRANT INSERT (service, name, sealed_value, sealed_data_key, master_key_id, operation_id) "
    f"ON credential TO {_DOOR}",
    f"GRANT SELECT, UPDATE (account_key, wanted, operation_id) ON connection TO {_OPENER}",
    # A sealed value is never rewritten, only deleted.
    "GRANT SELECT, DELETE, UPDATE (state, sealed_data_key, master_key_id) "
    f"ON credential TO {_OPENER}",
    f"GRANT SELECT, INSERT ({_EVENT_COLUMNS}) ON credential_event TO {_DOOR}, {_OPENER}",
)

#: Rights do not hold a table's owner or a superuser, and this does until they switch it off.
#: `nora.row_history` is how a reset empties every guarded table; neither role may truncate.
_APPEND_ONLY = (
    """
    CREATE FUNCTION nora_credential_event_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'TRUNCATE' AND current_setting('nora.row_history', true) = 'off' THEN
            RETURN NULL;
        END IF;
        RAISE EXCEPTION USING
            MESSAGE = 'credential_event is append-only: ' || TG_OP || ' refused',
            ERRCODE = 'insufficient_privilege';
    END
    $$
    """,
    "CREATE TRIGGER credential_event_append_only BEFORE UPDATE OR DELETE OR TRUNCATE "
    "ON credential_event FOR EACH STATEMENT EXECUTE FUNCTION nora_credential_event_refuse_change()",
)


def upgrade() -> None:
    op.create_table(
        "connection",
        sa.Column("service", sa.Text, primary_key=True),
        sa.Column("account_key", sa.Text),
        sa.Column("wanted", sa.Text, nullable=False, server_default="on"),
        sa.Column("operation_id", sa.Text, nullable=False),
        sa.ForeignKeyConstraint(["operation_id"], ["managed_operation.operation_id"],
                                name="connection_operation_fkey"),
        sa.CheckConstraint("btrim(service) <> ''", name="connection_service_check"),
        sa.CheckConstraint("btrim(account_key) <> ''", name="connection_account_check"),
        sa.CheckConstraint("wanted IN ('on', 'paused')", name="connection_wanted_check"),
    )
    op.create_table(
        "credential",
        sa.Column("service", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("state", sa.Text, primary_key=True, server_default="candidate"),
        sa.Column("sealed_value", sa.LargeBinary, nullable=False),
        sa.Column("sealed_data_key", sa.LargeBinary, nullable=False),
        sa.Column("master_key_id", sa.Text, nullable=False),
        sa.Column("operation_id", sa.Text, nullable=False),
        sa.ForeignKeyConstraint(["service"], ["connection.service"],
                                name="credential_connection_fkey"),
        sa.ForeignKeyConstraint(["operation_id"], ["managed_operation.operation_id"],
                                name="credential_operation_fkey"),
        sa.UniqueConstraint("service", "name", "operation_id", name="credential_version_key"),
        sa.CheckConstraint("btrim(name) <> ''", name="credential_name_check"),
        sa.CheckConstraint("state IN ('candidate', 'active')", name="credential_state_check"),
    )
    op.create_table(
        "credential_event",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.Column("written_by", sa.Text, nullable=False, server_default=sa.text("SESSION_USER")),
        sa.Column("service", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("version", sa.Text, nullable=False),
        sa.Column("act", sa.Text, nullable=False),
        sa.Column("person_id", sa.Text),
        sa.Column("process", sa.Text),
        sa.Column("failure", sa.Text),
        sa.CheckConstraint(
            "act IN ('give', 'replace', 'remove', 'refuse', 'open', 'relock')",
            name="credential_event_act_check"),
        sa.CheckConstraint("num_nonnulls(person_id, process) = 1",
                           name="credential_event_who_check"),
        sa.CheckConstraint("failure IN ('waiting', 'already_given', 'master_key', 'seal')",
                           name="credential_event_failure_check"),
    )
    op.create_index("idx_credential_event_place", "credential_event", ["service", "name", "id"])
    for role in (_DOOR, _OPENER):
        op.execute(_ROLE.format(role=role))
    for statement in (*_RIGHTS, *_APPEND_ONLY):
        op.execute(statement)


def downgrade() -> None:
    op.drop_table("credential_event")
    op.execute("DROP FUNCTION nora_credential_event_refuse_change()")
    op.drop_table("credential")
    op.drop_table("connection")
