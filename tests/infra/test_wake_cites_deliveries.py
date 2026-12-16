"""A wake cites Nora's delivered sends in the rooms it reads, and nothing beyond them."""

import json
from dataclasses import replace

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import EDGE
from nora.memory import WakeClosed
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_retrieval_scope import DM, OTHER, OTHER_ROOM
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import (
    WakeModel,
    _prompt_blocks,
    _stored_message,
    claim,
    observation,
    runner,
)


def _fact(content: str, *citations: str) -> dict:
    return {
        "op": "create_claim", "part": "fact", "content": content,
        "reasoning": "deduced", "confidence": "high", "citations": list(citations),
    }


async def test_a_wake_cites_her_delivered_sends_and_only_those_it_shows(scenario):
    await _stored_message(scenario, "relay-ask", "Please tell the other room the venue moved.")
    await _stored_message(scenario, "same-room-ack", "I will pass it on.",
                          is_nora=1, delivery_status="sent")
    await _stored_message(scenario, "failed-send", "Sending now.",
                          is_nora=1, delivery_status="failed")
    await _stored_message(scenario, "other-news", "Anyone free tonight?",
                          room=OTHER_ROOM, person=OTHER)
    await _stored_message(scenario, "relay-delivery", "The venue moved to Cedar Hall.",
                          room=OTHER_ROOM, is_nora=1, delivery_status="sent")
    await _stored_message(scenario, "direct-delivery", "Private note sent.",
                          room=DM, dm=True, is_nora=1, delivery_status="sent")
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {"operations": [
        _fact("Nora acknowledged the relay request.", "relay-ask", "same-room-ack"),
        _fact("Nora relayed the venue change to the other room.", "relay-ask", "relay-delivery"),
        _fact("Nora sent a private note.", "relay-ask", "direct-delivery"),
        _fact("Nora said she was sending.", "relay-ask", "failed-send"),
    ]})])])
    stimuli = (observation("relay-ask"),
               replace(observation("other-news"), room=OTHER_ROOM, identity=OTHER))

    assert await runner(scenario, model).run(claim(*stimuli)) == WakeClosed()

    prompt = _prompt_blocks(model)
    items = {
        line.text: line.get("record_to_cite") for line in prompt.findall("transcript/room/message")
    }
    assert items == {
        "Please tell the other room the venue moved.": "relay-ask",
        "I will pass it on.": "same-room-ack",
        "Sending now.": None,
        "Anyone free tonight?": "other-news",
        "The venue moved to Cedar Hall.": "relay-delivery",
    }
    assert "2 new messages" in "".join(prompt.find("changes").itertext())
    outcomes = json.loads(model.seen[-1][-1]["content"][0]["toolResult"]["content"][0]["text"])
    assert [entry["status"] for entry in outcomes["operations"]] == [
        "admitted", "admitted", "refused", "refused",
    ]
    assert {entry.get("reason") for entry in outcomes["operations"][2:]} == {"citation_not_shown"}
    async with scenario.engine.connect() as conn:
        cited = set((await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "cites",
        ))).all())
    assert cited == {"relay-ask", "same-room-ack", "relay-delivery"}
