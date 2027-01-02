"""What an ordinary live pass writes today shows as a thread: the rule that a row rests only
on full rooms hides none of it. Every row here comes from a real entry point."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import sqlalchemy as sa

from nora.agent.delivery_acts import DeliveryActs
from nora.domain.api import ReadOutcome
from nora.domain.models import ConversationTarget, NormalizedMessage
from nora.domain.ports import SendResult
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES
from nora.memory import (
    ActEnvelope,
    active_act_authority,
    settle_pass,
    wire,
)
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.app.act_scope import record_pass_tool
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.threads import thread_address
from tests.builders import HONG_KONG
from tests.infra.test_full_rooms import _bare_rooms
from tests.infra.test_graph_threads import A, _Graph, _reads
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_pass_leftovers import opening, tool_use, wiring
from tests.infra.test_retrieval_scope import ROOM, UNIT

_MS = 1_795_000_000_127


def _turn(message: NormalizedMessage, tag: str) -> SimpleNamespace:
    """What a turn hands its pass scope: the message, its tag and who spoke."""
    return SimpleNamespace(message=message, tag_id=tag, tagger=SimpleNamespace(person_id=A),
                           documents=None, subagents=None, computer=None, asked_about=None)


async def test_a_live_conversation_shows_as_a_thread_with_its_ending_and_account(scenario):
    services, _ = wiring(scenario)
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons),
    )
    store = SqlActStore(scenario.engine, registration)
    delivery = DeliveryActs(ActEnvelope(store), RegistrationScope(scenario.policy,
                                                                  scenario.persons), lambda: {})
    message = replace(NormalizedMessage(
        "signal", ROOM, "group", "author-a", None, _MS, "Remind us to book the table", {},
    ), admitted_unit=UNIT)
    await SqlRecordStore(scenario.engine, registration=registration).append(
        message=message, person_id=A,
    )
    async with scenario.engine.connect() as conn:
        said = await conn.scalar(sa.select(MESSAGES.c.graph_id))

    with delivery.pass_scope(_turn(message, "pass-ask"), "called", "", ""):
        context = active_act_authority().pass_context
        proposal = parse_intention_operation(
            opening(content="Book the table", owed_to=A, citations=[said]), context, zone=HONG_KONG,
        )
        stored = await services.admission.admit([proposal], context, frozenset({said}))
        await settle_pass()
    [outcome] = stored.outcomes
    assert type(outcome).__name__ == "Stored", stored.outcomes

    async def sent() -> SendResult:
        return SendResult(ok=True)

    with delivery.pass_scope(_turn(message, "pass-reply"), "called", "", "",
                             intention=outcome.id):
        await delivery.run("platform.reply", ConversationTarget("signal", ROOM, "group"),
                           "pass-reply", 0, sent, fulfils=True)
        # A look beside the reply makes the pass a deed: the account the thread shows.
        await record_pass_tool(tool_use("web_search"), "ok", {})
        await settle_pass()
    await wire.condition_matcher(scenario.engine).run_once()
    # No writer on this path left a room without its platform.
    assert await _bare_rooms(scenario.engine) == {}

    read = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, outcome.id))
    assert read.outcome is ReadOutcome.OK, read
    thread = read.payload
    assert (thread.text, thread.ending) == ("Book the table", "achieved")
    assert [(deed.text, deed.outcome) for deed in thread.happened] == [
        ("Called pass: 1 outside tool (ok); ended answered.", "answered")]
