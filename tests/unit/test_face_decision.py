"""Recognition decides sure, possible or unknown for one item's faces from a unit's references."""

from __future__ import annotations

import pytest

from nora.media.domain.face_decision import decide
from nora.media.domain.faces import Answer, Reference
from tests.unit.face_fixtures import SETTINGS, Album, axis, blended

_A, _B, _C = 0, 1, 2


def _references(album: Album) -> list[Reference]:
    """One reference each for people a, b and c, on three orthogonal axes."""
    return [
        Reference(person, face)
        for k, person in enumerate("abc")
        for face in album.post(person, person, vectors=(axis(k),))
    ]


def _verdicts(answers: tuple[Answer, ...]) -> list[tuple[str, str | None, int]]:
    return [(a.verdict, a.person, len(a.faces)) for a in answers]


def test_a_clear_likeness_is_sure_and_names_the_nearest_reference() -> None:
    album = Album()
    refs = _references(album)
    faces = album.post("c", "x", vectors=(blended({_A: 0.7}),))

    (answer,) = decide(faces, refs, SETTINGS)

    assert (answer.verdict, answer.person, answer.faces) == ("sure", "a", (faces[0].key,))
    assert answer.nearest == refs[0]
    assert answer.similarity == pytest.approx(0.7)


def test_one_person_is_given_to_at_most_one_face_in_a_picture() -> None:
    album = Album()
    refs = _references(album)
    faces = album.post("c", "x", "y", vectors=(blended({_A: 0.6}), blended({_A: 0.7})))

    answers = decide(faces, refs, SETTINGS)

    assert _verdicts(answers) == [("unknown", None, 1), ("sure", "a", 1)]
    assert answers[1].faces == (faces[1].key,)


def test_a_near_tie_between_two_people_is_only_possible() -> None:
    album = Album()
    refs = _references(album)
    tie = album.post("c", "x", vectors=(blended({_A: 0.55, _B: 0.52}),))
    lead = album.post("c", "x", vectors=(blended({_A: 0.55, _B: 0.45}),))

    assert _verdicts(decide(tie, refs, SETTINGS)) == [("possible", "a", 1)]
    assert _verdicts(decide(lead, refs, SETTINGS)) == [("sure", "a", 1)]


def test_below_sure_is_possible_and_below_possible_is_unknown_with_no_name() -> None:
    album = Album()
    refs = _references(album)
    between = album.post("c", "x", vectors=(blended({_C: 0.44}),))
    below = album.post("c", "x", vectors=(blended({_C: 0.35}),))

    assert _verdicts(decide(between, refs, SETTINGS)) == [("possible", "c", 1)]
    (answer,) = decide(below, refs, SETTINGS)
    assert (answer.verdict, answer.nearest, answer.similarity) == ("unknown", None, None)


def test_one_person_across_a_videos_frames_is_one_answer() -> None:
    album = Album()
    refs = _references(album)
    frames = [
        face
        for n, likeness in enumerate((0.7, 0.65, 0.45))
        for face in album.post(
            "c",
            "x",
            "y",
            picture=f"clip#frame{n}",
            occasion="clip",
            vectors=(blended({_A: likeness}), blended({_B: 0.1})),
        )
    ]

    answers = decide(frames, refs, SETTINGS)

    assert _verdicts(answers) == [
        ("sure", "a", 3),
        ("unknown", None, 1),
        ("unknown", None, 1),
        ("unknown", None, 1),
    ]
    assert answers[0].similarity == pytest.approx(0.7)


def test_no_references_leave_every_face_unknown() -> None:
    album = Album()
    faces = album.post("c", "x", "y")

    assert _verdicts(decide(faces, [], SETTINGS)) == [("unknown", None, 1), ("unknown", None, 1)]


def test_references_or_faces_from_another_matcher_are_refused_not_compared() -> None:
    album = Album()
    refs = _references(album)
    other = Album(matcher="another-matcher")
    foreign = other.post("c", "x", vectors=(axis(_A),))

    with pytest.raises(ValueError, match="another matcher"):
        decide(foreign, refs, SETTINGS)
    with pytest.raises(ValueError, match="another matcher"):
        decide(album.post("c", "x"), [*refs, Reference("a", foreign[0])], SETTINGS)
