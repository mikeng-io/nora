"""A card is judged by the document's checker against the portal's own blocks
(docs/design/web/cards.md). The corpus is written by the portal's definition and judged there too
(portal/src/blocks/emit.test.ts), so the two judges see the same cards."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from nora.documents import card_prompt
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


def _made(schema: dict[str, Any], draw: random.Random) -> Any:
    """Something `schema` takes, or nearly."""
    defs = checker._validator("card.schema.json").schema["$defs"]
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        if name.startswith("n"):
            holds = [t for t in schema_types(defs[name]) if name != "n4"]
            kind = draw.choice(holds or schema_types(defs[name]))
            made = {"type": kind, "props": _made({"$ref": f"#/$defs/props_{kind}"}, draw)}
            if kind in ("Section", "Grid") and name != "n4":
                made["children"] = [_made({"$ref": f"#/$defs/n{int(name[1]) + 1}"}, draw)]
            return made
        return _made(defs[name], draw)
    if "anyOf" in schema:
        return _made(draw.choice(schema["anyOf"]), draw)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return draw.choice(schema["enum"])
    kind = schema.get("type")
    if kind == "object":
        wanted = set(schema.get("required", ()))
        return {key: _made(one, draw) for key, one in schema.get("properties", {}).items()
                if key in wanted or draw.random() < 0.5}
    if kind == "array":
        least = schema.get("minItems", 0)
        return [_made(schema["items"], draw) for _ in range(least + draw.randrange(2))]
    if kind in ("integer", "number"):
        return draw.randint(1, 4)
    if kind == "boolean":
        return True
    return draw.choice(["x", "a" * 12, "10:00", "2027-01-31", "2027-02-30",
                        "2026-12-22T10:00:00Z", "flowchart LR\n  A-->B"])


def schema_types(node: dict[str, Any]) -> list[str]:
    return node["properties"]["type"]["enum"]


def test_no_card_of_the_schema_breaks_the_judge() -> None:
    draw, seen = random.Random(1629), set()
    for _ in range(300):
        given = card(_made({"$ref": "#/$defs/n1"}, draw))
        result = check_card(given)
        assert result.status != "error", (result.summary(), given)
        if result.ok:
            seen.add(given["root"]["children"][0]["type"])
    assert {"Compare", "Map", "List", "Figure", "Open"} <= seen


def test_a_compare_that_carries_an_offer_alone_is_judged() -> None:
    assert check_card(card(block("Compare", offer="h"))).ok


def test_a_document_is_refused_in_its_own_words() -> None:
    """What a card is told of a date is a card's alone."""
    def said(kind: str, given: Any) -> str:
        judge = check_card if kind == "Card" else check_document
        [finding] = judge(given).findings
        return finding.message

    page = {"version": 1, "root": {"type": "Page", "props": {"title": "T"}, "children": [
        block("Countdown", label="a", date="soon")]}}
    assert said("Page", page) == "does not have the required form"
    assert "YYYY-MM-DD" in said("Card", card(block("Figure", label="a", date="soon")))


def test_the_guide_offers_no_record_the_server_refuses() -> None:
    [way] = [line for line in card_prompt().splitlines() if line.startswith("- **Open**")]
    assert '"document"' in way and '"place"' not in way
