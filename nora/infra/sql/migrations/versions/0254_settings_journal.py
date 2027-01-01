"""Let only the main process write the journal's rows of a changed setting, which say who set it.
The public door may write in that table and could until now.

A price is another matter: the door changes one itself. No stored row changes."""

from __future__ import annotations

from alembic import op

revision = "0254_settings_journal"
down_revision = "0253_setting_writers"
branch_labels = None
depends_on = None

#: As `nora_connection_operation_is_mains`. The catalog is named in full: a login's own temporary
#: table of that name would come first.
_GUARD = """
CREATE FUNCTION nora_settings_operation_is_mains() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF ((TG_OP <> 'DELETE' AND NEW.kind IN ('change_settings', 'import_settings'))
        OR (TG_OP <> 'INSERT' AND OLD.kind IN ('change_settings', 'import_settings')))
        AND NOT pg_catalog.pg_has_role(current_user, 'nora_credential_opener', 'MEMBER')
        AND NOT pg_catalog.pg_has_role(current_user, (
            SELECT relowner FROM pg_catalog.pg_class WHERE oid = TG_RELID), 'MEMBER') THEN
        RAISE EXCEPTION 'the main process alone records who changed a setting'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$
"""


def upgrade() -> None:
    op.execute(_GUARD)
    op.execute("CREATE TRIGGER settings_operation_is_mains BEFORE INSERT OR UPDATE OR DELETE "
               "ON managed_operation FOR EACH ROW "
               "EXECUTE FUNCTION nora_settings_operation_is_mains()")


def downgrade() -> None:
    op.execute("DROP TRIGGER settings_operation_is_mains ON managed_operation")
    op.execute("DROP FUNCTION nora_settings_operation_is_mains()")
