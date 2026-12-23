"""Who hears that a group's music changed: the members of its unit, by one answer each time."""

from __future__ import annotations

import pytest

from nora.domain.api import ContractName
from nora.domain.changes import Change
from nora.music.app.audience import MusicChangeAudience

FAMILY = Change(ContractName.MUSIC, ("lists",), ("family",))


async def test_a_member_of_the_unit_hears_of_its_change_and_nobody_else_does() -> None:
    members = {"mei": ("family",), "ravi": ("other",)}

    async def units(person: str) -> tuple[str, ...]:
        return members.get(person, ())

    audience = MusicChangeAudience(units)
    mei, ravi = await audience.reach("mei"), await audience.reach("ravi")
    assert mei is not None and ravi is not None
    assert (mei.sees(FAMILY), ravi.sees(FAMILY)) == (True, False)
    assert not mei.sees(Change(ContractName.FILES, ("documents",), ("signal", "family")))
    members["mei"] = ()
    left = await audience.reach("mei")
    assert left is not None and left.lost_since(mei) and not left.sees(FAMILY)


async def test_a_reach_that_cannot_be_answered_is_no_reach() -> None:
    async def units(person: str) -> tuple[str, ...]:
        raise ConnectionError(person)

    assert await MusicChangeAudience(units).reach("mei") is None


@pytest.mark.parametrize("payload", ['{"contract":"music","collections":["lists"],"scope":[]}',
                                     '{"contract":"music","collections":["queue"],"scope":["u"]}'])
def test_a_music_notice_of_another_shape_is_unreadable(payload: str) -> None:
    from nora.domain.changes import decode_change
    assert decode_change(payload) is None
