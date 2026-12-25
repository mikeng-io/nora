"""Where a page is, as a person is told it: never the parts of an address that may be a key."""

import pytest

from nora.memory.app.row_words import own_words
from nora.memory.domain.query_engine import GraphRow


@pytest.mark.parametrize(("url", "told"), [
    ("https://www.example.test/", "example.test"),
    ("https://example.test/wiki/Peak%20Tram?token=secret#part", "example.test/wiki/Peak Tram"),
    ("https://somebody:secret@example.test:8443/a", "example.test/a"),
    ("not an address", None),
    ("https://[broken", None),
    (None, None),
])
def test_a_page_is_told_by_its_address_without_query_name_or_password(url, told):
    row = GraphRow("unit", "item:page", "item", "fetched_pages", "live", None,
                   image={"url": url})
    assert own_words(row) == told
