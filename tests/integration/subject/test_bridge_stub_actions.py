"""Bridge action outcomes through the canonical tag runner and its ledger."""

import json
from dataclasses import replace

import pytest
import yaml

from evals.case import World, load_corpus
from evals.outcome import PASS
from evals.projection import evidence_text
from nora.agent.finished_answer import MADE_BY_CODE
from nora.domain.identity import room_handle
from nora.engagement.self_presence import PresenceReader
from nora.subject.effects import result_values
from nora.subject.eval_evidence import read_events
from nora.subject.obtain import default_policy
from nora.testing.chat_completions import texts
from tests.integration.subject.eval_runner_support import (
    IDENTITY,
    JUDGE,
    MILES,
    POLICY,
    REPLY,
    ROOM,
    GeneratedModel,
    case,
    check,
    declared_case,
    evidence_run,
    runner,
    say,
)

#: What the scripted model says last. An answer is still owed then, so code sends it.
PROSE = "Generated terminal response."


def _calls(events, name, *, by_code=False):
    """The results of the calls that the model made, or of those that code made for her."""
    return [result_values(event["result"]) for event in events
            if event["kind"] == "tool_finished" and event["tool"]["name"] == name
            and event["tool"]["toolUseId"].startswith(MADE_BY_CODE) == by_code]


