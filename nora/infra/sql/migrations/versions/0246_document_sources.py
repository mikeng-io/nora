"""Keep what each revision of a document was made from, and let the search of the graph know it.

What was written before stays without: nothing can tell it now, and it stays with the people of its
room. No stored text or search row is changed.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0246_document_sources"
down_revision = "0245_computer_session_rooms"
branch_labels = None
depends_on = None

#: The document as the search indexes it, open where all that its revisions were made from is.
_IMAGE = """
CREATE OR REPLACE FUNCTION nora_document_image(p_unit text, p_id text) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT to_jsonb(o) || jsonb_build_object(
        'origin_room', d.platform || ':' || d.conversation_id,{lineage}
        'document', concat_ws(E'\\n',
            d.id || ' revision ' || r.revision,
            r.title,
            (SELECT string_agg(node #>> '{{props,title}}', ' / ' ORDER BY ord)
             FROM jsonb_path_query(r.spec, 'strict $.root.** ? (@.type() == "object" && @.type == "Section")')
                  WITH ORDINALITY AS headings(node, ord)),
            left(jsonb_path_query_first(r.spec,
                'strict $.root.** ? (@.type() == "object" && @.type == "Markdown")') #>> '{{props,text}}', 400)
        )
    )
    FROM nora_act_outcome o JOIN nora_act a ON o.act_id = a.id
    JOIN documents d ON d.id = substring(a.destination FROM
        '^document:([a-f0-9]{{8}}-[a-f0-9]{{4}}-[a-f0-9]{{4}}-[a-f0-9]{{4}}-[a-f0-9]{{12}})$')::uuid
    JOIN LATERAL (SELECT * FROM document_revision WHERE document_id = d.id
                  ORDER BY revision DESC LIMIT 1) r ON true
    WHERE o.unit = p_unit AND o.graph_id = p_id AND a.executor = 'document.write'
      AND o.verdict = 'done' AND (nora_document_anchor(a.destination)).graph_id = p_id
      AND coalesce((SELECT state FROM document_state WHERE document_id = d.id
                    ORDER BY id DESC LIMIT 1), 'active') = 'active'
$$
"""  # noqa: E501 -- the function as it stands in the database
_LINEAGE = """
        'lineage', (
            SELECT coalesce(jsonb_agg(DISTINCT entry), o.lineage) FROM (
                SELECT jsonb_path_query(o.lineage, CASE jsonb_typeof(o.lineage)
                    WHEN 'array' THEN '$[*]'::jsonpath ELSE '$.*[*]'::jsonpath END)
                UNION ALL
                SELECT jsonb_array_elements(every.sources) FROM document_revision every
                WHERE every.document_id = d.id AND every.sources IS NOT NULL
            ) AS held(entry)),"""


@contextmanager
def _giving_up_soon() -> Iterator[None]:
    """The running Nora writes this table: be tried again rather than hold it up."""
    timeout = op.get_bind().exec_driver_sql("SHOW lock_timeout").scalar_one()
    op.execute("SET LOCAL lock_timeout = '750ms'")
    yield
    op.get_bind().exec_driver_sql("SELECT set_config('lock_timeout', %s, true)", (timeout,))


@_giving_up_soon()
def upgrade() -> None:
    op.add_column("document_revision", sa.Column("sources", pg.JSONB))
    op.create_check_constraint(
        "ck_document_revision_sources", "document_revision",
        "sources IS NULL OR jsonb_typeof(sources) = 'array'", postgresql_not_valid=True)
    op.get_bind().exec_driver_sql(_IMAGE.format(lineage=_LINEAGE))


@_giving_up_soon()
def downgrade() -> None:
    op.get_bind().exec_driver_sql(_IMAGE.format(lineage=""))
    op.drop_constraint("ck_document_revision_sources", "document_revision")
    op.drop_column("document_revision", "sources")
