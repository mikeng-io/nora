"""A database login of its own for each process (docs/design/security/credential-custody.md).

Each reads and writes rows. None changes the schema or writes `row_history`, of which they only
let go what a dropped table left. Of the custody of outside credentials each has what its part
says. The login that migrates is another."""

from __future__ import annotations

import json
import secrets
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url

from nora.infra.sql.engine import create_sync_engine

#: Which role of the custody each process has; most have none.
PROCESSES: dict[str, str | None] = {
    "main": "nora_credential_opener",
    "door": "nora_credential_door",
    "presence": None,
    "analytics": None,
    "signal_bridge": None,
    "discord_bridge": None,
    "whatsapp_bridge": None,
    "instagram_bridge": None,
    "telegram_bridge": None,
}

#: `nora_process` is what they share. The default privileges are for what later migrations add, as
#: the login that owns the tables now.
_RIGHTS = """
    GRANT USAGE ON SCHEMA public TO nora_process;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO nora_process;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO nora_process;
    DO $$
    DECLARE owner name := (SELECT tableowner FROM pg_tables
                            WHERE schemaname = 'public' AND tablename = 'alembic_version');
    BEGIN
        EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
                       'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO nora_process', owner);
        EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
                       'GRANT USAGE, SELECT ON SEQUENCES TO nora_process', owner);
    END $$;
    -- Only the roles of the custody reach these.
    REVOKE ALL ON connection, credential, credential_event, host_connection FROM nora_process;
    -- A trigger writes the first with its owner's rights, a migration the second.
    REVOKE INSERT, UPDATE, DELETE ON row_history, alembic_version FROM nora_process;
    -- Only these two carry out what somebody asked for, and nobody deletes it.
    REVOKE INSERT, UPDATE, DELETE ON managed_operation FROM nora_process;
    GRANT INSERT, UPDATE ON managed_operation TO nora_credential_door, nora_credential_opener;
    -- The main process alone writes a setting. The door asks for one and switches a feature, and
    -- names neither what became of it, nor when, nor which change is the newest.
    REVOKE INSERT, UPDATE, DELETE ON setting, setting_request, feature_change FROM nora_process;
    GRANT INSERT, UPDATE, DELETE ON setting TO nora_credential_opener;
    GRANT INSERT, UPDATE ON setting_request TO nora_credential_opener;
    GRANT INSERT ON feature_change TO nora_credential_opener;
    GRANT INSERT (person_id, id, name, value, seen) ON setting_request TO nora_credential_door;
    GRANT INSERT (id, person_id, feature, turned_on) ON feature_change TO nora_credential_door;
    -- What happened is not written again, and nobody names another as who wrote it.
    REVOKE UPDATE, DELETE ON audit_log_target, audit_log_count, audit_log_usage FROM nora_process;
    REVOKE INSERT, UPDATE, DELETE ON service_instance, audit_log FROM nora_process;
    GRANT INSERT (id, service, version), UPDATE (last_sign_at, ended_at)
        ON service_instance TO nora_process;
    GRANT INSERT (id, ended_at, duration_ms, kind, status, status_code, error_type, cause, actor,
                  person_id, service_instance_id, unit_id, room_id, unplaced, parent_id, pass_id,
                  trace_id, span_id),
          UPDATE (ended_at, duration_ms, status, status_code, error_type, taken_up_by_id)
        ON audit_log TO nora_process;
"""

#: The server quotes the names and gets no password, only what it checks one with. The right to
#: connect is each login's: every database of the server shares the groups. A grant holds its role
#: until the end, so the roles come last and always in this order.
_LOGINS = """
DO $$
DECLARE
    login record;
    role text;
BEGIN
    FOR login IN SELECT * FROM jsonb_to_recordset(current_setting('nora.logins')::jsonb)
                          AS made(name text, checked text, custody text) LOOP
        EXECUTE format(
            '%s ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS '
            'PASSWORD %L',
            CASE WHEN to_regrole(quote_ident(login.name)) IS NULL THEN 'CREATE' ELSE 'ALTER' END,
            login.name, login.checked);
        EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), login.name);
    END LOOP;
    FOREACH role IN ARRAY ARRAY['nora_process', 'nora_credential_door', 'nora_credential_opener']
    LOOP
        FOR login IN SELECT * FROM jsonb_to_recordset(current_setting('nora.logins')::jsonb)
                              AS made(name text, checked text, custody text)
                      WHERE role IN ('nora_process', custody) LOOP
            EXECUTE format('GRANT %I TO %I', role, login.name);
        END LOOP;
    END LOOP;
END $$
"""


class LoginsExistError(RuntimeError):
    """The logins are there. New passwords would shut out what runs with the old ones."""


def make_process_logins(url: str, *, renew: bool = False) -> dict[str, str]:
    """Make every login over a connection of the schema's owner who may make roles, and answer each
    process's database address, with a new password that is kept nowhere."""
    address = make_url(url)
    passwords = {process: secrets.token_urlsafe(32) for process in PROCESSES}
    logins = {process: f"{address.database}_{process}" for process in PROCESSES}
    engine = create_sync_engine(url)
    try:
        with engine.begin() as conn:
            known = conn.scalars(text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names)"),
                                 {"names": list(logins.values())}).all()
            if known and not renew:
                raise LoginsExistError(", ".join(sorted(known)))
            driver: Any = conn.connection.driver_connection
            made = [{"name": logins[process], "custody": custody,
                     "checked": driver.pgconn.encrypt_password(
                         passwords[process].encode(), logins[process].encode(),
                         b"scram-sha-256").decode()}
                    for process, custody in PROCESSES.items()]
            conn.execute(text("SELECT set_config('nora.logins', :made, true)"),
                         {"made": json.dumps(made)})
            conn.execute(text(_RIGHTS))
            conn.execute(text(_LOGINS))
    finally:
        engine.dispose()
    return {process: address.set(username=logins[process], password=password)
            .render_as_string(hide_password=False) for process, password in passwords.items()}
