"""Let the search and history triggers use their indexes.

`TG_TABLE_NAME` is a `name`, whose collation is "C". As an argument it set the collation of every
comparison inside the search refresh, so no index matched and each write scanned four whole tables.
Compared with `row_history.table_name`, it kept the open version's index from its first column.
"""

from __future__ import annotations

from alembic import op

revision = "0180_search_refresh_collation"
down_revision = "0179_direct_line_owner"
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


_BARE = "TG_TABLE_NAME"
_INDEXABLE = 'TG_TABLE_NAME::text COLLATE "default"'


def _install(before: str, after: str) -> None:
    bind = op.get_bind()
    for function in (_SYNC, _EPISODE_SYNC):
        bind.exec_driver_sql(function.replace("{table}", after))
    # Edited in place: a backfill's copy keeps its own clock in this function.
    body = bind.exec_driver_sql(
        "SELECT pg_get_functiondef('public.nora_row_history'::regproc)",
    ).scalar_one()
    old, new = (f"table_name = {name} AND row_key" for name in (before, after))
    if body.count(old) != 2:
        raise RuntimeError("nora_row_history doesn't close a version the way this revision expects")
    bind.exec_driver_sql(body.replace(old, new))


def upgrade() -> None:
    _install(_BARE, _INDEXABLE)


def downgrade() -> None:
    _install(_INDEXABLE, _BARE)
