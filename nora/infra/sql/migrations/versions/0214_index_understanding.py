"""Index exchanges and computed episodes instead of lone messages."""

from alembic import op

revision = "0214_index_understanding"
down_revision = "0213_graph_exchange"
branch_labels = None
depends_on = None

_PLANES = (
    "table_name", "state", "exposure", "origin_room", "identities", "excluded_identities",
    "lineage", "occurred_at", "asserted_at", "valid_from", "valid_to",
)

_SOURCES = {
    "graph_exchange": ("graph_id", "text"),
    "presence_stays": ("graph_id", "subject_id", "place_label", "valid_from", "valid_to"),
    "presence_trips": ("graph_id", "subject_id", "sequence", "valid_from", "valid_to"),
    "rollup_colocation": ("graph_id", "persons", "place_label", "valid_from", "valid_to"),
    "rollup_outing": (
        "graph_id", "persons", "place_label", "district", "city", "valid_from", "valid_to",
    ),
    "fetched_pages": ("graph_id", "url"),
    "social_item": ("graph_id", "caption", "alt_text"),
    "nora_pass_output": ("graph_id", "content"),
    "claim": ("id", "content"),
    "intention": ("id", "done_when", "holds_while", "drop_when"),
    "entity": ("id", "name", "aliases"),
}

_EPISODES = ("presence_stays", "presence_trips", "rollup_colocation", "rollup_outing")

_PREVIOUS_SOURCES = {
    "messages": ("graph_id", "body"),
    "fetched_pages": ("graph_id", "url"),
    "social_item": ("graph_id", "caption", "alt_text"),
    "nora_pass_output": ("graph_id", "content"),
    "claim": ("id", "content"),
    "intention": ("id", "done_when", "holds_while", "drop_when"),
    "entity": ("id", "name", "aliases"),
}


def _restore_before_exchange() -> None:
    cases = "\n".join(
        f"WHEN '{name}' THEN ARRAY[" + ", ".join(f"'{part}'" for part in fields) + "]"
        for name, fields in _PREVIOUS_SOURCES.items()
    )
    columns = ", ".join(_PLANES)
    projected = ", ".join(f"candidate.{plane}" for plane in _PLANES)
    sync_planes = ", ".join(f"{plane} = excluded.{plane}" for plane in _PLANES)
    old_planes = ", ".join(f"graph_search.{plane}" for plane in _PLANES)
    new_planes = ", ".join(f"excluded.{plane}" for plane in _PLANES)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION nora_graph_search_refresh_before_exchange(
            p_unit text, p_id text, p_source text
        ) RETURNS void LANGUAGE plpgsql VOLATILE AS $$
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


def _episode_image() -> None:
    op.execute("""
        CREATE FUNCTION nora_graph_episode_image(p_source text, p_unit text, p_id text)
        RETURNS jsonb LANGUAGE sql STABLE AS $$
            SELECT CASE p_source
            WHEN 'presence_stays' THEN (
                SELECT to_jsonb(s) || jsonb_build_object(
                    'place_label', coalesce((
                        SELECT place.label FROM presence_derived_places place
                        WHERE place.id = s.place_id AND place.unit = s.unit
                          AND NOT nora_graph_revoked(s.unit, place.graph_id)
                          AND place.excluded_identities <@ s.excluded_identities
                          AND place.lineage = s.lineage
                    ), 'unlabelled place')
                )
                FROM presence_stays s
                WHERE s.unit = p_unit AND s.graph_id = p_id
                  AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
                LIMIT 1
            )
            WHEN 'presence_trips' THEN (
                SELECT to_jsonb(s) FROM presence_trips s
                WHERE s.unit = p_unit AND s.graph_id = p_id
                  AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
                LIMIT 1
            )
            WHEN 'rollup_colocation' THEN (
                SELECT to_jsonb(s) FROM rollup_colocation s
                WHERE s.unit = p_unit AND s.graph_id = p_id
                  AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
                LIMIT 1
            )
            WHEN 'rollup_outing' THEN (
                SELECT to_jsonb(s) FROM rollup_outing s
                WHERE s.unit = p_unit AND s.graph_id = p_id
                  AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
                LIMIT 1
            )
            END
        $$
    """)


def _refresh_before_exchange() -> None:
    cases = "\n".join(
        f"WHEN '{name}' THEN ARRAY[" + ", ".join(f"'{part}'" for part in fields) + "]"
        for name, fields in _SOURCES.items() if name != "graph_exchange"
    )
    columns = ", ".join(_PLANES)
    projected = ", ".join(f"candidate.{plane}" for plane in _PLANES)
    sync_planes = ", ".join(f"{plane} = excluded.{plane}" for plane in _PLANES)
    old_planes = ", ".join(f"graph_search.{plane}" for plane in _PLANES)
    new_planes = ", ".join(f"excluded.{plane}" for plane in _PLANES)
    episodes = ", ".join(f"'{name}'" for name in _EPISODES)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION nora_graph_search_refresh_before_exchange(
            p_unit text, p_id text, p_source text
        ) RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            parts text[];
            image jsonb;
            candidate graph_search;
        BEGIN
            IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            parts := CASE p_source {cases} ELSE NULL END;
            IF parts IS NOT NULL THEN
                IF p_source IN ({episodes}) THEN
                    image := nora_graph_episode_image(p_source, p_unit, p_id);
                ELSE
                    EXECUTE format(
                        'SELECT to_jsonb(s) FROM %I s WHERE s.unit = $1 AND s.%I = $2',
                        p_source, parts[1]
                    ) INTO image USING p_unit, p_id;
                END IF;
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


