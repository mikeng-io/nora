"""Let a group be erased whole: the record of an erasing under way, the one way past the triggers
that refuse a DELETE on append-only tables, no other unit's reading retired by it, and another
unit's entry of the audit log left standing without its room. No row is changed."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0241_unit_erasure"
down_revision = "0240_audit_log"
branch_labels = None
depends_on = None

# A row goes only while its own unit is being erased, by the login that owns the tables, in a
# transaction that says so. A row without a unit is known by its room or its computer. The schemas
# are named because a temporary table of the same name would be read first.
_ERASING = """
CREATE FUNCTION public.nora_erasing(of_unit text, VARIADIC places text[]) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.unit_erasure e
        JOIN pg_catalog.pg_class c ON c.oid = 'public.unit_erasure'::regclass
                                  AND pg_catalog.pg_get_userbyid(c.relowner) = current_user
        WHERE e.slug = current_setting('nora.erasing_unit', true)
          AND CASE WHEN of_unit IS NULL THEN places && e.names ELSE of_unit = e.slug END)
$$
"""


# A message that is deleted retires every reading it was read for, whoever's. The unit's own went
# before its messages; another's stands on what that unit knows, and each row would be looked for.
_RETIRES = """                IF TG_OP = 'DELETE' THEN
                    PERFORM extraction_retire(OLD.id);"""
_RETIRES_BUT_FOR_THIS = """                IF TG_OP = 'DELETE' THEN
                    IF EXISTS (SELECT 1 FROM public.unit_erasure e
                               JOIN pg_catalog.pg_class c
                                 ON c.oid = 'public.unit_erasure'::regclass
                                AND pg_catalog.pg_get_userbyid(c.relowner) = current_user
                               WHERE e.slug = current_setting('nora.erasing_unit', true)) THEN
                        RETURN OLD;
                    END IF;
                    PERFORM extraction_retire(OLD.id);"""


# An entry says the unit its room was in at that moment. Where the room is another's since and goes
# with that one, the entry stays and loses the room. Every other deletion of a room is refused.
_WITH_ROOM = "NEW.unit_id, NEW.room_id,", "OLD.unit_id, OLD.room_id,"
_WITHOUT_ROOM = "NEW.unit_id,", "OLD.unit_id,"
_A_PERSON = "OR NEW.person_id IS NOT NULL AND"
_A_ROOM = f"""OR NEW.room_id IS DISTINCT FROM OLD.room_id AND NOT (by_owner AND NEW.room_id IS NULL
          AND public.nora_erasing(current_setting('nora.erasing_unit', true), ''))
       {_A_PERSON}"""


def _entry_loses_room(on_delete: str) -> None:
    op.execute("ALTER TABLE audit_log DROP CONSTRAINT audit_log_room_fkey, "
               "ADD CONSTRAINT audit_log_room_fkey FOREIGN KEY (room_id) REFERENCES room (id)"
               f"{on_delete}")


def _replace(function: str, before: str, after: str) -> None:
    written = op.get_bind().scalar(
        sa.text("SELECT pg_get_functiondef(CAST(:name AS regprocedure))"),
        {"name": f"public.{function}()"})
    if written.count(before) != 1:
        raise RuntimeError(f"{function}() is not as an earlier migration left it")
    op.get_bind().exec_driver_sql(written.replace(before, after))


def _acts(erasable: str) -> str:
    return f"""
        CREATE OR REPLACE FUNCTION nora_refuse_act_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            {erasable}
            RAISE EXCEPTION USING MESSAGE = TG_TABLE_NAME || ' is append-only',
                ERRCODE = 'check_violation';
        END;
        $$"""


def _computer(table: str, erasable: str) -> str:
    return f"""
        CREATE OR REPLACE FUNCTION {table}_refuse_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'TRUNCATE' AND current_setting('nora.row_history', true) = 'off' THEN
                RETURN NULL;
            END IF;
            {erasable}
            RAISE EXCEPTION USING
                MESSAGE = '{table} is append-only: ' || TG_OP || ' refused',
                ERRCODE = 'insufficient_privilege';
        END
        $$"""


def _may(unit: str, *places: str) -> str:
    return (f"IF TG_OP = 'DELETE' THEN IF public.nora_erasing({', '.join((unit, *places))}) THEN "
            "RETURN OLD; END IF; END IF;")


# What became of an act says no unit where it was written before every row did. The act does.
_OF_ITS_ACT = """
            IF TG_OP = 'DELETE' AND TG_TABLE_NAME = 'nora_act_outcome' THEN
                IF OLD.unit IS NULL AND EXISTS (
                    SELECT 1 FROM public.nora_act a WHERE a.id = to_jsonb(OLD)->>'act_id'
                    AND public.nora_erasing(a.unit, a.origin_room)) THEN
                    RETURN OLD;
                END IF;
            END IF;"""


def upgrade() -> None:
    op.execute("""
        CREATE TABLE unit_erasure (
            id uuid PRIMARY KEY DEFAULT uuidv7(),
            slug text NOT NULL CONSTRAINT unit_erasure_slug_key UNIQUE,
            names text[] NOT NULL,
            rooms text[] NOT NULL,
            chats text[] NOT NULL,
            guilds text[] NOT NULL,
            keys text[] NOT NULL,
            handles text[] NOT NULL,
            stretches jsonb NOT NULL,
            spelled jsonb NOT NULL,
            doubled text[] NOT NULL,
            echoes jsonb NOT NULL,
            hashes text[] NOT NULL DEFAULT '{}',
            erased bigint NOT NULL DEFAULT 0,
            begun_at timestamptz NOT NULL DEFAULT now()
        )""")
    op.execute("""
        DO $$ BEGIN
            IF to_regrole('nora_process') IS NOT NULL THEN
                REVOKE INSERT, UPDATE, DELETE ON unit_erasure FROM nora_process;
            END IF;
        END $$""")
    op.execute(_ERASING)
    _replace("extraction_source_changed", _RETIRES, _RETIRES_BUT_FOR_THIS)
    for before, after in (*zip(_WITH_ROOM, _WITHOUT_ROOM, strict=True), (_A_PERSON, _A_ROOM)):
        _replace("audit_log_keeps_what_happened", before, after)
    _entry_loses_room(" ON DELETE SET NULL")
    op.execute(_acts(_may("OLD.unit", "to_jsonb(OLD)->>'origin_room'") + _OF_ITS_ACT))
    room = "OLD.platform || ':' || OLD.conversation_id"
    op.execute(_computer("computer_events", _may("OLD.unit", "OLD.scope", room)))
    op.execute(_computer("computer_exports", _may("NULL", "OLD.scope", room)))


def downgrade() -> None:
    _entry_loses_room("")
    for before, after in ((_A_ROOM, _A_PERSON), *zip(_WITHOUT_ROOM, _WITH_ROOM, strict=True)):
        _replace("audit_log_keeps_what_happened", before, after)
    _replace("extraction_source_changed", _RETIRES_BUT_FOR_THIS, _RETIRES)
    op.execute(_acts(""))
    op.execute(_computer("computer_events", ""))
    op.execute(_computer("computer_exports", ""))
    op.execute("DROP FUNCTION public.nora_erasing(text, text[])")
    op.execute("DROP TABLE unit_erasure")
