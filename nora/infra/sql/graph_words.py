"""The words of a graph row, as an index keeps them and a search asks for them.

`nora_graph_words` cuts a text into its words: a script that parts its words gives them whole, and
one that writes them in a row gives each pair of neighbouring characters. `nora_graph_word_keys`
keys each by the unit and the room its row is of, so asking for a word reads the rows of the asked
rooms alone.
"""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, array

# What each index is made with, of the columns of its own table. A search must ask by the very same
# expression, or the database would cut every text again.
_TEXT = "nora_graph_word_keys(unit, lineage_room, nora_graph_words(text, true))"
#: What a claim is called and the value it states; `other` stands for no attribute.
_CALLED = """nora_graph_word_keys(unit, nora_graph_lineage_room(lineage), nora_graph_words(
    COALESCE(title, '') || ' ' || COALESCE(NULLIF(attribute, 'other'), '') || ' ' ||
    COALESCE(value, ''), true))"""
_KEYS = ARRAY(sa.BigInteger)
TEXT_WORDS: sa.ColumnElement[Any] = sa.literal_column(_TEXT, _KEYS)
#: The claims whose names are held; a search says so in the same words.
CLAIM_IS_SHOWN = sa.text("state NOT IN ('hidden', 'tombstoned')")
CALLED_WORDS: sa.ColumnElement[Any] = sa.literal_column(_CALLED, _KEYS)


def index_words(search: sa.Table, claim: sa.Table) -> None:
    """Declare the two indexes that revision 0244 makes."""
    search.append_constraint(sa.Index(
        "idx_graph_search_words", sa.text(_TEXT), postgresql_using="gin",
        postgresql_with={"fastupdate": "off"}))
    claim.append_constraint(sa.Index(
        "idx_claim_called_words", sa.text(_CALLED), postgresql_using="gin",
        postgresql_with={"fastupdate": "off"}, postgresql_where=CLAIM_IS_SHOWN))


def words_of(text: Any, *, singles: bool) -> sa.ColumnElement[Any]:
    """The words of `text`. With `singles`, each character of a pair by itself too: what a row
    holds; without, what a query asks for."""
    return sa.func.nora_graph_words(text, sa.true() if singles else sa.false(),
                                    type_=ARRAY(sa.Text))


def word_key(unit: str, room: Any, word: Any) -> sa.ColumnElement[Any]:
    return sa.func.nora_graph_word_keys(unit, room, array([word]), type_=_KEYS)
