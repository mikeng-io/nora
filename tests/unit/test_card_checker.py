"""A card is judged by the document's checker against the portal's own blocks
(docs/design/web/cards.md). The corpus is written by the portal's definition and judged there too
(portal/src/blocks/emit.test.ts), so the two judges see the same cards."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from nora.documents import check as checker
from nora.documents.check import CARD_MAX_BYTES, check_card, check_document

CORPUS: dict[str, Any] = json.loads(
    Path(checker.__file__).with_name("card-corpus.json").read_text(encoding="utf-8"))


def card(*children: Any, **props: Any) -> dict[str, Any]:
    return {"blocks": 1, "root": {"type": "Card", "props": props, "children": list(children)}}


def block(kind: str, /, **props: Any) -> dict[str, Any]:
    return {"type": kind, "props": props}


@pytest.mark.parametrize("label", sorted(CORPUS["valid"]))
def test_a_card_the_portal_draws_is_taken(label: str) -> None:
    result = check_card(CORPUS["valid"][label])
    assert result.ok, result.summary()


@pytest.mark.parametrize("label", sorted(CORPUS["invalid"]))
def test_a_card_the_portal_refuses_is_refused_with_a_reason(label: str) -> None:
    result = check_card(CORPUS["invalid"][label])
    assert result.status == "refused", result.summary()
    assert all(f.rule and f.message for f in result.findings)


def test_a_card_is_no_document_and_a_document_no_card() -> None:
    given = card(block("Note", title="a"))
    assert check_card(given).ok
    assert not check_document(given).ok


@pytest.mark.parametrize(("given", "path", "says"), [
    (block("Open", kind="thread", id="h", title="Paid"), "/root/children/0/props", "title"),
    (block("Map", at="yesterday", people=["p"]), "/root/children/0/props/at", "offset"),
    (block("Figure", label="a", value=5), "/root/children/0/props/value", "string"),
])
def test_a_refusal_speaks_of_the_form_the_block_comes_nearest_to(
    given: dict[str, Any], path: str, says: str,
) -> None:
    [finding] = check_card(card(given)).findings
    assert finding.path == path
    assert says in finding.message


@pytest.mark.parametrize(("given", "rule"), [
    (card(block("Text", text="a\u202eb")), "control_character"),
    (card(block("Text", text="x" * CARD_MAX_BYTES)), "size"),
    (card(block("Figure", label="a", date="2027-02-30")), "bad_date"),
    (card(block("Table", columns=["a", "b"], rows=[["1"]])), "table_row_width"),
    ('{"blocks":1,"blocks":1,"root":{}}', "json"),
    ('{"blocks":1,"root":{"type":"Card","props":{},"children":[NaN]}}', "json"),
])
def test_a_hostile_card_meets_the_same_boundary_as_a_document(given: Any, rule: str) -> None:
    assert {f.rule for f in check_card(given).findings} == {rule}


def test_a_card_nested_without_end_is_refused_and_never_an_error() -> None:
    deep: dict[str, Any] = block("Note", title="a")
    for _ in range(300):
        deep = {"type": "Grid", "props": {}, "children": [deep]}
    assert check_card(card(deep)).status == "refused"
