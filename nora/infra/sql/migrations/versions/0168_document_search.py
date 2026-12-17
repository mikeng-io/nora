"""Project active documents through their first successful write outcome."""

from pathlib import Path

from alembic import op

revision = "0168_document_search"
down_revision = "0167_drop_excluded_identities"
branch_labels = None
depends_on = None

_SQL = Path(__file__).with_suffix(".sql")
# Keep the existing projection upsert and its embedding invalidation in one place.
_REFRESH = _SQL.with_name("0167_drop_excluded_identities.sql").read_text().split(
    "CREATE OR REPLACE FUNCTION nora_graph_search_refresh_before_media", 1,
)[0]
_REFRESH = _REFRESH[_REFRESH.index("CREATE OR REPLACE FUNCTION nora_graph_search_refresh_"):]


def _execute(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql.replace("%", "%%"))


def upgrade() -> None:
    definitions, triggers = _SQL.read_text().split("-- Attach", 1)
    _execute(definitions)
    _execute(_REFRESH.replace(
        "parts := CASE p_source",
        "parts := CASE p_source WHEN 'nora_act_outcome' THEN ARRAY['graph_id', 'document']",
    ).replace(
        "IF p_source IN (",
        "IF p_source = 'nora_act_outcome' THEN "
        "image := nora_document_image(p_unit, p_id); ELSIF p_source IN (",
    ))
    _execute(triggers)


def downgrade() -> None:
    _execute(_REFRESH)
    _execute("""
        DROP TRIGGER document_search ON document_revision;
        DROP TRIGGER document_search ON document_state;
        DROP TRIGGER document_search ON nora_act_outcome;
        DROP FUNCTION nora_document_sync();
        DELETE FROM graph_search WHERE table_name = 'nora_act_outcome';
        DROP FUNCTION nora_document_image(text, text);
        DROP FUNCTION nora_document_anchor(text);
        DROP INDEX idx_document_act_destination;
    """)
