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
from nora.media.app.live_view import CLAIM_SECONDS, LiveView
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
        self.now = 100.0
        self.view = LiveView(
            unit=UNIT, caller="cleo", finder=self.finder, references=self, name_of=self._name,
            clock=lambda: self.now)
        self._shown = 0

    async def _name(self, person: str) -> str | None:
        return NAMES.get(person)

    async def held(self, unit: str) -> tuple[FaceReference, ...]:
        assert unit == UNIT
        return tuple(FaceReference(uuid4(), UNIT, person, LearnedFace(
            vector, FakeFaceFinder.fingerprint, "0" * 64, f"post-{person}",
            datetime(2026, 1, 1, tzinfo=UTC), {})) for person, vector in (
                ("ada", ADA), ("ben", BEN)))

    async def standings(self, unit, people):
        return {person: PersonStanding((person,), self.standing[person]) for person in people}

    async def show(self, *faces: tuple[float, ...]) -> None:
        """One more picture, looked at before this returns."""
        self._shown += 1
        picture = b"\xff\xd8\xff" + str(self._shown).encode()
        self.finder.faces[picture] = tuple(
            FoundFace((0, 0, 100, 100), 0.99, 100, 500.0, 0.0, face) for face in faces)
        self.view.see(picture)
        await self.looked()

    async def looked(self) -> None:
        for _ in range(20):
            await asyncio.sleep(0)

    def told(self) -> list[tuple[str, list[str], int]]:
        return [self.said.get_nowait() for _ in range(self.said.qsize())]


@pytest.fixture
async def camera() -> AsyncIterator[Camera]:
    camera = Camera()

    async def told(status: str, names: list[str], others: int, may_be_you: bool) -> None:
        camera.may_be_you = may_be_you
        camera.said.put_nowait((status, names, others))

    task = asyncio.create_task(camera.view.run(told))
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
