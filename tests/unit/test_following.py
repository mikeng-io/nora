"""Faces held together from picture to picture: a name stays with its face, and with no other."""

from __future__ import annotations

import math

import pytest

from nora.media.domain.following import GONE, Followed, Following, Look


def _vector(*parts: float) -> tuple[float, ...]:
    length = math.hypot(*parts)
    return tuple(p / length for p in parts) + (0.0,) * (8 - len(parts))


ADA, BEN, CLEO = _vector(1), _vector(0, 1), _vector(0, 0, 1)
NOBODY = _vector(0, 0, 0, 1)


def _look(vector: tuple[float, ...], left: float = 0.4, *, clear: bool = True) -> Look:
    return Look((left, 0.3, 0.1, 0.1), vector, clear)


def _named(*people: tuple[str, Look]) -> tuple[Following, list[Followed]]:
    """Everybody followed by name after two pictures."""
    following = Following()
    for _ in range(2):
        faces = following.follow([look for _, look in people])
        following.name([(face, person) for face, (person, _) in zip(faces, people, strict=True)])
    assert [face.person for face in faces] == [person for person, _ in people]
    return following, faces


def test_one_sure_answer_is_no_name() -> None:
    following = Following()
    [face] = following.follow([_look(ADA)])
    following.name([(face, "ada")])
    assert face.person is None


def test_a_clear_face_is_followed_wherever_a_moving_camera_puts_it() -> None:
    following, [ada] = _named(("ada", _look(ADA, 0.1)))
    assert following.follow([_look(_vector(1, 0.3), 0.8)]) == [ada]
    assert ada.person == "ada" and ada.joined == "likeness"


def test_a_turned_face_is_followed_by_its_place_only_near_where_it_was() -> None:
    following, [ada] = _named(("ada", _look(ADA, 0.4)))
    assert following.follow([_look(NOBODY, 0.45, clear=False)]) == [ada]
    assert ada.joined == "place"
    [other] = following.follow([_look(NOBODY, 0.8, clear=False)])
    assert other is not ada and other.person is None


def test_who_took_a_seat_with_their_face_turned_loses_the_name_once_seen_clearly() -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    following.follow([_look(BEN, clear=False)])
    [ben] = following.follow([_look(BEN)])
    assert ben is not ada and ben.person is None
    assert following.left() == ("ada",) and following.left() == ()


def test_two_who_cross_with_their_faces_turned_must_both_be_known_anew() -> None:
    following, before = _named(("ada", _look(ADA, 0.40)), ("ben", _look(BEN, 0.50)))
    after = following.follow([
        _look(NOBODY, 0.45, clear=False), _look(CLEO, 0.46, clear=False)])
    assert not set(before) & set(after)
    assert [face.person for face in after] == [None, None]
    assert following.left() == ()  # nobody can say that one of them went


def test_two_who_change_places_in_the_light_keep_their_own_names() -> None:
    following, [ada, ben] = _named(("ada", _look(ADA, 0.2)), ("ben", _look(BEN, 0.7)))
    assert following.follow([_look(BEN, 0.2), _look(ADA, 0.7)]) == [ben, ada]


def test_two_beside_each_other_who_both_look_aside_stay_apart() -> None:
    following, both = _named(("ada", _look(ADA, 0.40)), ("ben", _look(BEN, 0.52)))
    assert following.follow([
        _look(NOBODY, 0.41, clear=False), _look(CLEO, 0.52, clear=False)]) == both


def test_a_face_out_of_sight_for_a_moment_is_still_there_and_then_has_left() -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    for _ in range(GONE - 1):
        following.follow([])
    assert following.faces == [ada] and following.left() == ()
    following.follow([])
    assert following.faces == [] and following.left() == ("ada",)


def test_surely_somebody_else_ends_a_name_at_once_and_gives_another_after_two() -> None:
    following, [face] = _named(("ada", _look(ADA)))
    for expected in (None, "ben"):
        assert following.follow([_look(ADA)]) == [face]
        following.name([(face, "ben")])
        assert face.person == expected


def test_two_faces_never_have_one_name() -> None:
    following, [first] = _named(("ada", _look(ADA, 0.1)))
    for _ in range(2):
        _, second = following.follow([_look(ADA, 0.1), _look(CLEO, 0.7)])
        following.name([(first, None), (second, "ada")])
    assert (first.person, second.person) == (None, "ada")


@pytest.mark.parametrize("nameable", [set(), {"ben"}])
def test_who_may_not_be_named_any_more_is_not(nameable) -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    following.only(nameable)
    following.follow([_look(ADA)])
    following.name([(ada, "ada")])
    assert ada.person is None  # what was sure before the no does not count after it


def test_after_the_camera_was_off_nobody_goes_on_and_no_number_comes_twice() -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    following.end()
    [again] = following.follow([_look(ADA)])
    assert again.person is None and again.number > ada.number
