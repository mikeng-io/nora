"""Let the main process add a credential that the operator gives at the private door, and let no
other login write in the operator's name, which is authority where a row is carried out.
`memory_operation` records a correction, and with `stale_revision` the revision there was. No
stored row changes."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0252_operator_at_the_door"
down_revision = "0251_unit_tells_across_rooms"
branch_labels = None
depends_on = None

_OPENER = "nora_credential_opener"
_OPERATOR = "operator:host"
#: As the public door has them. No right names the state, so what is added is a candidate.
_RIGHTS = (
    ("EXECUTE", "FUNCTION nora_ask_connection(text, text, text, jsonb)"),
    ("INSERT (service, operation_id)", "connection"),
    ("INSERT (service, name, sealed_value, sealed_data_key, master_key_id, operation_id)",
     "credential"),
)

#: Each table whose rows say who asked, with the column that says it.
_NAMED = (
    ("setting_request", "person_id"),
    ("managed_operation", "actor"),
    ("memory_operation", "actor"),
    ("feature_change", "person_id"),
    ("credential_event", "process"),
)
_GUARD = """
CREATE FUNCTION nora_operator_is_mains() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF ((TG_OP <> 'DELETE' AND pg_catalog.to_jsonb(NEW) ->> TG_ARGV[0] = 'the_operator')
        OR (TG_OP <> 'INSERT' AND pg_catalog.to_jsonb(OLD) ->> TG_ARGV[0] = 'the_operator'))
        AND NOT pg_catalog.pg_has_role(current_user, 'the_main_process', 'MEMBER')
        AND NOT pg_catalog.pg_has_role(current_user, (
            SELECT relowner FROM pg_catalog.pg_class WHERE oid = TG_RELID), 'MEMBER') THEN
        RAISE EXCEPTION 'the main process alone writes what the operator did'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$
""".replace("the_operator", _OPERATOR).replace("the_main_process", _OPENER)

_KINDS = ("'give_credential', 'accept_account', 'leave_connecting', "
          "'pause_connection', 'resume_connection', 'disconnect'")
#: The function runs as its owner, so the guard on the table sees the owner: who called is the
#: login of the session.
_CALLER = f"""
    IF p_person = '{_OPERATOR}'
        AND NOT pg_catalog.pg_has_role(session_user, '{_OPENER}', 'MEMBER')
        AND NOT pg_catalog.pg_has_role(session_user, current_user, 'MEMBER') THEN
        RAISE EXCEPTION 'the main process alone asks for the operator'
            USING ERRCODE = 'insufficient_privilege';
    END IF;"""


_ASK = """
CREATE OR REPLACE FUNCTION nora_ask_connection(
    p_id text, p_kind text, p_person text, p_asked jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN (of_a_connection) THEN
        RAISE EXCEPTION 'this kind is not asked of a connection'
            USING ERRCODE = 'insufficient_privilege';
    END IF;who_called
    INSERT INTO managed_operation (operation_id, kind, state, snapshot, actor)
    VALUES (p_id, p_kind, 'pending', p_asked, p_person)
    ON CONFLICT (operation_id) DO NOTHING;
    RETURN FOUND;
END
$$
""".replace("of_a_connection", _KINDS)

_STOPS = ("'no_such_thread', 'already_ended', 'owed_to_someone_else', 'owed_to_no_one_person', "
          "'being_delivered'")


def _checks(kinds: str, reasons: str) -> None:
    for name, condition in (("kind", kinds), ("reason", reasons)):
        constraint = f"ck_memory_operation_{name}"
        op.drop_constraint(constraint, "memory_operation", type_="check")
        op.create_check_constraint(constraint, "memory_operation", condition)


def upgrade() -> None:
    for right, thing in _RIGHTS:
        op.execute(f"GRANT {right} ON {thing} TO {_OPENER}")
    op.execute(_GUARD)
    for table, column in _NAMED:
        op.execute(f"CREATE TRIGGER operator_is_mains BEFORE INSERT OR UPDATE OR DELETE ON {table} "
                   f"FOR EACH ROW EXECUTE FUNCTION nora_operator_is_mains('{column}')")
    op.execute(_ASK.replace("who_called", _CALLER))
    op.add_column("memory_operation", sa.Column("revision", sa.Text))
    op.create_check_constraint(
        "ck_memory_operation_revision", "memory_operation",
        "(revision IS NOT NULL) = (reason IS NOT DISTINCT FROM 'stale_revision')")
    _checks(
        "kind IN ('dispute', 'forget', 'stop', 'correction')",
        "reason IS NULL OR (kind IN ('dispute', 'forget') AND reason = 'no_such_claim') "
        f"OR (kind = 'stop' AND reason IN ({_STOPS})) "
        "OR (kind = 'correction' AND reason IN ('no_such_lesson', 'stale_revision'))")


def downgrade() -> None:
    if op.get_bind().exec_driver_sql(
        "SELECT EXISTS (SELECT FROM memory_operation WHERE kind = 'correction')"
    ).scalar_one():
        raise RuntimeError("recorded corrections must be removed before downgrade")
    _checks(
        "kind IN ('dispute', 'forget', 'stop')",
        "reason IS NULL OR (kind <> 'stop' AND reason = 'no_such_claim') "
        f"OR (kind = 'stop' AND reason IN ({_STOPS}))")
    op.drop_constraint("ck_memory_operation_revision", "memory_operation", type_="check")
    op.drop_column("memory_operation", "revision")
    op.execute(_ASK.replace("who_called", ""))
    for table, _ in _NAMED:
        op.execute(f"DROP TRIGGER operator_is_mains ON {table}")
    op.execute("DROP FUNCTION nora_operator_is_mains()")
    for right, thing in _RIGHTS:
        op.execute(f"REVOKE {right} ON {thing} FROM {_OPENER}")
