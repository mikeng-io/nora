"""A list that holds more than the room's people, as Discord's, which is its whole server's."""

from __future__ import annotations

from nora.agent.clearance import Readers
from nora.agent.room import Room
from nora.agent.whereis import Circle
from nora.domain.lineage import LiveRoom
from nora.engagement.self_presence import PresenceReader
from nora.persons import load_persons
from nora.policy import Conversation, Policy
from nora.testing import FakeRosterSource
from tests.builders import room_lineage

PEOPLE = "\n".join(
    f'[persons.{who}]\nname = "{who.title()}"\n[[persons.{who}.signal]]\nuuid = "id-{who}"'
    for who in ("ana", "ben", "sam"))
ANA, BEN, SAM = (frozenset({f"id-{who}"}) for who in ("ana", "ben", "sam"))
NOBODY = frozenset({"nobody she knows"})


async def test_only_who_is_in_the_channel_is_located_there_and_counts_as_hearing_it(
    tmp_path,
) -> None:
    """Whoever cannot open the channel tells nothing there and hears nothing there, whether Nora
    knows them or not."""
    (tmp_path / "identity.toml").write_text(PEOPLE)
    persons = load_persons(tmp_path / "identity.toml")
    lineage = room_lineage(persons, "room", location=True, people=("ana", "ben"), circles=(
        Circle(circle_id="c", person_ids=frozenset({"ana", "ben"})),))

    async def cleared(*outside):
        view = await Room(
            platform="signal", conversation_id="room", persons=persons,
            roster_source=FakeRosterSource(
                groups={"room": (ANA, BEN, SAM, NOBODY)}, outside=frozenset().union(*outside)),
        ).scope()
        live = LiveRoom(frozenset(p.person_id for p in view.people), view.unnamed,
                        view.available, view.degraded)
        return (await Readers(lineage._access, lineage).clearance_for("signal", "room", live))[1]

    both = await cleared(SAM, NOBODY)
    assert both.locates(("ana", "ben")) and not both.unread
    alone = await cleared(BEN, SAM, NOBODY)
    assert alone.locates(("ana",)) and not alone.locates(("ben",))
    assert (await cleared(ANA, BEN, SAM, NOBODY)).unread


async def test_a_member_of_the_server_who_is_not_in_the_channel_is_not_counted_there() -> None:
    room = Conversation("discord", frozenset({"1/2"}), None, primary_id="1/2", unit="friends")
    servers = FakeRosterSource(platform="discord", outside=frozenset({"12"}), groups={
        "1/2": (frozenset({"11"}), frozenset({"12"}), frozenset({"13"}))})
    reader = PresenceReader(
        policy=Policy((room,), _by_id={("discord", "1/2"): room}), adapters={},
        rosters={"discord": servers}, self_ids=frozenset({"13"}))
    [listed] = (await reader.rooms(platform="discord", conversation_id="1/2")).rooms
    assert listed.members == 1
