"""Find the rows that hold a word: an index of the words of each search row, and one of what a
claim is called. Neither changes a table, so nothing is rewritten, and a row that is forgotten
takes its words with it."""

from __future__ import annotations

from alembic import op

revision = "0243_graph_words"
down_revision = "0242_longer_room_notes"
branch_labels = None
depends_on = None

#: Letters and digits of the scripts that part their words, and those that write them in a row.
_PARTED = "0-9a-zµß-ʯͰ-ԯ԰-෿ა-ჿḀ-ỿ가-힣"
_IN_A_ROW = "぀-ヿ㐀-䶿一-鿿豈-﫿฀-໿က-႟ក-៿𠀀-𲎯"

_FUNCTIONS = rf"""
CREATE FUNCTION nora_graph_words(body text, singles boolean) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT ARRAY(
        SELECT run[1] FROM regexp_matches(
            lower(body), '([0-9]+(?:[.:][0-9]+)+|[{_PARTED}]+)', 'g') run
        UNION ALL
        SELECT substr(run[1], at, 2) FROM regexp_matches(body, '([{_IN_A_ROW}]+)', 'g') run,
            generate_series(1, greatest(length(run[1]) - 1, 1)) at
        UNION ALL
        SELECT unnest(string_to_array(run[1], NULL))
        FROM regexp_matches(body, '([{_IN_A_ROW}]+)', 'g') run WHERE singles)
$$;
CREATE FUNCTION nora_graph_word_keys(unit text, room text, words text[]) RETURNS bigint[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT ARRAY(SELECT hashtextextended(
        word, hashtextextended(coalesce(room, ''), hashtextextended(unit, 0)))
        FROM unnest(words) word)
$$;
"""  # noqa: S608 -- fixed character ranges
_INDEXES = """
CREATE INDEX idx_graph_search_words ON graph_search USING gin (
    nora_graph_word_keys(unit, lineage_room, nora_graph_words(text, true))
) WITH (fastupdate = off);
CREATE INDEX idx_claim_called_words ON claim USING gin (
    nora_graph_word_keys(unit, nora_graph_lineage_room(lineage), nora_graph_words(
        COALESCE(title, '') || ' ' || COALESCE(NULLIF(attribute, 'other'), '') || ' ' ||
        COALESCE(value, ''), true))
) WITH (fastupdate = off);
-- Nothing plans by how the words are spread, and working that out would cut every text again.
ALTER INDEX idx_graph_search_words ALTER COLUMN 1 SET STATISTICS 0;
ALTER INDEX idx_claim_called_words ALTER COLUMN 1 SET STATISTICS 0;
"""


def upgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(_FUNCTIONS)
    bind.exec_driver_sql(_INDEXES)


def downgrade() -> None:
    op.execute("DROP INDEX idx_claim_called_words")
    op.execute("DROP INDEX idx_graph_search_words")
    op.execute("DROP FUNCTION nora_graph_word_keys(text, text, text[])")
    op.execute("DROP FUNCTION nora_graph_words(text, boolean)")
