"""One definition of a media item's reading, shared by the search trigger and the engine.

`nora_media_reading_of` presents a `media_objects` image as the reading's title
and description, both empty when there is none. `nora_media_reading` is the
head read through it. The search refresh and the engine's reads both use them.
"""

from alembic import op

revision = "0219_media_reading"
down_revision = "0218_presence_events"
branch_labels = None
depends_on = None

_PLANES = (
    "state", "exposure", "origin_room", "identities", "excluded_identities",
    "lineage", "occurred_at", "asserted_at", "valid_from", "valid_to",
)

_READING = """
CREATE FUNCTION nora_media_reading_of(p_object jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object(
        'title', coalesce(p_object->>'title', ''),
        'description', coalesce(p_object->>'description', '')
    )
$$;
CREATE FUNCTION nora_media_reading(p_sha256 text) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT nora_media_reading_of(
        (SELECT to_jsonb(mo) FROM media_objects mo WHERE mo.sha256 = p_sha256)
    )
$$;
"""

_SHARED_IMAGE = """
            SELECT to_jsonb(mi) || nora_media_reading(mi.sha256) INTO image
            FROM media_item mi
            WHERE mi.unit = p_unit AND mi.graph_id = p_id AND mi.state = 'live';"""

_JOINED_IMAGE = """
            SELECT to_jsonb(mi) || jsonb_build_object(
                'title', coalesce(mo.title, ''), 'description', coalesce(mo.description, '')
            ) INTO image
            FROM media_item mi
            LEFT JOIN media_objects mo ON mo.sha256 = mi.sha256
            WHERE mi.unit = p_unit AND mi.graph_id = p_id AND mi.state = 'live';"""


def _refresh(image: str) -> str:
    planes = ", ".join(_PLANES)
    values = ", ".join(f"candidate.{plane}" for plane in _PLANES)
    updates = ", ".join(f"{plane} = excluded.{plane}" for plane in _PLANES)
    return f"""
        CREATE OR REPLACE FUNCTION nora_graph_search_refresh(
            p_unit text, p_id text, p_source text
        ) RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            image jsonb;
            visible boolean;
            candidate graph_search;
        BEGIN
            IF p_source IS DISTINCT FROM 'media_item' THEN
                PERFORM nora_graph_search_refresh_before_media(p_unit, p_id, p_source);
                RETURN;
            END IF;
            IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);{image}
            visible := image IS NOT NULL
                AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
                            AND state = 'live')
                AND NOT nora_graph_revoked(p_unit, p_id, 'messages', image->>'message_id')
                AND NOT nora_media_revoked(p_unit, image->>'sha256');
            IF NOT visible THEN
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
                RETURN;
            END IF;
            candidate := nora_graph_search_project(
                p_unit, p_id, p_source, image, ARRAY['title', 'description']
            );
            INSERT INTO graph_search (unit, graph_id, table_name, text, {planes})
            VALUES (p_unit, p_id, p_source, coalesce(candidate.text, ''), {values})
            ON CONFLICT (graph_id, unit) DO UPDATE SET
                text = excluded.text, {updates},
                embedding = CASE WHEN graph_search.embed_input = 'bytes'
                                 THEN graph_search.embedding END,
                embedding_model = CASE WHEN graph_search.embed_input = 'bytes'
                                       THEN graph_search.embedding_model END,
                embedded_at = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embedded_at END,
                embed_attempts = CASE WHEN graph_search.embed_input = 'bytes'
                                      THEN graph_search.embed_attempts ELSE 0 END,
                embed_error = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embed_error END,
                embed_input = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embed_input END;
        END
        $$
    """  # noqa: S608 -- fixed migration column names


def upgrade() -> None:
    op.execute(_READING)
    op.execute(_refresh(_SHARED_IMAGE))


def downgrade() -> None:
    op.execute(_refresh(_JOINED_IMAGE))
    op.execute("DROP FUNCTION nora_media_reading(text)")
    op.execute("DROP FUNCTION nora_media_reading_of(jsonb)")
