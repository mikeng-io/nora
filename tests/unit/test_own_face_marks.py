"""What a mark's id names, how long it may be, and when a face is still at its place."""

from __future__ import annotations

from uuid import UUID

import pytest

from nora.domain.api import encode_cursor
from nora.domain.faces import FaceResult, FoundFace
from nora.media.domain.gallery import MediumKey
from nora.media.domain.marks import RawBox, decode_face, face_at, place
from tests.unit.face_fixtures import axis

KEY = MediumKey(UUID("ffffffff-ffff-4fff-bfff-ffffffffffff"), 99)


def _found(*boxes: RawBox, size: tuple[int, int] = (1000, 800)) -> FaceResult:
    return FaceResult(
        "ok", fingerprint="m", width=size[0], height=size[1], faces=tuple(FoundFace(
            box=box, score=0.9, size=50, sharpness=1.0, turn=0.0, vector=axis(0))
            for box in boxes))


def test_a_marks_id_names_its_face_and_keeps_to_the_length_of_an_id() -> None:
    # The most the finder takes and gives: a side of 65,535, 50 million pixels, 64 faces.
    boxes: list[RawBox] = [(-65_535, -762, 65_535, 762)] * 63 + [(65_535, 762, 65_535, 762)]
    marks, _ = place(KEY, _found(*boxes, size=(65_535, 762)), (), named=(), viewer=None,
                     references={}, alone=False, told={})
    assert max(len(mark.id) for mark in marks) <= 128
    assert [decode_face(mark.id) for mark in marks] == [(KEY, box) for box in boxes]


@pytest.mark.parametrize("change", [
    {"b": [1, 2, 3]}, {"b": [1, 2, 0, 4]}, {"b": [1, 2, 3.5, 4]}, {"b": "1234"}, {"b": None},
    {"f": "0"}, {"f": True}, {"v": 2}, {"p": 0}, {"m": "nobody"}, {"x": 1},
])
def test_what_is_no_id_of_a_face_names_none(change: dict[str, object]) -> None:
    whole = {"v": 1, "m": str(KEY.post), "p": 99, "f": 0, "b": [1, 2, 3, 4]}
    assert decode_face(encode_cursor(whole)) == (KEY, (1, 2, 3, 4))
    assert decode_face(encode_cursor({**whole, **change})) is None
    assert decode_face(KEY.encode()) is None and decode_face("nothing") is None


@pytest.mark.parametrize(("faces", "at"), [
    ([(100, 100, 100, 100)], 0),
    ([(500, 500, 100, 100), (105, 98, 97, 103)], 1),
    ([(140, 100, 100, 100)], None),
    ([(150, 100, 100, 100), (110, 100, 100, 100)], 1),
    ([(0, 0, 900, 700)], None),
    ([(400, 400, 100, 100)], None),
])
def test_a_face_is_still_there_when_most_of_its_place_is(
    faces: list[RawBox], at: int | None,
) -> None:
    assert face_at(_found(*faces), (100, 100, 100, 100)) == at


def test_no_face_is_where_none_was_found() -> None:
    assert face_at(FaceResult("nothing_found", fingerprint="m", width=9, height=9),
                   (1, 1, 5, 5)) is None
