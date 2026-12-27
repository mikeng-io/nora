"""A private chat is one person's: nobody else's own things are delivered in it."""


import pytest

from nora.access import IdentityAccess
from nora.domain.lineage import PLAY, ROW, Lineage, LineageEntry, LineageSnapshot, message
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission_proposals import RoomReference, RowFacts
from nora.persons import Persons
from nora.policy import Conversation, Policy

HOLDER, OTHER = "generated-holder", "generated-other"


class _Access:
    is_file_backend = False

    async def direct_holder(self, platform, conversation_id):
        return HOLDER

    async def lineage_snapshot(self, scopes):
        both = {scope.id: frozenset({HOLDER, OTHER}) for scope in scopes}
        return LineageSnapshot(both, both, (), {})


@pytest.mark.parametrize("subject,delivered", [(HOLDER, True), (OTHER, False)])
async def test_only_the_holders_own_play_is_delivered_in_a_private_chat(subject, delivered):
    policy = Policy((Conversation(
        "signal", frozenset({"generated-chat"}), None, primary_id="generated-chat",
        unit="generated-unit"),))
    admission = AdmissionIdentity(None, policy, access=_Access())
    row = RowFacts("generated-row", "claim", "observed", "current", "generated-unit",
                   lineage=Lineage.of({ROW: (LineageEntry(PLAY, subject),)}))
    chat = RoomReference("signal:generated-chat", "generated-unit", is_dm=True)
    assert await admission.delivery_permits(row, chat) is delivered


@pytest.mark.parametrize(("private", "location", "circles"), [
    (False, True, ("whole",)), (True, True, ("partial", "whole")), (False, False, ()),
])
async def test_a_saved_place_is_looked_for_only_in_circles_that_hold_everyone_there(
    private, location, circles,
):
    class _Circles(_Access):
        async def direct_addresses(self, _platform):
            return frozenset({"generated-chat"} if private else ())

        async def current_circles(self):
            return {"whole": frozenset({HOLDER, OTHER, "third"}), "partial": frozenset({HOLDER})}

        async def identity_ids(self, person):
            return (person, f"former-{person}")

    policy = Policy((Conversation(
        "signal", frozenset({"generated-chat"}), None, primary_id="generated-chat",
        unit="generated-unit", location=location),))
    admission = AdmissionIdentity(None, policy, access=_Circles())
    around = await admission.circles_around("generated-unit", "signal:generated-chat")
    assert tuple(around) == circles
    if private:
        assert around["partial"] == {HOLDER, f"former-{HOLDER}"}


@pytest.mark.parametrize(("written_in", "delivered"), [("wide", True), ("narrow", False)])
async def test_what_was_written_in_a_room_is_delivered_only_where_its_people_are(
    written_in, delivered,
):
    """Whatever it cites besides: here only the room that it is delivered in."""
    people = {"narrow": frozenset({HOLDER}), "wide": frozenset({HOLDER, OTHER}),
              "here": frozenset({HOLDER, OTHER})}
    policy = Policy(tuple(Conversation(
        "signal", frozenset({key}), named, primary_id=key, unit="generated-unit",
    ) for key, named in people.items()))
    admission = AdmissionIdentity(None, policy, access=IdentityAccess.for_files(
        Persons({}, {}), policy))
    row = RowFacts("generated-row", "claim", "observed", "current", "generated-unit",
                   origin_room=f"signal:{written_in}",
                   lineage=Lineage.of({ROW: (message("signal:here"),)}))
    here = RoomReference("signal:here", "generated-unit", is_dm=False)
    assert await admission.delivery_permits(row, here) is delivered
