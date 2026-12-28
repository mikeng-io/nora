"""Let a group be erased whole: the record of an erasing under way, the one way past the triggers
that refuse a DELETE on append-only tables, and no other unit's reading retired by it. No row is
changed."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0240_unit_erasure"
down_revision = "0239_generated_ids"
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


def _replace(before: str, after: str) -> None:
    written = op.get_bind().scalar(sa.text(
        "SELECT pg_get_functiondef('public.extraction_source_changed()'::regprocedure)"))
    if written.count(before) != 1:
        raise RuntimeError("extraction_source_changed() is not as an earlier migration left it")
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
    _replace(_RETIRES, _RETIRES_BUT_FOR_THIS)
    op.execute(_acts(_may("OLD.unit", "to_jsonb(OLD)->>'origin_room'")))
    room = "OLD.platform || ':' || OLD.conversation_id"
    op.execute(_computer("computer_events", _may("OLD.unit", "OLD.scope", room)))
    op.execute(_computer("computer_exports", _may("NULL", "OLD.scope", room)))


def downgrade() -> None:
    _replace(_RETIRES_BUT_FOR_THIS, _RETIRES)
    op.execute(_acts(""))
    op.execute(_computer("computer_events", ""))
    op.execute(_computer("computer_exports", ""))
    op.execute("DROP FUNCTION public.nora_erasing(text, text[])")
    op.execute("DROP TABLE unit_erasure")
