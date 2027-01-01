"""Follow a progress send and the answer through claim settlement and observation."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from nora.domain.ports import ReactionResult
from nora.infra.sql.cognitive_graph_schema import EDGE, INTENTION, NORA_ACT, NORA_ACT_OUTCOME
from nora.memory import wire
from nora.memory.adapters.delivery_arbitration import DeliveryReadError, SqlDeliveryHistory
from nora.memory.domain.query_engine import REVISIONS_FOLLOWED
from tests.fakes import SinkSender
from tests.fixtures.revision_bound import follow_at_most
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_proactive_claims import claim_rows, seed_due
from tests.infra.test_proactive_pass import _SEND, NOW, ScriptedRunner, _rested, setup
from tests.infra.test_retrieval_scope import PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention


@pytest.mark.parametrize("progress", [
    {"text": "Looking it up", "heads_up": True},
    {"reaction": "👍", "reply_to": 1},
], ids=["heads-up", "reaction"])
async def test_only_the_answer_settles_a_delivery(scenario, progress):
    scheduled = await seed_due(scenario, done_when={"own_delivery": True}, exposure="external")
    await scenario.item("question")
    sender = SinkSender()
    sender.react = AsyncMock(return_value=ReactionResult(ok=True, supported=True))
    runner = ScriptedRunner((("message_send", progress),), (_SEND,))
    poller, _, _ = setup(scenario, runner, sender=sender)
    history = SqlDeliveryHistory(scenario.engine)
    matcher = wire.condition_matcher(scenario.engine)

    for arguments, expected_prior, state in (
        (progress, None, "released"), (_SEND[1], "already_delivered", "closed"),
    ):
        await poller.poll()
        await _rested(scenario)
        result = runner.results[-1]
        assert result["status"] == "ok"
        guard = runner.calls[-1]["guard"]
        guard._after_tool(SimpleNamespace(
            tool_use={"name": "message_send", "input": arguments},
            result={"content": [{"text": json.dumps(result)}]},
        ))
        assert guard.reply_still_owed is bool(arguments.get("heads_up"))
        evidence = await history.read(UNIT, scheduled, {f"signal:{ROOM}"})
        assert evidence.current and evidence.prior == expected_prior
        [claim] = await claim_rows(scenario)
        assert claim["state"] == state
        await matcher.run_once()
        [row] = (await _rows(scenario.engine, INTENTION)).values()
        assert row["state"] == ("open" if expected_prior is None else "ended")
    # Nora's own delivery into the intention's room leaves it as members saw it while open.
    assert row["exposure"] == "external"

    assert len(runner.calls) == 2 and sender.texts[-1] == _SEND[1]["text"]
    async with scenario.engine.connect() as conn:
        outcomes = (await conn.execute(sa.select(
            NORA_ACT.c.fulfils, NORA_ACT_OUTCOME.c.verdict, NORA_ACT_OUTCOME.c.graph_id,
        ).join(
            NORA_ACT_OUTCOME, NORA_ACT_OUTCOME.c.act_id == NORA_ACT.c.id,
        ).order_by(NORA_ACT_OUTCOME.c.id))).all()
        assert [(fulfils, verdict) for fulfils, verdict, _ in outcomes] == [
            (False, "done"), (True, "done"),
        ]
        assert (await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == scheduled, EDGE.c.type == "closed_by",
        ))).all() == [outcomes[-1].graph_id]


@pytest.mark.parametrize(("fields", "cited", "owed"), [
    ({"occasion": "wake"}, None, False),
    ({"occasion": "wake"}, "post", False),
    ({"occasion": "wake"}, "her-own-words", False),
    ({"occasion": "wake"}, "request", True),
    ({"occasion": "wake"}, "exchange", True),
    ({"occasion": "called"}, "post", True),
    ({"occasion": None}, None, True),
    ({"occasion": "wake", "done_when_form": "identity_event"}, "post", True),
], ids=["nothing", "a-post", "her-words", "a-request", "its-exchange", "called",
        "no-pass-of-hers", "an-answer"])
async def test_words_are_owed_only_where_a_person_stands_behind_the_intention(
    scenario, fields, cited, owed,
):
    await scenario.social("post", PERSON)
    await scenario.item("her-own-words", is_nora=1)
    await scenario.item("request")
    await scenario.exchange("exchange")
    await intention(scenario, "opened", state="superseded", **fields)
    await intention(scenario, "moved", replaces="opened", occasion="wake")
    await intention(scenario, "another", occasion="called")
    if cited is not None:
        await write_edge(scenario, "opened", cited, "cites")
    history = SqlDeliveryHistory(scenario.engine)
    assert [await history.owes_words(UNIT, key, NOW) for key in ("opened", "moved")] == [owed, owed]


async def test_whom_words_are_owed_is_unknown_where_the_revisions_are_cut(scenario, monkeypatch):
    follow_at_most(monkeypatch, 31)
    await intention(scenario, "revision-0", state="superseded", occasion="called")
    for number in range(1, 33):
        await intention(scenario, f"revision-{number}", replaces=f"revision-{number - 1}",
                        occasion="wake", state="open" if number == 32 else "superseded")
    history = SqlDeliveryHistory(scenario.engine)
    assert await history.owes_words(UNIT, "revision-31", NOW)
    with pytest.raises(DeliveryReadError, match="revisions_cut"):
        await history.owes_words(UNIT, "revision-32", NOW)


async def test_what_the_first_of_all_followed_versions_cites_is_read(scenario):
    await scenario.item("request")
    for number in range(REVISIONS_FOLLOWED + 1):
        await intention(scenario, f"revision-{number}", occasion="wake", **(
            {"replaces": f"revision-{number - 1}"} if number else {}),
            state="open" if number == REVISIONS_FOLLOWED else "superseded")
    history, last = SqlDeliveryHistory(scenario.engine), f"revision-{REVISIONS_FOLLOWED}"
    assert not await history.owes_words(UNIT, last, NOW)
    await write_edge(scenario, "revision-0", "request", "cites")
    assert await history.owes_words(UNIT, last, NOW)


@pytest.mark.parametrize("cited", [64, 65])
async def test_whom_words_are_owed_is_unknown_where_the_citations_are_cut(scenario, cited):
    await intention(scenario, "plan", occasion="wake")
    for number in range(cited):
        await scenario.item(f"her-own-{number}", is_nora=1)
        await write_edge(scenario, "plan", f"her-own-{number}", "cites")
    asked = SqlDeliveryHistory(scenario.engine).owes_words(UNIT, "plan", NOW)
    if cited == 64:
        assert not await asked
    else:
        with pytest.raises(DeliveryReadError, match="citations_cut"):
            await asked
