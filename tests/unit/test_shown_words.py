"""What a search is given of a row to find it by: the words a page shows, and none that is only
stored."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from nora.agent.egress import LOCATION_WITHHELD, released
from nora.infra.sql.graph_exchanges import _exchange_text
from nora.memory.app.shown_words import as_shown
from nora.memory.domain.query_engine import HeldWords
from tests.web.outside_door import WHERE

KEPT = "never to be told"


def _shown(held: HeldWords, *direct: str) -> HeldWords | None:
    return as_shown(lambda text: released(
        text, lambda left: "canary" if KEPT in left else None), direct, held)


def _talk(*said: str | None, name: str = "Ana") -> HeldWords:
    rows: Any = [{"sender_name": name, "line": body} for body in said]
    return HeldWords("graph_exchange", _exchange_text(rows))


@pytest.mark.parametrize("held", [
    HeldWords("claim", "They hike on Saturday", "Hike when Saturday", "signal:room"),
    HeldWords("entity", "Lion Rock"), _talk("Shall we go?", 'He said: "yes"')])
def test_what_is_shown_whole_is_the_same_words(held: HeldWords) -> None:
    assert _shown(held) == held


def test_a_coordinate_is_masked_and_a_text_that_is_withheld_has_no_words() -> None:
    claim = HeldWords("claim", f"Camp at {WHERE} by the lake", f"Camp {WHERE}")
    assert _shown(claim) == replace(
        claim, text=f"Camp at {LOCATION_WITHHELD} by the lake", called=f"Camp {LOCATION_WITHHELD}")
    assert _shown(replace(claim, text=f"It was {KEPT}")) is None
    # What it is called goes out only where that may.
    assert _shown(HeldWords("claim", "A lake", KEPT)) == HeldWords("claim", "A lake")


def test_of_a_direct_room_only_what_nora_wrote_has_words() -> None:
    for source, words in (("graph_exchange", None), ("media_item", None), ("claim", "Alone")):
        shown = _shown(HeldWords(source, "Alone", room="dm"), "dm")
        assert (shown and shown.text) == words


def test_each_line_of_a_talk_is_shown_as_its_message_is() -> None:
    said = ("By the lake", f"The tent is at {WHERE} now", f"It was {KEPT}", None)
    talk = _talk(*said)
    assert _shown(talk) is None  # and its messages are asked for
    shown = _shown(replace(talk, said=said))
    assert shown is not None and shown.text.split("\n") == [
        "Ana: By the lake", f"The tent is at {LOCATION_WITHHELD} now", "", ""]


def test_a_line_that_was_cut_never_tells_of_what_its_message_keeps_back() -> None:
    """The index holds the first part of a long message: half a coordinate, or the words before
    the ones that withhold it all."""
    for rest in (WHERE, KEPT):
        said = ("By the lake", f"{'so ' * 676}tapir {rest}")
        talk = _talk(*said)
        assert "tapir" in talk.text and rest not in talk.text
        assert _shown(talk) is None
        shown = _shown(replace(talk, said=said))
        assert shown is not None and shown.text == "Ana: By the lake\n"


def test_who_spoke_is_no_way_to_a_number_that_is_withheld() -> None:
    talk = _talk("By the lake", name=KEPT)
    shown = _shown(replace(talk, said=("By the lake",)))
    assert shown is not None and shown.text == "By the lake"


def test_of_an_address_only_host_and_path_are_shown() -> None:
    page = HeldWords("fetched_pages", "https://ana:pw@www.site.example/menu?key=s3cr3t#top")
    shown = _shown(page)
    assert shown is not None and shown.text == "site.example/menu"