def _visibility() -> None:
    # One hold orders a bulk projection against revocation; a lock per item fills the shared
    # lock table. Item locks take its shared side and the holder skips them.
    op.execute("""
        CREATE OR REPLACE FUNCTION nora_graph_visibility_lock(p_unit text, p_id text)
        RETURNS void LANGUAGE sql VOLATILE STRICT AS $$
            SELECT pg_advisory_xact_lock(hashtextextended(
                jsonb_build_array(p_unit, p_id)::text, 781507
            ))
            FROM (SELECT pg_advisory_xact_lock_shared(781507, 0)) AS every_item
            WHERE current_setting('nora.graph_visibility', true) IS DISTINCT FROM 'held'
        $$
    """)
    op.execute("""
        CREATE FUNCTION nora_graph_visibility_hold() RETURNS void LANGUAGE sql VOLATILE AS $$
            SELECT pg_advisory_xact_lock(781507, 0);
            SELECT set_config('nora.graph_visibility', 'held', true);
        $$
    """)


def _unhold_visibility() -> None:
    op.execute("DROP FUNCTION nora_graph_visibility_hold()")
    op.execute("""
        CREATE OR REPLACE FUNCTION nora_graph_visibility_lock(p_unit text, p_id text)
        RETURNS void LANGUAGE sql VOLATILE STRICT AS $$
            SELECT pg_advisory_xact_lock(hashtextextended(
                jsonb_build_array(p_unit, p_id)::text, 781507
            ))
        $$
    """)


def _episode_sync() -> None:
    op.execute("""
        CREATE FUNCTION nora_episode_search_sync() RETURNS trigger LANGUAGE plpgsql AS $$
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
                PERFORM nora_graph_search_refresh(OLD.unit, OLD.graph_id, TG_TABLE_NAME);
            END IF;
            IF target IS NOT NULL THEN
                PERFORM nora_graph_search_refresh(target_unit, target, TG_TABLE_NAME);
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE FUNCTION nora_episode_search_sync_build(p_build bigint)
        RETURNS void LANGUAGE plpgsql AS $$
        DECLARE
            source text;
            row record;
        BEGIN
            PERFORM nora_graph_visibility_hold();
            FOR source IN SELECT unnest(ARRAY[
                'presence_stays', 'presence_trips', 'rollup_colocation', 'rollup_outing'
            ]) LOOP
                EXECUTE format(
                    'DELETE FROM graph_search search WHERE search.table_name = %L '
                    'AND NOT EXISTS (SELECT FROM %I episode '
                    'WHERE episode.unit = search.unit '
                    'AND episode.graph_id = search.graph_id AND episode.build_id = %s)',
                    source, source, p_build
                );
                FOR row IN EXECUTE format(
                    'SELECT unit, graph_id FROM %I WHERE build_id = %s '
                    'AND unit IS NOT NULL AND graph_id IS NOT NULL ORDER BY unit, graph_id',
                    source, p_build
                ) LOOP
                    PERFORM nora_graph_search_refresh(row.unit, row.graph_id, source);
                END LOOP;
            END LOOP;
        END
        $$
    """)
    op.execute("""
        CREATE FUNCTION nora_episode_search_build_switch() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status = 'current' AND OLD.status IS DISTINCT FROM NEW.status THEN
                PERFORM nora_episode_search_sync_build(NEW.id);
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER episode_search_build_switch AFTER UPDATE OF status ON rollup_build
        FOR EACH ROW EXECUTE FUNCTION nora_episode_search_build_switch()
    """)
    for table in _EPISODES:
        op.execute(
            f"CREATE TRIGGER episode_search_sync AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION nora_episode_search_sync()"
        )


def upgrade() -> None:
    _visibility()
    op.execute("DROP TRIGGER graph_search_sync ON messages")
    op.execute("DELETE FROM graph_search WHERE table_name = 'messages'")
    _episode_image()
    _refresh_before_exchange()
    _episode_sync()
    # Live sessions keep 0188's lock, which skips the hold, until this commits:
    # a forget waits on its table instead, and evicts after the commit.
    op.execute("LOCK TABLE forget_request IN SHARE MODE")
    op.execute("""
        SELECT nora_episode_search_sync_build(id) FROM rollup_build WHERE status = 'current'
    """)


def downgrade() -> None:
    for table in _EPISODES:
        op.execute(f"DROP TRIGGER episode_search_sync ON {table}")
    op.execute("DROP TRIGGER episode_search_build_switch ON rollup_build")
    op.execute("DROP FUNCTION nora_episode_search_build_switch()")
    op.execute("DROP FUNCTION nora_episode_search_sync_build(bigint)")
    op.execute("DROP FUNCTION nora_episode_search_sync()")
    op.execute("DELETE FROM graph_search WHERE table_name IN "
               "('presence_stays', 'presence_trips', 'rollup_colocation', 'rollup_outing')")
    op.execute("DROP FUNCTION nora_graph_episode_image(text, text, text)")
    _restore_before_exchange()
    op.execute("""
        CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON messages
        FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id', 'body')
    """)
    op.execute("SELECT nora_graph_visibility_hold()")
    op.execute("""
        SELECT nora_graph_search_refresh(unit, graph_id, 'messages')
        FROM messages WHERE unit IS NOT NULL AND graph_id IS NOT NULL
    """)
    _unhold_visibility()
