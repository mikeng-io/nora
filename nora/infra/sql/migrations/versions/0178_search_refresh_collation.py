"""Let a trigger's search refresh use its indexes.

`TG_TABLE_NAME` is a `name`, whose collation is "C". As an argument it set the collation of every
comparison inside the refresh, so no index matched and each write scanned four whole tables.
"""

from __future__ import annotations

from alembic import op

revision = "0178_search_refresh_collation"
down_revision = "0177_learned_skills"
branch_labels = None
depends_on = None

_SYNC = """
CREATE OR REPLACE FUNCTION nora_graph_search_sync() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            old_id text;
            new_id text;
            new_unit text;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            IF TG_OP <> 'DELETE' THEN
                new_id := to_jsonb(NEW) ->> TG_ARGV[0];
                new_unit := NEW.unit;
            END IF;
            IF TG_OP <> 'INSERT' THEN
                old_id := to_jsonb(OLD) ->> TG_ARGV[0];
                IF (old_id, OLD.unit) IS DISTINCT FROM (new_id, new_unit) THEN
                    PERFORM nora_graph_search_refresh(OLD.unit, old_id, {table});
                END IF;
            END IF;
            PERFORM nora_graph_search_refresh(new_unit, new_id, {table});
            RETURN NULL;
        END
        $$
"""
_EPISODE_SYNC = """
CREATE OR REPLACE FUNCTION nora_episode_search_sync() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            current_build bigint;
            target text;
            target_unit text;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            current_build := (SELECT id FROM rollup_build WHERE status = 'current');
            IF TG_OP <> 'DELETE' THEN
                IF NEW.build_id IS DISTINCT FROM current_build THEN RETURN NULL; END IF;
                target := NEW.graph_id;
                target_unit := NEW.unit;
            END IF;
            IF TG_OP <> 'INSERT' THEN
                IF OLD.build_id IS DISTINCT FROM current_build THEN RETURN NULL; END IF;
                PERFORM nora_graph_search_refresh(OLD.unit, OLD.graph_id, {table});
            END IF;
            IF target IS NOT NULL THEN
                PERFORM nora_graph_search_refresh(target_unit, target, {table});
            END IF;
            RETURN NULL;
        END
        $$
"""


def _install(table: str) -> None:
    for function in (_SYNC, _EPISODE_SYNC):
        op.get_bind().exec_driver_sql(function.replace("{table}", table))


def upgrade() -> None:
    _install('TG_TABLE_NAME::text COLLATE "default"')


def downgrade() -> None:
    _install("TG_TABLE_NAME")
