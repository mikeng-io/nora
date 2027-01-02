"""The plain words of a document, which search and every screen read, are what its page shows."""

from __future__ import annotations

from typing import Any

import pytest

from nora.documents.check import check_document
from nora.documents.drawn import as_drawn


def _text(block: dict[str, Any]) -> str:
    result = check_document({"version": 1, "root": {
        "type": "Page", "props": {"title": "T"}, "children": [block]}})
    assert result.ok, result.summary()
    return result.text


@pytest.mark.parametrize("block", [
    {"type": "Markdown", "props": {
        "text": "Bring the b&#108;ue **cab**inet `k`ey &amp; the send_list"}},
    {"type": "Accordion", "props": {"items": [{
        "title": "Before", "text": "Bring the b&#x6C;ue cab*in*et key &amp; the send_list"}]}},
    {"type": "Mermaid", "props": {
        "caption": "c", "source": 'flowchart LR\n  A["Bring the b#108;ue <b>cab</b>inet key '
                                  '#amp; the send_list"]'}},
], ids=["Markdown", "Accordion", "Mermaid"])
def test_the_text_says_what_the_page_shows(block: dict[str, Any]) -> None:
    assert "Bring the blue cabinet key & the send_list" in _text(block)


def test_prose_that_only_resembles_a_reference_stays_as_it_is() -> None:
    said = f"See #1234; then ticket #12; and ?a=1&region=hk&copy=2 and &#{'1' * 5000};"

    assert said in _text({"type": "Markdown", "props": {"text": said}})


@pytest.mark.parametrize("written, shown", [
    ("Below **>90%** humid", "Below >90% humid"), ("**>90%** humid", ">90% humid"),
    ("&gt;90% humid", ">90% humid"), ("a &#42;star&#42; stays", "a *star* stays"),
    ("_c&#97;b_&#105;net", "cabinet"), ("> - *quoted*", "quoted"),
])
def test_prose_takes_marks_first_and_then_reads_references(written: str, shown: str) -> None:
    assert _text({"type": "Markdown", "props": {"text": written}}) == f"T\n{shown}"


@pytest.mark.parametrize("written", [
    "b[lu](https://example.org)e", "b[lu](https://example.org/a_(b)_c)e",
    "b[lu](<https://example.org/a b>)e", "b[lu](https://example.org 'a (b) c')e",
    "b[lu][1]e\n\n[1]: https://example.org", "b[lu][]e\n\n[LU]: https://example.org",
    "b[lu]e\n\n[lu]: <https://example.org> (a title)",
    "b[lu](https://example.org/a\u3000b)e", "b[lu](<https://example.org/a\\>b>)e",
])
def test_a_link_leaves_only_its_words_however_its_address_is_written(written: str) -> None:
    assert _text({"type": "Markdown", "props": {"text": written}}) == "T\nblue"


@pytest.mark.parametrize("written, shown", [
    ("see [1] and [this][2]", "see [1] and [this][2]"),
    ("[Source: [BBC](https://example.org)]", "[Source: BBC]"),
    ("[1][the report](https://example.org)", "[1]the report"),
    ("[this] and [1]\n\n[1]: https://example.org", "[this] and 1"),
])
def test_brackets_that_are_no_link_stay_and_hide_none(written: str, shown: str) -> None:
    assert _text({"type": "Markdown", "props": {"text": written}}) == f"T\n{shown}"


def test_a_line_break_in_a_diagram_parts_two_words_but_no_chinese_sentence() -> None:
    source = 'flowchart LR\n  A["cabinet<br/>key<BR>ring 藍色<br/>鎖匙"]'
    assert "cabinet key ring 藍色鎖匙" in _text(
        {"type": "Mermaid", "props": {"caption": "c", "source": source}})


@pytest.mark.parametrize("written", [
    "b#108;ue", "b#000000108;ue", "b&#x000006C;ue", "b&#108ue", f"b&#{'0' * 5000}108;ue"])
def test_a_diagram_reads_a_reference_however_its_number_is_written(written: str) -> None:
    assert as_drawn(written) == "blue"


def test_a_number_that_is_no_character_never_fails_the_reading() -> None:
    assert as_drawn(f"a&#{'1' * 5000};b") == "a\ufffdb"
