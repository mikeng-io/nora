"""Let only the main process write a setting, and only it and the public door ask for one or switch
a feature. Every login with a part in `nora_process`, a bridge too, could until now.

The door ends its own request that waited too long, so it does that through a function and has no
right to change one. No stored row changes."""

from __future__ import annotations

from alembic import op

revision = "0253_setting_writers"
down_revision = "0252_operator_at_the_door"
branch_labels = None
depends_on = None

_DOOR, _OPENER = "nora_credential_door", "nora_credential_opener"
_TABLES = "setting, setting_request, feature_change"
#: The door names neither what became of a request, nor when, nor which switch is the newest.
_RIGHTS = (
    ("INSERT, UPDATE, DELETE", "setting", _OPENER),
    ("INSERT (person_id, id, name, value, seen)", "setting_request", _DOOR),
    ("INSERT, UPDATE", "setting_request", _OPENER),
    ("INSERT (id, person_id, feature, turned_on)", "feature_change", _DOOR),
    ("INSERT", "feature_change", _OPENER),
)

_END = "nora_end_late_setting_request(text, uuid)"
#: It runs as its owner, so the guard on the table sees the owner: who called is the login of the
#: session, as in `nora_ask_connection`.
_FUNCTION = """
CREATE FUNCTION nora_end_late_setting_request(p_person text, p_id uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF p_person = 'operator:host'
        AND NOT pg_catalog.pg_has_role(session_user, 'the_main_process', 'MEMBER')
        AND NOT pg_catalog.pg_has_role(session_user, current_user, 'MEMBER') THEN
        RAISE EXCEPTION 'the main process alone ends what the operator asked'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE setting_request SET state = 'undone'
     WHERE person_id = p_person AND id = p_id AND state = 'asked'
       AND asked_at < clock_timestamp() - interval '30 seconds';
END
$$
""".replace("the_main_process", _OPENER)

#: `nora_process` has rights only where the host made logins, and gets none back elsewhere.
_AS_BEFORE = f"""
DO $$ BEGIN
    IF has_table_privilege('nora_process', 'setting', 'SELECT') THEN
        GRANT INSERT, UPDATE, DELETE ON {_TABLES} TO nora_process;
    END IF;
END $$
"""


def upgrade() -> None:
    op.execute(_FUNCTION)
    op.execute(f"REVOKE ALL ON FUNCTION {_END} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_END} TO {_DOOR}, {_OPENER}")
    op.execute(f"REVOKE INSERT, UPDATE, DELETE ON {_TABLES} FROM nora_process")
    for right, table, roles in _RIGHTS:
        op.execute(f"GRANT {right} ON {table} TO {roles}")


def downgrade() -> None:
    for right, table, roles in _RIGHTS:
        op.execute(f"REVOKE {right} ON {table} FROM {roles}")
    op.execute(_AS_BEFORE)
    op.execute(f"DROP FUNCTION {_END}")
