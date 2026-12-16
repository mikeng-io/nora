"""Keep an intention's sentence and index its most recent endings."""

import sqlalchemy as sa
from alembic import op

revision = "0222_intention_content"
down_revision = "0221_media_reading_summary"
branch_labels = None
depends_on = None


def _projection(fields: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION nora_graph_search_project(
            p_unit text, p_id text, p_source text, p_image jsonb, p_fields text[]
        ) RETURNS graph_search LANGUAGE sql STABLE AS $$
            SELECT jsonb_populate_record(NULL::graph_search, p_image || jsonb_build_object(
                'unit', p_unit, 'graph_id', p_id, 'table_name', p_source,
                'text', CASE
                    WHEN p_image->>'hidden_at' IS NULL
                     AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
                                  AND state = 'live')
                     AND NOT nora_graph_revoked(p_unit, p_id, p_source, p_image->>'id')
                    THEN nora_graph_search_text(p_image, {fields})
                END
            ))
        $$
    """)  # noqa: S608 -- the field expression is fixed by this migration.


def upgrade() -> None:
    op.add_column("intention", sa.Column("content", sa.Text))
    op.create_index(
        "idx_intention_settled", "intention", ["unit", sa.text("ended_at DESC"), "id"],
        postgresql_where=sa.text("state = 'ended'"),
    )
    _projection("CASE WHEN p_source = 'intention' AND NOT 'content' = ANY(p_fields) "
                "THEN array_prepend('content', p_fields) ELSE p_fields END")


def downgrade() -> None:
    _projection("p_fields")
    op.execute("SELECT nora_graph_visibility_hold()")
    op.execute("""
        SELECT nora_graph_search_refresh(unit, id, 'intention')
        FROM intention WHERE content IS NOT NULL
    """)
    op.drop_index("idx_intention_settled", table_name="intention")
    op.drop_column("intention", "content")
