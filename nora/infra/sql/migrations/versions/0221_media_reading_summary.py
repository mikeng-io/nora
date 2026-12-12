"""Share the bounded reading summary and keep its indexed text current."""

from alembic import op

revision = "0221_media_reading_summary"
down_revision = "0220_room_roster"
branch_labels = None
depends_on = None

_ORIGINAL = """
    SELECT jsonb_build_object(
        'title', coalesce(p_object->>'title', ''),
        'description', coalesce(p_object->>'description', '')
    )
"""
_SUMMARY = r"""
    SELECT jsonb_build_object(
        'title', coalesce(p_object->>'title', ''),
        'description', concat_ws(E'\n', summary, caveat),
        'summary', coalesce(summary, ''),
        'caveat', coalesce(caveat, '')
    )
    FROM (SELECT
        coalesce(nullif(p_object->>'description', ''),
            CASE WHEN length(p_object->>'content') > 1000
                THEN left(p_object->>'content', 1000) || '…'
                ELSE nullif(p_object->>'content', '') END) AS summary,
        nullif(p_object->'provenance'->>'media_caveat', '') AS caveat
    ) AS reading
"""


def _replace_reading(projection: str, updated_columns: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION nora_media_reading_of(p_object jsonb) RETURNS jsonb
        LANGUAGE sql IMMUTABLE AS $$
            {projection}
        $$;
        CREATE OR REPLACE TRIGGER graph_search_media_reading
        AFTER INSERT OR UPDATE OF {updated_columns} ON media_objects
        FOR EACH ROW EXECUTE FUNCTION nora_media_reading_search_sync()
    """)
    # Refresh through the index owner so existing bytes vectors survive a wording change.
    op.execute("""
        DO $$
        DECLARE changed record;
        BEGIN
            FOR changed IN
                SELECT gs.unit, gs.graph_id
                FROM graph_search gs
                JOIN media_item mi ON mi.unit = gs.unit AND mi.graph_id = gs.graph_id
                JOIN media_objects mo ON mo.sha256 = mi.sha256
                WHERE gs.table_name = 'media_item' AND gs.text IS DISTINCT FROM coalesce(
                    nora_graph_search_text(to_jsonb(mi) || nora_media_reading_of(to_jsonb(mo)),
                                           ARRAY['title', 'description']), '')
            LOOP
                PERFORM nora_graph_search_refresh(changed.unit, changed.graph_id, 'media_item');
            END LOOP;
        END
        $$
    """)


def upgrade() -> None:
    _replace_reading(_SUMMARY, "title, description, content, provenance")


def downgrade() -> None:
    _replace_reading(_ORIGINAL, "title, description")
