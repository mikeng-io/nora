"""Synchronize graph search scope and serialize projection with revocation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.migrations.search_room_key import install_room_key, remove_room_key

revision = "0188_graph_search_scope"
down_revision = "0187_query_validate"
branch_labels = None
depends_on = None

_PLANES = (
    ("table_name", sa.Text), ("state", sa.Text), ("exposure", sa.Text),
    ("origin_room", sa.Text), ("identities", pg.ARRAY(sa.Text)),
    ("excluded_identities", pg.ARRAY(sa.Text)), ("lineage", pg.JSONB),
    ("occurred_at", sa.DateTime(timezone=True)), ("asserted_at", sa.DateTime(timezone=True)),
    ("valid_from", sa.DateTime(timezone=True)), ("valid_to", sa.DateTime(timezone=True)),
)

_SOURCES = {
    "messages": ("graph_id", "body"),
    "fetched_pages": ("graph_id", "url"),
    "social_item": ("graph_id", "caption", "alt_text"),
    "nora_pass_output": ("graph_id", "content"),
    "claim": ("id", "content"),
    "intention": ("id", "done_when", "holds_while", "drop_when"),
    "entity": ("id", "name", "aliases"),
}


def _predicate() -> None:
    op.execute("""
        CREATE FUNCTION nora_graph_visibility_lock(p_unit text, p_id text) RETURNS void
        LANGUAGE sql VOLATILE STRICT AS $$
            SELECT pg_advisory_xact_lock(hashtextextended(
                jsonb_build_array(p_unit, p_id)::text, 781507
            ))
        $$
    """)
    op.execute("""
        CREATE FUNCTION nora_graph_revoked(
            p_unit text, p_id text, p_source text DEFAULT NULL, p_key text DEFAULT NULL
        ) RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (
                SELECT FROM graph_restore_revocation o WHERE
                    (o.unit = p_unit AND o.key_kind = 'graph' AND o.key_value = p_id) OR
                    ((o.unit = p_unit OR o.unit = '' OR p_unit IS NULL) AND o.key_kind = p_source
                        AND o.key_value = p_key)
            ) OR EXISTS (
                SELECT FROM forget_request f
                 WHERE f.unit = p_unit AND f.state = 'live' AND f.targets @> ARRAY[p_id]
            ) OR EXISTS (
                SELECT FROM claim c WHERE c.unit = p_unit AND c.id = p_id
                   AND c.state = 'hidden'
            ) OR EXISTS (
                SELECT FROM messages m WHERE m.unit = p_unit AND m.graph_id = p_id AND (
                    m.hidden_at IS NOT NULL OR EXISTS (
                        SELECT FROM graph_restore_revocation o
                         WHERE (o.unit = p_unit OR o.unit = '') AND o.key_kind = 'messages'
                           AND o.key_value = m.id::text
                    )
                )
            )
        $$
    """)


def _projection() -> None:
    op.execute("""
        CREATE FUNCTION nora_graph_search_project(
            p_unit text, p_id text, p_source text, p_image jsonb, p_fields text[]
        ) RETURNS graph_search LANGUAGE sql STABLE AS $$
            SELECT jsonb_populate_record(NULL::graph_search, p_image || jsonb_build_object(
                'unit', p_unit, 'graph_id', p_id, 'table_name', p_source,
                'text', CASE
                    WHEN p_image->>'hidden_at' IS NULL
                     AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
                                  AND state = 'live')
                     AND NOT nora_graph_revoked(p_unit, p_id, p_source, p_image->>'id')
                    THEN nora_graph_search_text(p_image, p_fields)
                END
            ))
        $$
    """)
    cases = "\n".join(
        f"WHEN '{name}' THEN ARRAY[" + ", ".join(f"'{part}'" for part in fields) + "]"
        for name, fields in _SOURCES.items()
    )
    columns = ", ".join(name for name, _ in _PLANES)
    projected = ", ".join(f"candidate.{name}" for name, _ in _PLANES)
    sync_planes = ", ".join(f"{name} = excluded.{name}" for name, _ in _PLANES)
    old_planes = ", ".join(f"graph_search.{name}" for name, _ in _PLANES)
    new_planes = ", ".join(f"excluded.{name}" for name, _ in _PLANES)
    op.execute(f"""
        CREATE FUNCTION nora_graph_search_refresh(p_unit text, p_id text, p_source text)
        RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            parts text[];
            image jsonb;
            candidate graph_search;
        BEGIN
            IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            parts := CASE p_source {cases} ELSE NULL END;
            IF parts IS NOT NULL THEN
                EXECUTE format(
                    'SELECT to_jsonb(s) FROM %I s WHERE s.unit = $1 AND s.%I = $2',
                    p_source, parts[1]
                ) INTO image USING p_unit, p_id;
                candidate := nora_graph_search_project(p_unit, p_id, p_source,
                                                         image, parts[2:]);
            END IF;
            IF candidate.text IS NULL THEN
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
            ELSE
                INSERT INTO graph_search (unit, graph_id, text, {columns})
                VALUES (p_unit, p_id, candidate.text, {projected})
                ON CONFLICT (graph_id, unit) DO UPDATE SET
                    text = excluded.text, {sync_planes},
                    embedding = CASE WHEN graph_search.text = excluded.text
                                     THEN graph_search.embedding END,
                    embedding_model = CASE WHEN graph_search.text = excluded.text
                                           THEN graph_search.embedding_model END,
                    embedded_at = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embedded_at END,
                    embed_attempts = CASE WHEN graph_search.text = excluded.text
                                          THEN graph_search.embed_attempts ELSE 0 END,
                    embed_error = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embed_error END,
                    embed_input = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embed_input END
                WHERE (graph_search.text, {old_planes}) IS DISTINCT FROM
                      (excluded.text, {new_planes});
            END IF;
        END
        $$
    """)  # noqa: S608 -- identifiers come from frozen migration tables and fields


def _triggers() -> None:
    op.execute("""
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
                    PERFORM nora_graph_search_refresh(OLD.unit, old_id, TG_TABLE_NAME);
                END IF;
            END IF;
            PERFORM nora_graph_search_refresh(new_unit, new_id, TG_TABLE_NAME);
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE FUNCTION nora_graph_search_evict_forgotten() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            target_id text;
        BEGIN
            FOR target_id IN SELECT DISTINCT unnest(NEW.targets) ORDER BY 1 LOOP
                PERFORM nora_graph_visibility_lock(NEW.unit, target_id);
                DELETE FROM graph_search WHERE graph_id = target_id AND unit = NEW.unit;
            END LOOP;
            RETURN NULL;
        END
        $$
    """)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    for name, column_type in _PLANES:
        op.add_column("graph_search", sa.Column(name, column_type))
    config = op.get_context().config
    if config is not None and config.attributes.get("prepare_search_room_key"):
        # The first writer using the new planes must also populate the room key.
        install_room_key(op.get_bind())
    op.create_table(
        "graph_restore_revocation",
        sa.Column("unit", sa.Text, primary_key=True),
        sa.Column("key_kind", sa.Text, primary_key=True),
        sa.Column("key_value", sa.Text, primary_key=True),
    )
    _predicate()
    _projection()
    _triggers()


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM graph_restore_revocation) OR "
        "EXISTS (SELECT FROM forget_request)"
    )):
        raise RuntimeError("downgrading would discard active graph search revocation guards")
    remove_room_key(op.get_bind())
    op.execute("DROP FUNCTION IF EXISTS nora_graph_lineage_room(jsonb)")
    op.execute("DROP FUNCTION nora_graph_search_evict_forgotten()")
    op.execute("""
        CREATE OR REPLACE FUNCTION nora_graph_search_sync() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            old_id text;
            new_id text;
            new_unit text;
            new_text text;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN
                RETURN NULL;
            END IF;
            IF TG_OP <> 'DELETE' THEN
                new_id := to_jsonb(NEW) ->> TG_ARGV[0];
                new_unit := NEW.unit;
            END IF;
            IF TG_OP <> 'INSERT' THEN
                old_id := to_jsonb(OLD) ->> TG_ARGV[0];
                IF old_id IS NOT NULL AND (old_id, OLD.unit) IS DISTINCT FROM (new_id, new_unit)
                THEN
                    DELETE FROM graph_search WHERE graph_id = old_id AND unit = OLD.unit;
                END IF;
            END IF;
            IF new_id IS NULL THEN
                RETURN NULL;
            END IF;
            new_text := nora_graph_search_text(to_jsonb(NEW), TG_ARGV[1:TG_NARGS-1]);
            IF new_text IS NULL THEN
                DELETE FROM graph_search WHERE graph_id = new_id AND unit = NEW.unit;
            ELSE
                INSERT INTO graph_search (graph_id, unit, text) VALUES (new_id, NEW.unit, new_text)
                ON CONFLICT (graph_id, unit) DO UPDATE
                    SET text = EXCLUDED.text, embedding = NULL, embedding_model = NULL,
                        embedded_at = NULL, embed_attempts = 0,
                        embed_error = NULL, embed_input = NULL
                    WHERE graph_search.text IS DISTINCT FROM EXCLUDED.text;
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("DROP FUNCTION nora_graph_search_refresh(text, text, text)")
    op.execute("DROP FUNCTION nora_graph_search_project(text, text, text, jsonb, text[])")
    op.execute("DROP FUNCTION nora_graph_revoked(text, text, text, text)")
    op.execute("DROP FUNCTION nora_graph_visibility_lock(text, text)")
    op.drop_table("graph_restore_revocation")
    for name, _ in reversed(_PLANES):
        op.drop_column("graph_search", name)
