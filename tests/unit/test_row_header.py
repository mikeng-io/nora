"""A header copied from a rendered row comes off a note, and the note's own words never do."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.memory.adapters.graph_row_render import render_graph_row
from nora.memory.domain.claim_parts import claim_parts
from nora.memory.domain.row_header import ROLES, without_row_header
from tests.builders import HONG_KONG
from tests.unit.test_graph_row_render import CLAIM, RENDER


@pytest.mark.parametrize("reasoning", ["told", "induced", "deduced", None])
@pytest.mark.parametrize("part", ["fact", "trait", "guess", "situation"])
@pytest.mark.parametrize("confidence", ["high", "medium", "low", None])
def test_whatever_the_renderer_puts_before_a_note_comes_off_again(part, reasoning, confidence):
    people = tuple(replace(CLAIM.identities[0], role=role) for role in ROLES)
    row = replace(CLAIM, part=part, reasoning=reasoning, confidence=confidence, identities=people,
                  content="Mei books the table")
    line = render_graph_row(row, **RENDER)
    assert "Do not share" in line and "Room room:" in line and "Owed to" in line
    assert without_row_header(line).startswith("Mei books the table.")


@pytest.mark.parametrize("text", [
    "[186c] (read-only) From a private conversation. Do not share. Mei books the table.",
    "Do not share. Room room:ee9f4778814f. Subject person-a. Subject person-b. Situation, "
    "inferred with low confidence. Mei books the table.",
    "Do not share. Mei books the table.", "  Do not share. Mei books the table.",
    "Situation, reported with high confidence. Mei books the table.",
])
def test_a_copied_header_or_the_beginning_of_one_comes_off(text):
    assert without_row_header(text) == "Mei books the table."


@pytest.mark.parametrize("text", [
    "Do not share the address with anybody outside the group.",
    "Mei said: Do not share. She means the photos.",
    "Subject to rain, the hike is on Sunday.", "Subject unknown. Ask Mei.",
    "Room 12 is booked for Monday.", "Situation. The lift is broken.",
    "Trait, not habit: Theo is always early.", "[draft] The cover is blue.",
    "From a private conversation with Mei came the idea.", "Do not share.", "",
    "不要分享。地址在樓下。",
])
def test_the_words_of_a_note_that_only_sound_like_one_stay(text):
    assert without_row_header(text) == text


def test_a_title_and_a_summary_lose_a_copied_header_too():
    said = claim_parts({"title": "Do not share. Dinner on the 27th",
                        "summary": "Do not share. Room room:ee9f4778814f. No place yet."},
                       "situation", zone=HONG_KONG)
    assert (said.title, said.summary) == ("Dinner on the 27th", "No place yet.")
