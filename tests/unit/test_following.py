"""Faces held together from picture to picture: a name stays with its face, and with no other."""

from __future__ import annotations

import math

import pytest

from nora.media.domain.following import GONE, LOOKED, Followed, Following, Look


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
        following.name([
            (face, person, 1.0) for face, (person, _) in zip(faces, people, strict=True)])
    assert [face.person for face in faces] == [person for person, _ in people]
    return following, faces


def test_one_sure_answer_is_no_name() -> None:
    following = Following()
    [face] = following.follow([_look(ADA)])
    following.name([(face, "ada", None)])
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
        following.name([(face, "ben", 0.7)])
        assert face.person == expected


def test_two_faces_never_have_one_name() -> None:
    following, [first] = _named(("ada", _look(ADA, 0.1)))
    for _ in range(2):
        _, second = following.follow([_look(ADA, 0.1), _look(CLEO, 0.7)])
        following.name([(first, None, 0.6), (second, "ada", None)])
    assert (first.person, second.person) == (None, "ada")


@pytest.mark.parametrize("nameable", [set(), {"ben"}])
def test_who_may_not_be_named_any_more_is_not(nameable) -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    following.only(nameable)
    following.follow([_look(ADA)])
    following.name([(ada, "ada", None)])
    assert ada.person is None  # what was sure before the no does not count after it


def test_after_the_camera_was_off_nobody_goes_on_and_no_number_comes_twice() -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    following.end()
    [again] = following.follow([_look(ADA)])
    assert again.person is None and again.number > ada.number


def test_a_clear_face_that_is_not_like_its_person_loses_the_name_at_once() -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    following.follow([_look(ADA)])
    following.name([(ada, None, 0.39)])
    assert ada.person is None


def test_a_name_that_no_clear_picture_is_sure_of_any_more_is_lost_and_a_turned_one_is_not_counted(
) -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    for like in (0.45, None) * (LOOKED - 1):
        following.name([(ada, None, like)])
    assert ada.person == "ada"
    following.name([(ada, None, 0.45)])
    assert ada.person is None


def test_nobody_is_followed_by_place_over_a_picture_that_missed_them() -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    following.follow([])
    [other] = following.follow([_look(NOBODY, clear=False)])
    assert other is not ada and other.person is None


def test_a_turned_face_beside_the_place_of_another_is_a_new_one() -> None:
    following, [ada] = _named(("ada", _look(ADA, 0.4)))
    [other] = following.follow([_look(NOBODY, 0.48, clear=False)])
    assert other is not ada and other.person is None


def test_two_who_look_aside_before_a_camera_that_moves_never_get_each_others_names() -> None:
    for places in ((0.52, 0.64), (0.28, 0.40)):  # by one place, to either side
        following, _ = _named(("ada", _look(ADA, 0.40)), ("ben", _look(BEN, 0.52)))
        after = following.follow([_look(NOBODY, left, clear=False) for left in places])
        assert [face.person for face in after] == [None, None]


def test_who_is_left_of_two_when_the_camera_moves_does_not_get_the_name_of_the_other() -> None:
    following, _ = _named(("ada", _look(ADA, 0.40)), ("ben", _look(BEN, 0.52)))
    [ben] = following.follow([_look(NOBODY, 0.40, clear=False)])
    assert ben.person is None


def test_where_one_of_two_cannot_be_told_neither_takes_a_doubtful_face() -> None:
    following, _ = _named(("ada", _look(ADA, 0.40)), ("ben", _look(BEN, 0.50)))
    after = following.follow([
        _look(NOBODY, 0.445, clear=False), _look(CLEO, 0.47, clear=False)])
    assert [face.person for face in after] == [None, None]


def test_a_face_of_one_picture_that_was_none_costs_nobody_their_name() -> None:
    following, [ada] = _named(("ada", _look(ADA)))
    following.follow([_look(ADA), _look(CLEO, 0.8)])
    assert following.follow([_look(NOBODY, clear=False)]) == [ada]
    assert ada.person == "ada"