@pytest.fixture
def run_tag(clean_pg_url, pg_template, tmp_path, example_config_path, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")

    async def run(tool, arguments, actions, *, transport="up"):
        row = declared_case("generated-action")
        row["world"].update(actions={"signal": actions}, transports={"signal": transport})
        row["expect"] = [{"at": "ask", "check": "tools", "all": [tool]}]
        identity = tmp_path / "identity.toml"
        identity.write_text(IDENTITY, encoding="utf-8")
        path = tmp_path / "actions.yaml"
        path.write_text(yaml.safe_dump({
            "schema_version": 1, "corpus": "generated", "defaults": {"k": 1, "bind": "pass@k"},
            "cases": [row],
        }), encoding="utf-8")
        (case,) = load_corpus(path, trigger="nora", identity_path=identity).cases
        model = GeneratedModel(first_tool=(tool, arguments), reply="")
        with evidence_run(tmp_path) as evidence:
            trial = await runner(clean_pg_url, pg_template, model, tmp_path,
                                 config=example_config_path,
                                 overrides={"llm.defer_tools": True}).run(case)
            events = read_events(evidence.path)
        assert trial.verdict == PASS, trial
        (projection,) = trial.projections
        (result,) = _calls(events, tool)
        return projection, result

    return run


def _ledger_actions(projection, op, state, *, platform="signal", **request_fields):
    rows = []
    for item in projection.happened:
        if not item.citation.startswith("db:"):
            continue
        effect = projection.resolve(item.citation)
        if effect["source"] == "bridge_action" and effect["row"]["op"] == op:
            row = effect["row"]
            if any(row["request"].get(key) != value for key, value in request_fields.items()):
                continue
            assert (row["platform"], row["state"]) == (platform, state)
            assert row["completed_at"] is not None
            projected = json.loads(evidence_text(item, projection))["row"]
            assert (projected["action_id"], projected["state"]) == (row["action_id"], state)
            rows.append(row)
    assert rows, f"no persisted {op} action reached happened"
    return rows


async def test_declared_reaction_uncertain_reaches_the_tool(run_tag):
    emoji = "👍"
    projection, (result,) = await run_tag(
        "message_send", {"reaction": emoji, "reply_to": 1}, {"react": "uncertain"})
    _ledger_actions(projection, "react", "uncertain", emoji=emoji, remove=False)
    assert result["status"] == "unavailable"
    assert "could not be confirmed" in result["note"]
    # A reaction in doubt answers nobody: her words follow it, once.
    assert len(_ledger_actions(projection, "send", "confirmed", text=PROSE)) == 1


async def test_declared_send_rejected(run_tag):
    projection, result = await run_tag("message_send", {"text": REPLY}, {"send": "rejected"})
    _ledger_actions(projection, "send", "rejected", text=REPLY)
    # The app refused it and no guard did, so she is not told to write other words.
    assert [r["status"] for r in result] == ["unavailable"]
    assert "do not reword" in result[0]["note"]


async def test_undeclared_send_is_confirmed(run_tag):
    projection, result = await run_tag("message_send", {"text": REPLY}, {"react": "uncertain"})
    rows = _ledger_actions(projection, "send", "confirmed", text=REPLY)
    assert all(row["platform_ms"] is not None for row in rows)
    assert result == [{"status": "ok"}]


async def test_transport_rejection_precedes_a_declared_outcome(run_tag):
    projection, _ = await run_tag(
        "message_send", {"text": REPLY}, {"send": "uncertain"}, transport="reconnecting")
    rows = _ledger_actions(projection, "send", "rejected", text=REPLY)
    assert all(row["error"]["kind"] == "transport" for row in rows)


class _RelayModel(GeneratedModel):
    def __init__(self, destination):
        super().__init__(reply="")
        self.destination = destination

    async def __call__(self, request):
        body = await request.json()
        self.requests.append(body)
        if body["model"] == JUDGE:
            return self._judge(body)
        tools = {tool["function"]["name"] for tool in body.get("tools", ())}
        calls = [call["function"]["name"] for message in body["messages"]
                 for call in message.get("tool_calls") or ()]
        if ("message_send" in tools and not calls and any(
            "to pass something on to this room" in part for part in texts(body["messages"])
        )):
            return await self._tool_call(request, body, "message_send", {
                "text": f"{MILES.name}: {REPLY}",
            })
        if "room_list" in tools and not calls:
            return await self._tool_call(request, body, "room_list", {})
        if "message_send" in tools and calls and calls[-1] == "room_list":
            return await self._tool_call(request, body, "message_send", {
                "room": self.destination, "text": REPLY,
            })
        return await self._text(request, body)


@pytest.mark.parametrize(("platform", "room"), [
    ("whatsapp", "100000001@g.us"),
    ("instagram", "12345"),
])
async def test_signal_relay_settles_in_the_destination_bridge_ledger(
    clean_pg_url, pg_template, tmp_path, monkeypatch, platform, room,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    # She sends only where the network said in time that it is up.
    monkeypatch.setitem(PresenceReader.__init__.__kwdefaults__, "timeout_seconds", 60.0)
    world = World({}, {}, {"signal": "up", platform: "up"}, {})
    relay_case = case((say("ask", text="Pass this on to the other room."),), (
        check("ask", "tools", all=["room_list", "message_send"]),
    ), world=world)
    reference = room_handle(f"{platform}:{room}")
    run = runner(clean_pg_url, pg_template, _RelayModel(reference), tmp_path, overrides={
        f"platforms.{platform}.enabled": True,
        f"platforms.{platform}.mode": "bridge",
        "compute.enabled": True,
    })
    destination_policy = default_policy((platform, room), unit="generated-unit")
    run.spec = replace(run.spec, policy=POLICY + destination_policy.split("\n", 1)[1])
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(relay_case)
        events = read_events(evidence.path)

    assert trial.verdict == PASS, trial.error
    ((listed,),) = _calls(events, "room_list")
    (destination,) = [entry for entry in listed["rooms"] if entry["room"] == reference]
    assert destination["members"] == "could not check"
    # The send in the destination room ends first, then the relay that asked for it.
    (there,), (relayed,) = _calls(events, "message_send")
    assert there == {"status": "ok"}
    assert (relayed["status"], relayed["room"]) == ("ok", reference)
    assert room not in str(listed) and room not in str(relayed)
    projection, = trial.projections
    (action,) = _ledger_actions(projection, "send", "confirmed", platform=platform,
                                text=f"{MILES.name}: {REPLY}")
    assert action["request"]["target"]["id"] == room
    assert action["platform_ms"] is not None
    # The relay leaves the calling room its answer: the words she ended with go there, once.
    assert _calls(events, "message_send", by_code=True) == [[{"status": "ok"}]]
    (answer,) = _ledger_actions(projection, "send", "confirmed", text=PROSE)
    assert (answer["platform"], answer["request"]["target"]["id"]) == ROOM
    assert not [event for event in events if event["kind"] == "external_service_mismatch"]
