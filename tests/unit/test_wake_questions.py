"""What a wake asks memory with: only what was said or shown, one question for each talk."""

from datetime import UTC, datetime

import pytest

from nora.memory.adapters.wake_questions import (
    MAX_QUESTION_BYTES,
    MAX_QUESTIONS,
    wake_questions,
)
from nora.memory.domain.query_engine import GraphRow

AT = datetime(2026, 11, 1, 12, tzinfo=UTC)
NAMES = ("Ben", "May", "樹樹")


def said(body: str, *, room: str = "dinner", minute: int = 0, **image) -> GraphRow:
    return GraphRow("unit", f"{room}:{minute}", "item", "messages", "live", AT, origin_room=room,
                    image={"body": body, "ts": minute * 60_000, **image})


def asked(*rows: GraphRow) -> tuple[str, ...]:
    return wake_questions(rows, NAMES)[0]


@pytest.mark.parametrize(("body", "words"), [
    ("Ben: the oven door is loose", ": the oven door is loose"),
    ("@May see https://example.org/a?b=1 for the oven", "see for the oven"),
    ("the oven [image a3f2c1] [sticker 0b1c2d]", "the oven"),
    ("樹樹個焗爐壞咗", "個焗爐壞咗"),
    ("the benches are dismayed", "the benches are dismayed"),
])
def test_a_question_has_the_words_without_names_links_and_marks(body, words):
    assert asked(said(body)) == (words,)


@pytest.mark.parametrize("body", ["Ben, May!", "@Tracy", "[sticker 0b1c2d]", "https://example.org"])
def test_what_says_nothing_but_a_name_a_link_or_a_mark_asks_nothing(body):
    assert asked(said("the oven", room="other"), said(body)) == ("the oven",)


def test_each_talk_asks_for_itself_in_the_order_it_was_said():
    assert asked(
        said("at the client", minute=3), said("the release review is late", minute=1),
        said("the oven", minute=40), said("the ferry times", room="trip", minute=2),
    ) == ("the release review is late at the client", "the ferry times", "the oven")


def test_a_message_asks_with_its_edited_words_and_never_with_withheld_ones():
    assert asked(said("the oven", current_body="the kiln")) == ("the kiln",)
    assert asked(said("the oven", edit_withheld=True)) == ()


def test_a_picture_and_a_post_ask_with_what_they_show_after_the_talks():
    picture = GraphRow("unit", "p", "item", "media_item", "live", AT, image={
        "title": "Cracked oven door", "summary": "The glass has a long crack", "caveat": "Cut"})
    post = GraphRow("unit", "s", "item", "social_item", "live", AT, image={
        "caption": "New bread", "person": "ben-id", "location": "Harbour",
        "media": [{"title": "Loaf", "summary": "", "media_type": "image/jpeg"}]})
    assert asked(post, picture, said("the oven")) == (
        "the oven", "Cracked oven door The glass has a long crack", "New bread Loaf")


def test_the_longest_are_asked_first_and_what_is_left_out_is_told():
    talks = [said("x" * (size + 1), room=f"room-{size}") for size in range(MAX_QUESTIONS + 1)]
    questions, cut = wake_questions(talks, ())
    assert [len(text) for text in questions] == list(range(MAX_QUESTIONS + 1, 1, -1)) and cut
    assert wake_questions(talks[1:], ())[1] is False
    (question,), cut = wake_questions([said("焗" * MAX_QUESTION_BYTES)], ())
    assert len(question.encode()) <= MAX_QUESTION_BYTES and cut
