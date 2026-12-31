"""What was said in a live call says so wherever it is read again, and whether the camera was on
(docs/design/voice/live-call.md «What stays»). Generated placeholders."""

import json
from dataclasses import replace

import pytest

from nora.doctrine.loader import DoctrineStore
from nora.domain.spoken import call_mark, spoken_envelope
from nora.engagement.portal_records import as_heard
from nora.instructions.dreamer import DreamerInstructions
from nora.memory.adapters.graph_row_render import render_graph_row
from nora.memory.app.sent_things import said_in
from nora.memory.domain.query_engine import GraphRow
from nora.obs.metrics import Metrics
from tests.test_doctrine_content import DOCTRINE_DIR
from tests.unit.test_direct_transcript_reads import portal_hit
from tests.unit.test_graph_row_render import ITEM, RENDER, _talk


def _raw(camera: bool | None = None, **mark: object) -> str:
    raw = spoken_envelope("c", 1, camera=camera)
    raw["spoken"] |= mark
    return json.dumps(raw)


MARKS = [(True, "[live call, camera on]"), (False, "[live call, camera off]"),
         (None, "[live call]")]


@pytest.mark.parametrize(("camera", "mark"), MARKS, ids=["on", "off", "unknown"])
def test_a_line_of_a_call_says_what_is_known_of_the_camera(camera, mark):
    assert call_mark(_raw(camera)) == mark
    line = replace(portal_hit(1).row, body="Fixture words", raw_json=_raw(camera))
    assert as_heard(line).body == f"{mark} Fixture words"
    cut = replace(line, raw_json=_raw(camera, state="cut_off"))
    assert as_heard(cut).body == f"{mark} Fixture words [cut off]"


@pytest.mark.parametrize("raw", [None, "{}", '{"voice": true}', '{"spoken": "generated"}'])
def test_a_line_that_was_written_is_shown_as_it_was(raw):
    line = replace(portal_hit(1).row, body="Fixture words", raw_json=raw)
    assert call_mark(raw) is None and as_heard(line) == line


@pytest.mark.parametrize(("camera", "mark"), MARKS, ids=["on", "off", "unknown"])
def test_ones_own_page_shows_a_line_of_a_call_behind_the_same_words(camera, mark):
    row = GraphRow("u", "g", "item", "messages", "live", None,
                   image={"body": "Fixture words", "raw_json": _raw(camera)})
    assert said_in(row) == f"{mark} Fixture words"
    assert said_in(replace(row, image={"body": "Fixture words"})) == "Fixture words"
    assert said_in(replace(row, image={"body": "", "raw_json": _raw(camera)})) is None


def test_a_message_and_a_talk_of_the_graph_say_how_each_line_was_said():
    message = replace(ITEM, call_marks=("[live call]",))
    assert ". [live call] “" in render_graph_row(message, **RENDER)
    said = "B: Look\nN: I see\nB: And now\nB: Written"
    marks = ("[live call]", "[live call]", "[live call, camera on]", None)
    talk = replace(_talk(said, "ben", "nora", "ben", "ben"), call_marks=marks)
    told = ("ben: [live call] “Look” nora: [live call] “I see” "
            "ben: [live call, camera on] “And now” ben: “Written”")
    assert told in render_graph_row(talk, **RENDER)
    # A tool's result names nobody, and still says how it was said.
    nobody = render_graph_row(replace(talk, speakers=()), **RENDER)
    assert "[live call] “Look” “I see” [live call, camera on] “And now” “Written”" in nobody


def test_both_loops_are_told_what_she_sees_in_a_call_and_that_no_picture_stays():
    metrics = Metrics()
    answering = DoctrineStore(DOCTRINE_DIR, metrics=metrics).get(applies_to="tag").text
    reflecting = DreamerInstructions(
        DOCTRINE_DIR.parent / "prompts" / "reflection", metrics=metrics)
    for told in (answering, *(reflecting.for_objective(name).text for name in ("wake", "review"))):
        [sentence] = [line for line in told.splitlines() if "In a live call you hear" in line]
        assert "what their camera shows" in sentence and "not kept" in sentence
