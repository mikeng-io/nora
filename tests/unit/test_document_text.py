"""The plain words of a document, which search and every screen read, are what its page shows."""

from __future__ import annotations

from typing import Any

import pytest

from nora.documents.check import check_document


@pytest.mark.parametrize("block", [
    {"type": "Markdown", "props": {
        "text": "Bring the b&#108;ue **cab**inet `k`ey &amp; the send_list"}},
    {"type": "Mermaid", "props": {
        "caption": "c", "source": 'flowchart LR\n  A["Bring the b#108;ue <b>cab</b>inet key '
                                  '#amp; the send_list"]'}},
], ids=["Markdown", "Mermaid"])
def test_the_text_says_what_the_page_shows(block: dict[str, Any]) -> None:
    result = check_document({"version": 1, "root": {
        "type": "Page", "props": {"title": "T"}, "children": [block]}})
    assert result.ok, result.summary()
    assert "Bring the blue cabinet key & the send_list" in result.text
