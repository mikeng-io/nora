"""Find the rows that hold a word: an index of the words of each search row, and one of what a
claim is called. Neither changes a table, so nothing is rewritten, and a row that is forgotten
takes its words with it."""

from __future__ import annotations

from alembic import op

revision = "0244_graph_words"
down_revision = "0243_before_the_graph"
branch_labels = None
depends_on = None

# Ranges are written as escapes, because letters that look alike are not the same character.
#: Letters, digits and marks of the scripts that part their words: Latin, Greek and Cyrillic with
#: their extensions, Hebrew, Arabic, the scripts of India, Georgian.
_PARTED = (r"0-9a-z\u00b5\u00df-\u00f6\u00f8-\u02af\u0300-\u0588\u0591-\u05f2\u0620-\u06d3"
           r"\u06d5-\u0963\u0966-\u0dff\u10a0-\u10ff\u1e00-\u1fff")
#: Those that write them in a row: kana, Han with its compatibility forms, Thai, Lao, Burmese,
#: Khmer. Korean parts its words but hangs endings on them, so it is cut here too.
_IN_A_ROW = (r"\u3005-\u3007\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7a3"
             r"\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\U00020000-\U000323af")
#: Each of these is a word by itself.
_PICTURES = r"\u2600-\u27bf\U0001f000-\U0001faff"

_FUNCTIONS = rf"""
CREATE FUNCTION nora_graph_words(body text, singles boolean) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT ARRAY(SELECT word FROM regexp_matches(
        lower(body COLLATE "pg_c_utf8"),
        '([{_IN_A_ROW}]+)|([0-9]+(?:[.:][0-9]+)+|[{_PARTED}]+|[{_PICTURES}])', 'g') run,
    LATERAL (
        SELECT run[2] WHERE run[1] IS NULL
        UNION ALL
        SELECT substr(run[1], at, 2)
        FROM generate_series(1, greatest(length(run[1]) - 1, 1)) at WHERE run[1] IS NOT NULL
        UNION ALL
        SELECT unnest(string_to_array(run[1], NULL)) WHERE singles AND length(run[1]) > 1
    ) cut(word))
$$;
CREATE FUNCTION nora_graph_word_keys(unit text, room text, words text[]) RETURNS bigint[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT ARRAY(SELECT hashtextextended(word COLLATE "pg_c_utf8", hashtextextended(
        coalesce(room, '') COLLATE "pg_c_utf8", hashtextextended(unit COLLATE "pg_c_utf8", 0)))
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
) WITH (fastupdate = off) WHERE state NOT IN ('hidden', 'tombstoned');
-- Nothing plans by how the words are spread, and working that out would cut every text again.
ALTER INDEX idx_graph_search_words ALTER COLUMN 1 SET STATISTICS 0;
ALTER INDEX idx_claim_called_words ALTER COLUMN 1 SET STATISTICS 0;
-- Which messages are withdrawn, for the talks that hold one.
CREATE INDEX idx_messages_hidden ON messages (unit, graph_id) WHERE hidden_at IS NOT NULL;
CREATE INDEX idx_registry_item_gone ON registry (unit, id) WHERE kind = 'item' AND state <> 'live';
-- The two searches it served ask by whole words now.
DROP INDEX idx_graph_search_text_trgm;
"""


def upgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(_FUNCTIONS)
    bind.exec_driver_sql(_INDEXES)


def downgrade() -> None:
    op.execute("CREATE INDEX idx_graph_search_text_trgm ON graph_search USING gin "
               "(text gin_trgm_ops)")
    op.execute("DROP INDEX idx_registry_item_gone")
    op.execute("DROP INDEX idx_messages_hidden")
    op.execute("DROP INDEX idx_claim_called_words")
    op.execute("DROP INDEX idx_graph_search_words")
    op.execute("DROP FUNCTION nora_graph_word_keys(text, text, text[])")
    op.execute("DROP FUNCTION nora_graph_words(text, boolean)")
