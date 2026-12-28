"""Who the camera of a call shows: a name needs a sure answer in several pictures and a yes that
still stands, and nothing is said twice or guessed. Generated faces."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nora.domain.faces import FoundFace
from nora.domain.in_view import PictureLookedAt, WhoIsInView, may_mean
from nora.media.app.live_view import CLAIM_SECONDS, STALE_SECONDS, LiveView
from nora.media.domain.face_references import FaceReference, LearnedFace
from nora.media.domain.recognition import PersonStanding
from nora.testing.faces import FakeFaceFinder

UNIT = "generated-unit"
NAMES = {"ada": "Ada", "ben": "Ben", "cleo": "Cleo"}


def _vector(*parts: float) -> tuple[float, ...]:
    length = math.hypot(*parts)
    return tuple(p / length for p in parts) + (0.0,) * (128 - len(parts))


ADA, BEN, STRANGER = _vector(1), _vector(0, 1), _vector(0, 0, 1)


class Camera:
    def __init__(self) -> None:
        self.finder = FakeFaceFinder()
        self.standing = dict.fromkeys(NAMES, "nameable")
        self.said: asyncio.Queue[tuple[str, list[str], int]] = asyncio.Queue()
        self.may_be_you: bool | None = None
        self.whole: list[WhoIsInView] = []
        self.pictures: list[PictureLookedAt] = []
        self.now = 100.0
        self.view = LiveView(
            unit=UNIT, caller="cleo", finder=self.finder, references=self, name_of=self._name,
            member_called=self._member_called, clock=lambda: self.now)
        self._shown = 0

    async def _name(self, person: str) -> str | None:
        return NAMES.get(person)

    async def _member_called(self, unit: str, name: str) -> bool:
        assert unit == UNIT
        return name in NAMES.values()

    async def held(self, unit: str) -> tuple[FaceReference, ...]:
        assert unit == UNIT
        return tuple(FaceReference(uuid4(), UNIT, person, LearnedFace(
            vector, FakeFaceFinder.fingerprint, "0" * 64, f"post-{person}",
            datetime(2026, 1, 1, tzinfo=UTC), {})) for person, vector in (
                ("ada", ADA), ("ben", BEN)))

    async def standings(self, unit, people):
        return {person: PersonStanding((person,), self.standing[person]) for person in people}

    async def show(self, *faces: tuple[float, ...], turned: float = 0.0,
                   at: tuple[int, ...] | None = None) -> None:
        """One more picture, looked at before this returns. Its faces stand side by side, or `at`
        so many pixels from the left."""
        self._shown += 1
        picture = b"\xff\xd8\xff" + str(self._shown).encode()
        self.finder.faces[picture] = tuple(
            FoundFace((left, 0, 100, 100), 0.99, 100, 500.0, turned, face)
            for face, left in zip(faces, at or range(0, 250 * len(faces), 250), strict=True))
        self.view.see(picture, self._shown)
        await self.looked()

    async def looked(self) -> None:
        for _ in range(20):
            await asyncio.sleep(0)

    def told(self) -> list[tuple[str, list[str], int]]:
        return [self.said.get_nowait() for _ in range(self.said.qsize())]


@pytest.fixture
async def camera() -> AsyncIterator[Camera]:
    camera = Camera()

    async def told(who: WhoIsInView) -> None:
        camera.may_be_you = who.may_be_caller
        camera.whole.append(who)
        names = [one.name for one in who.people if one.name]
        camera.said.put_nowait((
            "ok" if who.known else "unavailable", names, len(who.people) - len(names)))

    async def looked(picture: PictureLookedAt) -> None:
        camera.pictures.append(picture)

    task = asyncio.create_task(camera.view.run(told, looked))
    yield camera
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_name_is_told_after_two_sure_pictures_and_only_once(camera) -> None:
    await camera.show(ADA)
    assert camera.told() == []
    await camera.show(ADA)
    await camera.show(ADA)
    assert camera.told() == [("ok", ["Ada"], 0)]


async def test_two_people_and_somebody_unknown_are_told_apart(camera) -> None:
    for _ in range(3):
        await camera.show(ADA, BEN, STRANGER)
    assert camera.told() == [("ok", ["Ada", "Ben"], 1)]


async def test_a_face_between_two_people_is_nobody_by_name(camera) -> None:
    for _ in range(3):
        await camera.show(_vector(1, 1))
    assert camera.told() == [("ok", [], 1)]


async def test_a_no_takes_the_name_away_with_the_next_picture(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    camera.told()
    camera.standing["ada"] = "off"
    await camera.show(ADA)
    [(status, names, _others)] = camera.told()
    assert (status, names) == ("ok", [])


async def test_whoever_is_not_nameable_is_only_counted(camera) -> None:
    camera.standing["ben"] = "off"
    for _ in range(3):
        await camera.show(BEN)
    assert camera.told() == [("ok", [], 1)]


async def test_an_empty_view_is_told_as_nobody(camera) -> None:
    for _ in range(3):
        await camera.show()
    assert camera.told() == [("ok", [], 0)]


async def test_a_finder_that_is_down_is_told_as_unknown_and_never_as_nobody(camera) -> None:
    camera.finder.down = True
    for _ in range(3):
        await camera.show(ADA)
    assert camera.told() == [("unavailable", [], 0)]


async def test_after_the_camera_was_off_who_is_there_is_told_anew(camera) -> None:
    for _ in range(2):
        await camera.show(ADA)
    camera.view.off()
    await camera.looked()
    await camera.show(ADA)
    assert camera.told() == [("ok", ["Ada"], 0)]
    await camera.show(ADA)
    assert camera.told() == [("ok", ["Ada"], 0)]


async def test_a_picture_looked_at_while_the_camera_went_off_counts_for_nothing(camera) -> None:
    await camera.show(ADA)
    slow, find = asyncio.Event(), camera.finder.find_faces

    async def held_up(data: bytes):
        await slow.wait()
        return await find(data)

    camera.view._finder = SimpleNamespace(find_faces=held_up)
    await camera.show(ADA)
    camera.view.off()
    slow.set()
    await camera.looked()
    assert camera.told() == []


async def test_only_the_newest_picture_waits(camera) -> None:
    slow = asyncio.Event()
    find = camera.finder.find_faces

    async def held_up(data: bytes):
        await slow.wait()
        return await find(data)

    camera.view._finder = SimpleNamespace(find_faces=held_up)
    for number in range(5):
        camera.view.see(b"\xff\xd8\xff" + f"p{number}".encode())
        await asyncio.sleep(0)
    slow.set()
    await camera.looked()
    assert len(camera.finder.calls) <= 2 and camera.finder.calls[-1].endswith(b"p4")


async def test_the_caller_is_known_for_the_call_once_they_say_the_face_is_theirs(camera) -> None:
    for _ in range(2):
        await camera.show(STRANGER)
    assert camera.told() == [("ok", [], 1)] and camera.may_be_you
    camera.view.claim()
    for _ in range(2):
        await camera.show(STRANGER)
    assert camera.told() == [("ok", ["Cleo"], 0)] and not camera.may_be_you
    camera.view.off()
    await camera.looked()
    for _ in range(2):  # the camera was off meanwhile, and it is still the same call
        await camera.show(STRANGER)
    assert camera.told() == [("ok", ["Cleo"], 0)]


async def test_beside_a_friend_only_the_unknown_face_becomes_the_callers(camera) -> None:
    for _ in range(2):
        await camera.show(ADA, STRANGER)
    assert camera.told() == [("ok", ["Ada"], 1)] and camera.may_be_you
    camera.view.claim()
    for _ in range(2):
        await camera.show(ADA, STRANGER)
    assert camera.told() == [("ok", ["Ada", "Cleo"], 0)]


@pytest.mark.parametrize("faces", [(), (ADA,), (STRANGER, _vector(0, 0, 0, 1))])
async def test_a_claim_with_no_single_unknown_face_names_nobody_and_lapses(camera, faces) -> None:
    camera.view.claim()
    for _ in range(3):
        await camera.show(*faces)
    camera.told()
    camera.now += CLAIM_SECONDS
    for _ in range(4):
        await camera.show(STRANGER)
    assert camera.told()[-1] == ("ok", [], 1)


@pytest.mark.parametrize(("face", "names", "others"), [(ADA, ["Ada"], 0), (STRANGER, [], 1)])
async def test_one_picture_in_which_the_face_was_missed_changes_nothing(
    camera, face, names, others,
) -> None:
    for _ in range(3):
        await camera.show(face)
    assert camera.told() == [("ok", names, others)]
    await camera.show()
    await camera.show(face)
    assert camera.told() == []


async def test_a_claimed_caller_missed_once_beside_a_friend_stays_known(camera) -> None:
    camera.view.claim()
    for _ in range(4):
        await camera.show(ADA, STRANGER)
    assert camera.told()[-1] == ("ok", ["Ada", "Cleo"], 0)
    await camera.show(ADA)
    await camera.show(ADA, STRANGER)
    assert camera.told() == []


async def test_a_no_counts_also_while_no_face_is_found(camera) -> None:
    for _ in range(3):
        await camera.show(ADA, STRANGER)
    camera.told()
    camera.standing["ada"] = "off"
    for _ in range(3):
        await camera.show()
    assert all(names == [] for _, names, _ in camera.told())


async def test_a_press_is_answered_by_the_first_picture_that_knows_the_caller(camera) -> None:
    camera.view.claim()
    for _ in range(2):
        await camera.show(STRANGER)
    camera.view.claim()  # once more, though they are known by now
    await camera.show(STRANGER)
    for _ in range(4):
        await camera.show(_vector(0, 0, 0, 1))
    assert camera.told()[-1] == ("ok", [], 1)


async def test_nothing_is_claimed_while_somebody_elses_choice_cannot_be_read(camera) -> None:
    camera.standing["ada"] = "unreadable"
    camera.view.claim()
    for _ in range(4):
        await camera.show(ADA)
    assert camera.told() == [("ok", [], 1)] and not camera.may_be_you


async def test_who_has_left_is_told_as_gone(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    camera.told()
    for _ in range(3):
        await camera.show()
    assert camera.told() == [("ok", [], 0)]


async def test_a_claim_ends_when_the_camera_goes_off(camera) -> None:
    camera.view.claim()
    camera.view.off()
    await camera.looked()
    for _ in range(2):
        await camera.show(STRANGER)
    assert camera.told() == [("ok", [], 1)]


#: Ada from the side: like her, and not surely her.
ADA_TURNED = _vector(0.45, 0, 0, 0.89)


async def test_a_friend_seen_from_the_side_keeps_their_name(camera) -> None:
    for _ in range(2):
        await camera.show(ADA)
    camera.told()
    camera.view.claim()
    await camera.show(ADA_TURNED)
    for _ in range(4):
        await camera.show(_vector(0.62, 0, 0, 0.78))  # she, still nearer to that than to her post
    assert all("Cleo" not in names for _, names, _ in camera.told())


async def test_who_is_surely_somebody_is_never_the_caller_however_like_them(camera) -> None:
    camera.view.claim()
    for _ in range(2):
        await camera.show(_vector(0.35, 0, 0, 0.94))
    assert camera.told() == [("ok", ["Cleo"], 0)]
    for _ in range(4):
        await camera.show(_vector(0.62, 0, 0, 0.78))
    assert camera.told()[-1] == ("ok", ["Ada"], 0)


async def test_a_claim_does_not_outlast_an_outage(camera) -> None:
    camera.view.claim()
    camera.finder.down = True
    for _ in range(3):
        await camera.show(STRANGER)
    camera.now += CLAIM_SECONDS
    camera.finder.down = False
    for _ in range(4):
        await camera.show(STRANGER)
    assert camera.told()[-1] == ("ok", [], 1)


@pytest.mark.parametrize("standing", ["off", "left", "unreadable"])
async def test_a_caller_who_may_not_be_recognised_can_claim_nothing(camera, standing) -> None:
    camera.standing["cleo"] = standing
    camera.view.claim()
    for _ in range(4):
        await camera.show(STRANGER)
    assert camera.told() == [("ok", [], 1)] and not camera.may_be_you


async def test_the_callers_own_no_ends_what_they_claimed_with_the_next_picture(camera) -> None:
    camera.view.claim()
    for _ in range(3):
        await camera.show(STRANGER)
    camera.told()
    camera.standing["cleo"] = "off"
    await camera.show(STRANGER)
    assert camera.told() == [("ok", [], 1)]


async def test_a_camera_that_goes_off_during_the_look_leaves_nothing_claimed(camera) -> None:
    slow, find = asyncio.Event(), camera.finder.find_faces

    async def held_up(data: bytes):
        await slow.wait()
        return await find(data)

    camera.view._finder = SimpleNamespace(find_faces=held_up)
    camera.view.claim()
    await camera.show(STRANGER)
    camera.view.off()
    slow.set()
    await camera.looked()
    for _ in range(4):
        await camera.show(STRANGER)
    assert camera.told() == [("ok", [], 1)]


#: A face so far to the side that it is like nobody, Ada's among them.
SIDE = _vector(0.1, 0, 0, 0, 1)


async def test_who_looks_aside_for_long_keeps_their_name_and_is_no_news(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    camera.told()
    for _ in range(8):
        await camera.show(SIDE, turned=0.5)
    assert camera.pictures[-1].faces[0].name == "Ada"
    await camera.show(ADA)
    assert camera.told() == []


async def test_somebody_else_in_the_same_seat_does_not_get_the_name(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    await camera.show(STRANGER)
    assert camera.pictures[-1].faces[0].name is None
    await camera.show(STRANGER)
    assert camera.told()[-1] == ("ok", [], 1)
    assert "Ada" in [name for who in camera.whole for name in who.left]


async def test_who_comes_back_is_told_as_that_and_not_as_new(camera) -> None:
    for _ in range(2):
        await camera.show(ADA)
    for _ in range(3):
        await camera.show()
    for _ in range(2):
        await camera.show(ADA)
    first, gone, again = camera.whole
    assert not first.people[0].came_back
    assert gone.left == ("Ada",) and not gone.people
    assert again.people[0].came_back and again.people[0].number != first.people[0].number


async def test_people_are_told_from_left_to_right_and_each_mark_is_on_its_own_face(camera) -> None:
    for _ in range(2):
        await camera.show(ADA, STRANGER, BEN, at=(800, 400, 0))
    assert [one.name for one in camera.whole[-1].people] == ["Ben", None, "Ada"]
    assert [(face.name, face.box[0]) for face in camera.pictures[-1].faces] == [
        ("Ada", 0.8), (None, 0.4), ("Ben", 0.0)]


async def test_a_likeness_is_shown_only_of_whom_it_names(camera) -> None:
    close = _vector(0.45, 0, 0, 0.89)  # like Ada, and not enough to say so
    for _ in range(3):
        await camera.show(close, BEN)
    unknown, ben = camera.pictures[-1].faces
    assert unknown.name is None and unknown.likeness is None
    assert ben.name == "Ben" and ben.likeness == pytest.approx(1.0)


async def test_a_no_while_looking_aside_takes_the_name_with_the_next_picture(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    camera.standing["ada"] = "off"
    await camera.show(SIDE, turned=0.5)
    assert camera.pictures[-1].faces[0].name is None
    camera.standing["ada"] = "nameable"
    await camera.show(SIDE, turned=0.5)
    assert camera.pictures[-1].faces[0].name is None


async def test_somebody_a_little_like_a_friend_in_their_seat_is_not_long_them(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    alike = _vector(0.45, 0, 0, 0.89)
    for _ in range(4):
        await camera.show(alike)
    assert camera.pictures[-1].faces[0].name is None
    for _ in range(4):  # and nobody comes to the name by being like that one
        await camera.show(_vector(0, 0, 0, 1))
    assert camera.pictures[-1].faces[0].name is None


async def test_after_a_long_time_without_a_look_nobody_goes_on_by_their_place(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    camera.now += STALE_SECONDS + 1
    await camera.show(SIDE, turned=0.5)
    assert camera.pictures[-1].faces[0].name is None


async def test_while_a_face_is_there_it_is_never_said_that_nobody_is(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    for _ in range(4):
        await camera.show(STRANGER)  # who took her seat
    assert camera.told() == [("ok", ["Ada"], 0), ("ok", [], 1)]
    assert camera.whole[-1].left == ("Ada",)


async def test_a_face_missed_while_another_begins_is_not_told_as_one_more(camera) -> None:
    for _ in range(3):
        await camera.show(ADA, BEN)
    camera.told()
    for _ in range(3):
        await camera.show(BEN, STRANGER, at=(250, 700))
    assert [names for _, names, _ in camera.told()] == [["Ben"]]
    assert len(camera.whole[-1].people) == 2


async def test_who_never_left_does_not_come_back_after_an_outage(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    camera.finder.down = True
    for _ in range(5):
        await camera.show(ADA)
    camera.finder.down = False
    for _ in range(3):
        await camera.show(ADA)
    assert camera.whole[-1].people[0].name == "Ada" and not camera.whole[-1].people[0].came_back


async def test_nobody_goes_on_by_their_place_after_an_outage(camera) -> None:
    for _ in range(3):
        await camera.show(ADA)
    camera.finder.down = True
    for _ in range(5):
        await camera.show(ADA)
    camera.finder.down = False
    await camera.show(SIDE, turned=0.5)
    assert camera.pictures[-1].faces[0].name is None


async def test_a_name_that_cannot_be_read_once_does_not_end_the_view(camera) -> None:
    name_of = camera.view._name_of

    async def broken(_person: str) -> str:
        raise OSError

    for _ in range(3):
        await camera.show(ADA)
    camera.view._name_of = broken
    await camera.show(ADA)
    camera.view._name_of = name_of
    for _ in range(2):
        await camera.show(ADA, BEN)
    assert camera.told()[-1] == ("ok", ["Ada", "Ben"], 0)


async def test_who_lost_their_name_for_a_moment_and_never_left_does_not_come_back(camera) -> None:
    for _ in range(3):
        await camera.show(ADA, BEN)
    await camera.show(SIDE, turned=0.5)  # she looks aside while he is missed
    for _ in range(3):
        await camera.show(ADA, BEN)
    assert camera.whole[-1].people[0].name == "Ada"
    assert not any(one.came_back for who in camera.whole for one in who.people)


async def test_who_was_there_before_the_camera_was_off_comes_back(camera) -> None:
    for _ in range(2):
        await camera.show(ADA)
    camera.view.off()
    await camera.looked()
    for _ in range(2):
        await camera.show(ADA)
    assert camera.whole[-1].people[0].came_back


#: Another whom she does not know.
ELSEWHERE = _vector(0, 0, 0, 1)


async def _named(camera: Camera, face: tuple[float, ...], name: str = "Paul") -> None:
    """The caller says who the only one in view is, and she takes it."""
    for _ in range(2):
        await camera.show(face)
    assert await camera.view.name(camera.pictures[-1].faces[0].number, name)
    for _ in range(2):
        await camera.show(face)


async def test_whom_the_caller_names_is_known_until_the_call_ends_and_only_by_their_word(
    camera,
) -> None:
    await _named(camera, STRANGER)
    assert camera.told() == [("ok", [], 1), ("ok", ["Paul"], 0)]
    assert camera.whole[-1].people[0].by_caller and camera.pictures[-1].faces[0].by_caller
    camera.view.off()
    await camera.looked()
    for _ in range(2):
        await camera.show(ADA, STRANGER)
    assert camera.told() == [("ok", ["Ada", "Paul"], 0)]
    assert [one.by_caller for one in camera.whole[-1].people] == [False, True]


async def test_a_members_name_is_refused_and_names_nobody(camera) -> None:
    for _ in range(2):
        await camera.show(STRANGER)
    assert not await camera.view.name(camera.pictures[-1].faces[0].number, "Ben")
    for _ in range(3):
        await camera.show(STRANGER)
    assert camera.told() == [("ok", [], 1)]


@pytest.mark.parametrize("face", [ADA, _vector(0.45, 0, 0, 0.89)])
async def test_a_face_that_somebody_she_knows_may_have_gets_no_other_name(camera, face) -> None:
    await _named(camera, face)
    for _ in range(3):
        await camera.show(face)
    assert "Paul" not in [name for _, names, _ in camera.told() for name in names]


async def test_what_was_said_of_a_face_that_may_be_a_friends_is_not_kept_for_it(camera) -> None:
    await _named(camera, _vector(0.45, 0, 0, 0.89))  # like Ada, and not enough to say so
    for _ in range(4):
        await camera.show(_vector(0.35, 0, 0, 0.94))  # the same one, a little less like her
    assert [face.name for picture in camera.pictures for face in picture.faces] == [None] * 8


async def test_only_the_face_that_was_pressed_is_named(camera) -> None:
    for _ in range(2):
        await camera.show(STRANGER, ELSEWHERE)
    assert await camera.view.name(camera.pictures[-1].faces[1].number, "Paul")
    for _ in range(2):
        await camera.show(STRANGER, ELSEWHERE)
    assert [face.name for face in camera.pictures[-1].faces] == [None, "Paul"]


async def test_a_face_turned_away_is_named_only_once_it_is_seen_clearly(camera) -> None:
    for _ in range(2):
        await camera.show(STRANGER, turned=0.5)
    await camera.view.name(camera.pictures[-1].faces[0].number, "Paul")
    for _ in range(3):
        await camera.show(STRANGER, turned=0.5)
    assert camera.pictures[-1].faces[0].name is None
    for _ in range(2):
        await camera.show(STRANGER)
    assert camera.pictures[-1].faces[0].name == "Paul"


async def test_a_name_for_a_face_that_left_lapses(camera) -> None:
    for _ in range(2):
        await camera.show(STRANGER)
    await camera.view.name(camera.pictures[-1].faces[0].number, "Paul")
    for _ in range(3):
        await camera.show()
    camera.now += CLAIM_SECONDS
    for _ in range(3):
        await camera.show(STRANGER)
    assert camera.pictures[-1].faces[0].name is None


async def test_a_name_said_anew_replaces_what_was_said_of_that_face(camera) -> None:
    await _named(camera, STRANGER, "Poul")
    await camera.view.name(camera.pictures[-1].faces[0].number, "Paul")
    for _ in range(3):
        await camera.show(STRANGER)
    assert camera.told()[-1] == ("ok", ["Paul"], 0)
    camera.view.off()
    await camera.looked()
    for _ in range(2):
        await camera.show(STRANGER)
    assert camera.told()[-1] == ("ok", ["Paul"], 0)


async def test_a_name_said_of_another_face_leaves_the_first(camera) -> None:
    for _ in range(2):
        await camera.show(STRANGER, ELSEWHERE)
    first, second = (face.number for face in camera.pictures[-1].faces)
    for number in (first, second):
        await camera.view.name(number, "Paul")
        for _ in range(3):
            await camera.show(STRANGER, ELSEWHERE)
    assert [face.name for face in camera.pictures[-1].faces] == [None, "Paul"]


async def test_whom_the_caller_named_is_not_the_caller(camera) -> None:
    await _named(camera, STRANGER)
    camera.view.off()
    await camera.looked()
    camera.view.claim()
    for _ in range(3):
        await camera.show(STRANGER)
    assert camera.told()[-1] == ("ok", ["Paul"], 0) and not camera.may_be_you


async def test_the_callers_own_face_gets_no_other_name(camera) -> None:
    camera.view.claim()
    for _ in range(3):
        await camera.show(STRANGER)
    await camera.view.name(camera.pictures[-1].faces[0].number, "Paul")
    for _ in range(3):
        await camera.show(STRANGER)
    assert camera.told()[-1] == ("ok", ["Cleo"], 0)


async def test_a_face_that_may_be_the_callers_own_gets_no_other_name(camera) -> None:
    camera.view.claim()
    for _ in range(2):
        await camera.show(STRANGER)
    camera.view.off()
    await camera.looked()
    await _named(camera, _vector(0, 0, 0.45, 0.89))  # like theirs, and not enough to say so
    assert [picture.faces[0].name for picture in camera.pictures[-4:]] == [None] * 4


async def test_nobody_is_known_by_word_while_somebodys_choice_cannot_be_read(camera) -> None:
    await _named(camera, STRANGER)
    camera.standing["ada"] = "unreadable"
    await camera.show(STRANGER)
    assert camera.pictures[-1].faces[0].name is None
    await camera.view.name(camera.pictures[-1].faces[0].number, "Paula")
    for _ in range(4):
        await camera.show(STRANGER)
    assert [picture.faces[0].name for picture in camera.pictures[-4:]] == [None] * 4


async def test_any_caller_may_name_somebody_also_one_who_is_not_recognised(camera) -> None:
    camera.standing["cleo"] = "off"
    await _named(camera, STRANGER)
    assert camera.told()[-1] == ("ok", ["Paul"], 0)


async def test_a_name_that_is_checked_while_the_camera_goes_off_is_past(camera) -> None:
    for _ in range(2):
        await camera.show(STRANGER)
    number, checked = camera.pictures[-1].faces[0].number, asyncio.Event()

    async def slowly(_unit: str, _name: str) -> bool:
        await checked.wait()
        return False

    camera.view._member_called = slowly
    naming = asyncio.create_task(camera.view.name(number, "Paul"))
    await camera.looked()
    camera.view.off()
    checked.set()
    assert await naming
    assert camera.view._to_name is None


@pytest.mark.parametrize(("said", "called", "may"), [
    ("ada", "Ada Example", True), ("Example", "Ada Example", True), ("Ada", "Ada", True),
    ("A.d.a", "Ada", True),
    ("Ada_", "Ada", True), ("大文", "陳大文", True), ("ＡＤＡ", "Ada", True),
    ("Ada from work", "Ada", False), ("Adam", "Ada", False), ("Paul", "Ada Example", False),
    ("·", "Ada", False),
])
def test_a_name_may_be_a_members_when_it_is_a_part_of_theirs(said, called, may) -> None:
    assert may_mean(said, called) is may
