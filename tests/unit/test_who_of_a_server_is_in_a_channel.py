"""A list that holds more than the room's people, as Discord's, which is its whole server's."""

from __future__ import annotations

from nora.engagement.self_presence import PresenceReader
from nora.policy import Conversation, Policy
from nora.testing import FakeRosterSource
from tests.test_whereis import GRANT, MILES, _cleared, _room, persons  # noqa: F401 - a fixture


async def test_a_list_with_who_is_not_in_the_room_locates_and_counts_only_who_is(
    persons,  # noqa: F811
):
    """Whoever cannot open the channel tells nothing there and hears nothing there, whether Nora
    knows them or not."""
    everyone = (MILES, GRANT, frozenset({"+85260000000"}), frozenset({"nobody she knows"}))

    async def cleared(*outside):
        room = _room(persons, members=everyone, outside=frozenset().union(*outside))
        return await _cleared(persons, room, people=("miles_novak", "grant_carver"))

    both = await cleared(*everyone[2:])
    assert both.locates(("miles_novak", "grant_carver")) and not both.unread
    assert both == await cleared(everyone[3], frozenset({"+85260000000"}))
    alone = await cleared(*everyone[1:])
    assert alone.locates(("miles_novak",)) and not alone.locates(("grant_carver",))
    assert (await cleared(*everyone)).unread


async def test_a_member_of_the_server_who_is_not_in_the_channel_is_not_counted_there() -> None:
    room = Conversation("discord", frozenset({"1/2"}), None, primary_id="1/2", unit="friends")
    servers = FakeRosterSource(platform="discord", outside=frozenset({"12"}), groups={
        "1/2": (frozenset({"11"}), frozenset({"12"}), frozenset({"13"}))})
    reader = PresenceReader(
        policy=Policy((room,), _by_id={("discord", "1/2"): room}), adapters={},
        rosters={"discord": servers}, self_ids=frozenset({"13"}))
    [listed] = (await reader.rooms(platform="discord", conversation_id="1/2")).rooms
    assert listed.members == 1
