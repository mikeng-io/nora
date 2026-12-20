"""A private chat is one person's: nobody else's own things are delivered in it."""


import pytest

from nora.domain.lineage import PLAY, ROW, Lineage, LineageEntry, LineageSnapshot
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission_proposals import RoomReference, RowFacts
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
