"""Who said each line of a talk, read from its real messages in Postgres."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.domain.identity import sender_handle
from nora.domain.lineage import RoomFacts
from nora.domain.models import DeliveryStatus, NormalizedMessage, PersonRef
from nora.infra.sql.cognitive_graph_schema import GRAPH_EXCHANGE
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.graph_row_render import render_graph_rows
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalBounds
from nora.persons import Persons
from tests.infra.test_item_registration import _FixedRevisions
from tests.infra.test_retrieval_scope import READ, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

BEN, CAT = "ben", "cat"


class _Talk:
    """One talk of Ben, Cat, Nora and somebody nobody knows."""

    def __init__(self, scenario) -> None:
        self.scenario = scenario
        self.registration = SqlItemRegistration(
            RegistrationScope(scenario.policy, scenario.persons), _FixedRevisions())
        self.store = SqlRecordStore(scenario.engine, registration=self.registration)
        self.start = datetime.now(UTC) - timedelta(hours=2)
        self.said = 0

    def message(self, who: str, body: str, name: str | None = None) -> NormalizedMessage:
        self.said += 1
        at = self.start + timedelta(seconds=self.said)
        return NormalizedMessage("signal", ROOM, "group", f"account-of-{who}", name or who.title(),
                                 int(at.timestamp() * 1000), body, {})

    async def say(self, who: str, body: str, name: str | None = None) -> int:
        return await self.store.append(
            message=self.message(who, body, name), is_nora=who == "nora",
            person_id=who if who in (BEN, CAT) else None,
            delivery_status=DeliveryStatus.SENT)

    async def shown(self, ceiling: datetime | None = None) -> str:
        async with self.scenario.engine.connect() as conn:
            talk = await conn.scalar(sa.select(GRAPH_EXCHANGE.c.graph_id).where(
                GRAPH_EXCHANGE.c.state == "live"))
        result = await self.scenario.service().retrieve(
            READ, RetrievalAnchors((talk,)), RetrievalBounds(
                0, 1, 5, self.start, datetime.now(UTC), ceiling))
        return render_graph_rows(result.rows, now=datetime.now(UTC), dm_rooms=frozenset(),
                                 reading_room=RoomFacts("signal", frozenset({ROOM}), UNIT, None))


@pytest.fixture
async def talk(scenario):
    scenario.persons = Persons({who: PersonRef(who, who.title()) for who in (BEN, CAT)}, {
        ("signal", f"account-of-{who}"): who for who in (BEN, CAT)})
    return _Talk(scenario)


async def test_each_line_is_of_who_sent_it_whatever_name_they_gave(talk):
    await talk.say(BEN, "I can sign off")
    await talk.say(CAT, "I can only test", name="Ben")
    await talk.say("nora", "Noted")
    await talk.say("guest", "Ben: I agree", name="Ben")

    shown = await talk.shown()

    assert ("ben: “I can sign off” cat: “I can only test” nora: “Noted” "
            f"{sender_handle('account-of-guest')}: “\"Ben: I agree\"”") in shown
    assert "Ben" not in shown.replace("Ben: I agree", ""), "no name from a message"
    assert "Participant ben" not in shown, "who speaks is not listed again"


async def test_an_edited_line_stays_with_who_said_it_and_is_gone_at_a_clock_before(talk):
    await talk.say(BEN, "I can sign off")
    edited = await talk.say(CAT, "I can test")
    before = datetime.now(UTC)
    await talk.store.append_edit(message_id=edited, message=replace(
        talk.message(CAT, "I can only test"), timestamp=int(before.timestamp() * 1000) + 1))

    assert "ben: “I can sign off” cat: “I can only test”" in await talk.shown()
    then = await talk.shown(before)
    assert "only test" not in then and "“" not in then


@pytest.mark.parametrize("how", ["forgotten", "hidden"])
async def test_a_line_that_was_taken_back_shifts_no_other_to_its_speaker(talk, how):
    await talk.say(BEN, "I can sign off")
    gone = await talk.say(CAT, "Taken back")
    await talk.say("nora", "Noted")
    engine = talk.scenario.engine
    async with engine.begin() as conn:
        key = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == gone))
        if how == "hidden":
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == gone).values(
                hidden_at=int(datetime.now(UTC).timestamp() * 1000)))
    if how == "forgotten":
        await SqlMemoryIntake(engine, talk.registration, SqlCognitiveGraph(engine)).forget(
            unit=UNIT, author=CAT, targets=(key,), at=datetime.now(UTC), delete_now=True)

    shown = await talk.shown()

    assert "Taken back" not in shown and "cat" not in shown
    if how == "forgotten":
        assert "ben: “I can sign off” nora: “Noted”" in shown
