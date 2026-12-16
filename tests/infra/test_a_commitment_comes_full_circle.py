"""Follow one generated commitment through both loops with scripted tools."""

import json
from dataclasses import replace
from datetime import timedelta

from nora.domain.ticks import tick_of_at
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, INTENTION
from nora.infra.sql.engine import bind_sql_clock
from nora.memory import WakeClaim, WakeClosed, wire
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.testing.scripted_agent import ScriptedTurn
from tests.fixtures.dreamer_calls import _tool_results
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_pass_leftovers import opening
from tests.infra.test_proactive_pass import ScriptedRunner, setup
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP
from tests.infra.test_wake_runner import WakeModel, _stored_message, observation, runner

_BELIEF = "The reader prefers a copper lantern for the exhibition."
_CONTENT = "Ask whether to reserve the copper lantern because the reader prefers it."
_QUESTION = "Shall I reserve the copper lantern for the exhibition?"
_ANSWER = "Yes please, put my name down for that one!"


def _result(model, index):
    content = _tool_results(model)[index]["content"][0]
    return content["json"] if "json" in content else json.loads(content["text"])


class _LearningWake(WakeModel):
    def __init__(self, observation_id, due):
        super().__init__([ScriptedTurn(tool_calls=[
            ("graph_propose", {"operations": [{
                "op": "create_claim", "part": "trait", "content": _BELIEF,
                "citations": [observation_id], "reasoning": "deduced", "confidence": "high",
                "about": [{"target": "person-here", "reasoning": "deduced", "confidence": "high"}],
            }]}),
            ("graph_commit", {}),
        ])])
        self.observation_id = observation_id
        self.due = due

    async def stream(self, *args, **kwargs):
        if self.turn == 1:
            messages = kwargs.get("messages") or args[0]
            item = next(b["toolResult"] for m in messages for b in m["content"]
                        if "toolResult" in b)["content"][0]
            belief = (item["json"] if "json" in item else json.loads(item["text"]))[
                "operations"
            ][0]["id"]
            self._inputs[1] = json.dumps({"operations": [opening(
                content=_CONTENT, owed_to=PERSON, delivery="choose_moment",
                trigger={"kind": "time", "at": self.due.isoformat(), "zone": "UTC"},
                rooms=[f"signal:{ROOM}"], rests_on=[belief], citations=[self.observation_id],
                condition={"form": "identity_event", "value": {
                    "identity_id": PERSON, "platform": "signal",
                }},
                deadline=(self.due + timedelta(days=1)).isoformat(),
            )]})
        async for event in super().stream(*args, **kwargs):
            yield event


async def test_a_commitment_comes_full_circle(scenario):
    now = AT
    bind_sql_clock(scenario.engine, lambda: now)
    await pointers(scenario)
    due = AT + timedelta(hours=2)
    await _stored_message(scenario, "lantern-preference", "I like that copper lantern.")
    now += timedelta(minutes=10)
    learning = _LearningWake("lantern-preference", due)
    assert await runner(scenario, learning).run(WakeClaim(
        GROUP, (observation("lantern-preference"),), now, "learn-lantern",
    )) == WakeClosed()
    assert _result(learning, 0)["status"] == "ok"
    assert _result(learning, 1)["status"] == "ok"
    belief, = (await _rows(scenario.engine, CLAIM)).values()
    commitment, = (await _rows(scenario.engine, INTENTION)).values()
    assert commitment["content"] == _CONTENT and commitment["state"] == "open"
    assert any(edge["src_id"] == belief["id"] and edge["dst_id"] == "person-here"
               for edge in (await _rows(scenario.engine, EDGE)).values())

    now = AT + timedelta(hours=1)
    await _stored_message(scenario, "unrelated-call", "What time is it?", at=now)
    from nora.memory.domain.pass_inputs import AnchorItem, CalledInput
    from tests.infra.test_pass_anchors import SCOPE

    called = await _assembler(scenario).assemble(
        "called", CalledInput(AnchorItem("unrelated-call", "What time is it?", (PERSON,))),
        (), SCOPE, now,
    )
    assert _CONTENT in called.render() and commitment["id"] in called.shown

    now = due + timedelta(seconds=1)
    await SqlDueSchedules(scenario.engine).publish_due(tick_of_at(now))
    speaker = ScriptedRunner((("message_send", {"text": _QUESTION}),))
    poller, sender, _ = setup(scenario, speaker, now=now)
    await poller.poll()
    assert sender.texts == [_QUESTION]
    assert _CONTENT in speaker.calls[0]["tag_message"]

    now += timedelta(minutes=5)
    await _stored_message(scenario, "unpredicted-answer", _ANSWER, at=now)
    await wire.condition_matcher(scenario.engine).run_once()
    assert (await _rows(scenario.engine, INTENTION))[commitment["id"]]["state"] == "open"
    close = WakeModel([ScriptedTurn(tool_calls=[("graph_commit", {"operations": [{
        "op": "close", "base": commitment["id"], "closing_evidence": "unpredicted-answer",
    }]})])])
    assert await runner(scenario, close).run(WakeClaim(
        GROUP, (replace(observation("unpredicted-answer"), eligible_at=now),),
        now + timedelta(minutes=5), "close-lantern",
    )) == WakeClosed()
    assert _result(close, 0)["status"] == "ok"
    assert (await _rows(scenario.engine, INTENTION))[commitment["id"]]["ending"] == "achieved"

    now += timedelta(minutes=20)
    await _stored_message(scenario, "later-lantern-turn", "The exhibition is next week.", at=now)
    later = WakeModel([])
    assert await runner(scenario, later).run(WakeClaim(
        GROUP, (replace(observation("later-lantern-turn"), eligible_at=now),),
        now + timedelta(minutes=1), "recall-lantern",
    )) == WakeClosed()
    prompt = later.prompt()
    standing = prompt.split("<intentions_and_situations ", 1)[1]
    standing = standing.split("</intentions_and_situations>", 1)[0]
    assert all(text in standing for text in (_CONTENT, _BELIEF, "achieved", "unpredicted-answer"))
    profile = prompt.split('subject_id="person-here"', 1)[1].split("</profile>", 1)[0]
    assert _BELIEF in profile
