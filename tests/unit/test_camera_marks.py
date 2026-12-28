"""The picture the speech model gets shows whose face is whose, and the words explain the marks."""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageChops

from nora.calls.adapters.marking import marked
from nora.calls.adapters.pass_line import _in_words
from nora.calls.app.page_stream import FaceInView
from nora.domain.in_view import PersonInView, WhoIsInView


def _face(name: str | None, box=(0.4, 0.4, 0.2, 0.3)) -> FaceInView:
    return FaceInView(number=3, name=name, box=box, joined="new", pictures=1, steady=None,
                      by_caller=False, likeness=None, score=0.9, turn=0.0, sharpness=90.0, size=80)


def _plain() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (640, 480), (90, 90, 90)).save(out, "JPEG", quality=95)
    return out.getvalue()


def _changed(jpeg: bytes) -> Image.Image:
    drawn = Image.open(io.BytesIO(jpeg))
    assert drawn.size == (640, 480) and drawn.format == "JPEG"
    apart = ImageChops.difference(drawn, Image.open(io.BytesIO(_plain())))
    return apart.convert("L").point(lambda v: 255 if v > 40 else 0)


def test_the_box_is_round_the_face_and_what_is_in_it_is_left_as_it_was() -> None:
    changed = _changed(marked(_plain(), [_face("Ada")]))
    assert changed.crop((265, 205, 375, 325)).getbbox() is None
    left, _, right, bottom = changed.getbbox()
    assert abs(left - 256) <= 3 and right >= 381 and abs(bottom - 336) <= 3


@pytest.mark.parametrize("box", [(0.0, 0.0, 0.2, 0.3), (0.9, 0.8, 0.2, 0.3), (0.0, 0.0, 1.0, 1.0)])
@pytest.mark.parametrize("name", ["Ada", None, "\u963f\u9054"])
def test_a_face_at_any_edge_is_marked_with_any_name(box, name) -> None:
    assert _changed(marked(_plain(), [_face(name, box)])).getbbox() is not None


def test_a_picture_far_larger_than_a_page_sends_is_not_decoded() -> None:
    out = io.BytesIO()
    Image.new("RGB", (4000, 16)).save(out, "JPEG")
    with pytest.raises(ValueError, match="too large"):
        marked(out.getvalue(), [_face("Ada")])


ADA, BEN, WHO = PersonInView(1, "Ada"), PersonInView(4, "Ben"), PersonInView(2, None)


@pytest.mark.parametrize(("who", "words"), [
    (WhoIsInView(False), "You cannot tell who is in view now."),
    (WhoIsInView(True), "Nobody is in view."),
    (WhoIsInView(True, (PersonInView(3, "Paul", by_caller=True),)),
     "In view: Paul (marked 3; the person you are talking with told you who it is)."),
    (WhoIsInView(True, left=("Ada",)), "Nobody is in view. Ada left."),
    (WhoIsInView(True, (ADA,)), "In view: Ada (marked 1)."),
    (WhoIsInView(True, (ADA, WHO, BEN)), "In view, from left to right: Ada (marked 1); one "
     "person you do not know; Ben (marked 4)."),
    (WhoIsInView(True, (PersonInView(5, "Ada", came_back=True),)),
     "In view: Ada (marked 5). Ada came back."),
    (WhoIsInView(True, (WHO,), may_be_caller=True), "In view: one person you do not know by face, "
     "so you cannot tell whether it is the one you are talking with."),
])
def test_the_words_say_who_is_there_and_what_changed(who, words) -> None:
    assert _in_words(who) == f"(camera) {words}"
