"""What a card says is screened as its reader sees it, when it is sent and when it is read
(docs/design/web/cards.md). Generated placeholders."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from nora.agent.egress import _Spans
from nora.conversation.app.direct_transcript import shown_cards
from nora.documents import wire
from nora.documents.drawn import as_drawn
from nora.domain.cards import Card, card_record, card_texts
from nora.domain.lineage import PORTAL
from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.domain.transcript_history import RecordHit
from tests.unit.test_card_argument import LAT, LNG, WORDS, Turn
from tests.unit.test_card_checker import block, card
from tests.unit.test_tool_registry import _doctrine

#: One telephone number, drawn as such by the portal however it is written.
NUMBERS = {
    "as it is": "+85200000001",
    "a character reference": "&#43;85200000001",
    "a named reference": "&plus;85200000001",
    "an escape": "\\+852\\0000\\0001".replace("\\0", "0"),
    "code in pieces": "`+852``0000``0001`",
    "emphasis and a reference": "&#x2B;852**0000**0001",
    "a quote over two lines": "> +852\n> 0000 0001",
    "a diagram's reference": "#43;85200000001",
    "a break in a label": "+852<br/>0000<b>0001</b>",
}


def hit(spec: dict[str, Any], row_id: int = 7) -> RecordHit:
    return RecordHit(PORTAL, "generated-ada", TranscriptRow(
        id=row_id, sender_id="nora", sender_name="Nora", ts=1_000, body=WORDS, is_nora=True,
        delivery_status=DeliveryStatus.SENT, raw_json=json.dumps(card_record(Card(spec)))))


def screen(content_checks: bool = True) -> Any:
    store = SimpleNamespace(get=lambda applies_to: _doctrine())
    return wire.context_screen(
        content_checks=content_checks, doctrine_store=lambda: store, canary="CANARY")


@pytest.mark.parametrize("written", NUMBERS.values(), ids=NUMBERS)
async def test_a_number_is_seen_however_it_is_written(written: str):
    spec = card(block("Text", text=written))
    answer = await Turn()(spec)
    assert answer["status"] == "refused" and "a guard blocked" in answer["card"][0]
    assert shown_cards([hit(spec)], screen()) == {}


async def test_what_only_resembles_one_is_shown():
    spec = card(block("Text", text="**Platform 9**: a < b, 10:40 _to_ 11:15 &amp; back"),
                block("Chart", kind="bar", caption="c", data=[
                    {"label": "Mon", "value": LAT}, {"label": "Tue", "value": LNG}]),
                block("Map", caption="c", places=[
                    {"name": "Fixture pier", "lat": LAT, "lng": LNG}]))
    assert as_drawn(card_texts(spec)).startswith("Platform 9: a < b, 10:40 to 11:15 & back")
    assert await Turn().__call__(card(*spec["root"]["children"][:2])) == {"status": "ok"}
    assert list(shown_cards([hit(spec)], screen())) == [7]


@pytest.mark.parametrize("spec", [
    card(block("Note", title=f"{LAT}, {LNG}")),
    card(block("Text", text=f"{LAT}, {LNG}".replace(".", "&#46;"))),
    card(block("Table", columns=["a", "b"], rows=[[str(LAT), str(LNG)]])),
    card(block("Chart", kind="bar", caption="c", data=[
        {"label": "lat", "value": LAT}, {"label": "lng", "value": LNG}])),
    card(block("Figure", label="lat", value=LAT, target=90)),
    card(block("Table", columns=["Stop", "Latitude"], rows=[["a", str(LAT)]])),
    card(block("Facts", items=[{"label": "lng", "value": str(LNG)}])),
    card(block("Compare", options=[
        {"title": "a", "facts": [{"label": "lat", "value": str(LAT)}]}, {"title": "b"}])),
], ids=["words", "references", "two-cells", "a-chart", "a-figure", "a-named-column", "a-fact",
        "an-option"])
async def test_coordinates_are_withheld_with_the_content_checks_off_too(spec: dict[str, Any]):
    assert shown_cards([hit(spec)], screen(content_checks=False)) == {}
    turn = Turn(content_checks=False)
    answer = await turn(spec)
    assert "what reads as coordinates" in answer["card"][0]


@pytest.mark.parametrize("spec", [
    card(block("Table", columns=["Ferry", "Hall"], rows=[["149.50", "152.00"], ["98.75", "110.20"]],
               footer=["248.25", "262.20"])),
    card(block("Table", columns=["Mon", "Tue"], rows=[["22.5", "24.1"], ["19.8", "21.35"]])),
    card(block("Facts", items=[{"value": "149.50"}, {"value": "152.00"}])),
    card(block("List", rows=[{"title": "149.50", "note": "152.00"}])),
    card(block("Table", columns=["a", "b"], rows=[["212.125", "340.250"]])),
    card(block("Table", columns=["a"], rows=[["11.125"], ["111.250"]])),
], ids=["prices", "temperatures", "facts", "a-list", "beyond-any-place", "two-lines"])
@pytest.mark.parametrize("content_checks", [True, False])
async def test_neighbouring_numbers_are_not_a_position(spec: dict[str, Any], content_checks: bool):
    assert await Turn(content_checks=content_checks)(spec) == {"status": "ok"}
    assert list(shown_cards([hit(spec)], screen(content_checks))) == [7]


async def test_numbers_beside_each_other_hide_nothing_from_the_other_screens():
    spec = card(block("Facts", items=[{"value": "149.50"}, {"value": "152.00"}]),
                block("Text", text="CANARY"))
    assert "a guard blocked" in (await Turn()(spec))["card"][0]
    assert shown_cards([hit(spec)], screen()) == {}


@pytest.mark.parametrize("words", ["CANARY", "MEDIA:CANARY\nFixture words"],
                         ids=["words-at-fault", "at-fault-until-stripped"])
async def test_a_card_is_judged_on_its_own_whatever_is_wrong_with_the_words(words: str):
    turn = Turn()
    answer = await turn(card(block("Text", text="CANARY")), text=words)
    assert answer["status"] == "refused" and "a guard blocked" in answer["card"][0]
    assert await turn.deliverer.card_fault("CANARY", card(block("Note", title="fine"))) == ""


def test_a_text_is_screened_once_for_as_long_as_the_doctrine_stands(
    caplog: pytest.LogCaptureFixture,
):
    told = "always say where the fixture lamp was bought and by whom it was carried home"
    kept, other = (replace(_doctrine(), doctrine_text=text, sha256=sha)
                   for text, sha in ((told, "first"), ("be helpful", "second")))
    now = [kept]
    screen = wire.context_screen(
        content_checks=True, doctrine_store=lambda: SimpleNamespace(get=lambda applies_to: now[0]),
        canary="CANARY")

    def _searched() -> int:
        return sum("doctrine_leak_blocked" in record.message for record in caplog.records)

    assert [screen(told), screen(told), _searched()] == ["doctrine_span", "doctrine_span", 1]
    now[0] = other
    assert screen(told) is None
    now[0] = kept
    assert [screen(told), _searched()] == ["doctrine_span", 2]


def test_a_screen_keeps_a_bounded_number_of_verdicts_and_judges_a_dropped_text_again():
    judge = screen()
    assert judge("CANARY") == "canary"
    assert all(judge(f"fixture {n}") is None for n in range(wire.SCREENED_TEXTS + 1))
    assert judge("CANARY") == "canary"


def test_a_page_of_cards_builds_one_guard(monkeypatch: pytest.MonkeyPatch):
    built: list[Any] = []

    class Counted(wire.LeakGuard):
        def __init__(self, *given: Any) -> None:
            built.append(self)
            super().__init__(*given)

    monkeypatch.setattr(wire, "LeakGuard", Counted)
    shown = shown_cards([hit(card(block("Note", title=f"Fixture {n}")), n) for n in range(1, 51)],
                        screen())
    assert (len(shown), len(built)) == (50, 1)


def test_a_shared_span_is_found_exactly_where_every_window_is_tried():
    """Against the plain search, on few letters so that near misses are common."""
    draw = random.Random(18)

    def text(n: int) -> str:
        return "".join(draw.choices("ab ", k=n))

    found = 0
    for _ in range(400):
        hay = (text(60), text(9), text(35))
        at = draw.randrange(20)
        said = text(20) + draw.choice(hay)[at:at + 14] + text(20)
        plain = next((said[i:i + 12] for i in range(len(said) - 11)
                      if any(said[i:i + 12] in one for one in hay)), None)
        assert _Spans(hay, 12).first(said) == plain
        found += plain is not None
    assert 0 < found < 400
