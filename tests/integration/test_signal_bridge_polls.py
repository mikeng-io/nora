"""The Signal bridge's poll and vote actions over the real wrapper, ledger, journal and a fake
signal-cli daemon: one upstream effect per action id, and her confirmed act journaled as the
observation a member's client would have produced."""

from __future__ import annotations

import json

from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tools import build_tools
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.platform.bridge.rehydrate import observation_from_dict
from nora.platform.signal.parser import parse_observations
from nora.testing import FakeRecordStore
from nora.testing.observations import FakeObservationStore
from tests.fakes import SinkSender
from tests.integration.test_signal_bridge_routes import (
    ACCT,
    AUTH,
    OWN,
    ROOM,
    SENDER,
    _work_owner,
    bridge_app,  # noqa: F401 — the fixture these tests run on
    daemon,  # noqa: F401 — the fake daemon `bridge_app` needs
    wrapper,
)


def _poll(aid: str, owner: dict, *, multiple: bool = False) -> dict:
    return {"action_id": aid, "op": "poll", "owner": owner,
            "request": {"target": {"id": ROOM, "kind": "group"}, "question": "Saturday hike?",
                        "options": ["Sai Kung", "Lantau"], "multiple": multiple}}


def _vote(aid: str, owner: dict, options: list[str]) -> dict:
    return {"action_id": aid, "op": "vote", "owner": owner,
            "request": {"target": {"id": ROOM, "kind": "group"},
                        "poll": "poll:+00000000002:1700000000000", "options": options}}


def _own_observations(bridge) -> list[dict]:
    envelopes = [wrapper.Envelope.from_fields(r["envelope"])
                 for r in bridge.journal.recover() if "envelope" in r]
    return [e.observation for e in envelopes if e.kind == "poll" and e.sender_id == OWN]


async def test_a_replayed_poll_action_posts_one_poll_and_records_her_definition(bridge_app):  # noqa: F811 — the imported fixture
    bridge, client, signal_cli = bridge_app
    owner = await _work_owner(bridge)
    first = await (await client.post("/v1/actions", json=_poll("p-1", owner), headers=AUTH)).json()
    again = await (await client.post("/v1/actions", json=_poll("p-1", owner), headers=AUTH)).json()

    assert first["state"] == again["state"] == "confirmed"
    assert [c["method"] for c in signal_cli.polls] == ["sendPollCreate"]
    assert signal_cli.polls[0]["params"] == {
        "groupId": ROOM, "question": "Saturday hike?", "option": ["Sai Kung", "Lantau"],
        "noMulti": True}
    ts = first["platform_ms"]
    [obs] = _own_observations(bridge)
    assert obs["object_ref"] == f"poll:{OWN}:{ts}"
    assert obs["operation"] == "create"
    assert obs["payload"]["options"] == [
        {"ref": "0", "label": "Sai Kung"}, {"ref": "1", "label": "Lantau"}]


async def test_each_vote_on_a_poll_counts_up_and_records_her_selection(bridge_app):  # noqa: F811 — the imported fixture
    bridge, client, signal_cli = bridge_app
    owner = await _work_owner(bridge)
    for aid, options in (("v-1", ["0"]), ("v-2", ["1"])):
        r = await client.post("/v1/actions", json=_vote(aid, owner, options), headers=AUTH)
        assert (await r.json())["state"] == "confirmed"

    assert [(c["params"]["voteCount"], c["params"]["option"]) for c in signal_cli.polls] == [
        (1, [0]), (2, [1])]
    assert signal_cli.polls[0]["params"]["pollAuthor"] == "+00000000002"
    assert signal_cli.polls[0]["params"]["pollTimestamp"] == 1700000000000
    assert [(o["object_ref"], o["payload"]["voter_ref"], o["payload"]["selected"])
            for o in _own_observations(bridge)] == [
        ("poll:+00000000002:1700000000000", OWN, ["0"]),
        ("poll:+00000000002:1700000000000", OWN, ["1"])]


async def test_a_lost_poll_answer_stays_uncertain_and_records_nothing(bridge_app):  # noqa: F811 — the imported fixture
    bridge, client, signal_cli = bridge_app
    owner = await _work_owner(bridge)
    signal_cli.drop_next_rpc = 1
    r = await client.post("/v1/actions", json=_poll("p-lost", owner), headers=AUTH)
    assert (await r.json())["state"] == "uncertain"
    r = await client.post("/v1/actions", json=_poll("p-lost", owner), headers=AUTH)
    assert (await r.json())["state"] == "uncertain"
    assert len(signal_cli.polls) == 1  # applied once, never resent
    assert _own_observations(bridge) == []


def _group_event(source: str, ts: int, data: dict) -> dict:
    return {"envelope": {"source": source, "sourceNumber": source, "timestamp": ts,
                         "dataMessage": {"timestamp": ts, "groupInfo": {"groupId": ROOM}, **data}}}


async def test_her_poll_reads_back_with_a_members_vote_and_her_own(bridge_app):  # noqa: F811 — the imported fixture
    bridge, client, _daemon = bridge_app
    owner = await _work_owner(bridge)
    created = await (await client.post(
        "/v1/actions", json=_poll("p-read", owner), headers=AUTH)).json()
    poll_ref = f"poll:{OWN}:{created['platform_ms']}"
    voted = _vote("v-read", owner, ["1"])
    voted["request"]["poll"] = poll_ref
    assert (await (await client.post("/v1/actions", json=voted, headers=AUTH)).json())[
        "state"] == "confirmed"
    ts = created["platform_ms"]
    member = parse_observations(_group_event(SENDER, ts + 10, {"pollVote": {
        "authorNumber": OWN, "targetSentTimestamp": ts, "optionIndexes": [0]}}),
        own_account=OWN, account_key=ACCT)
    echo = parse_observations(_group_event(OWN, ts, {"pollCreate": {
        "question": "Saturday hike?", "options": ["Sai Kung", "Lantau"]}}),
        own_account=OWN, account_key=ACCT)
    assert echo is None  # her own event from the platform never records a second poll

    store = FakeObservationStore()
    for i, obs in enumerate([observation_from_dict(o) for o in _own_observations(bridge)]
                            + list(member.observations)):
        await store.append(observation=obs, event_id=f"e-{i}", source_digest=f"d-{i}")
    persons = Persons(by_person={}, index={})
    tools = {t.tool_name: t for t in build_tools(
        store=FakeRecordStore(), conversation_id=ROOM, conversation_type="group",
        persons=persons, deliverer=SinkSender(), metrics=Metrics(),
        room=Room(platform="signal", conversation_id=ROOM, roster_source=None, persons=persons),
        lineage=LineagePolicy(rooms=(), mode="off"), observations=store)}

    async def call(name: str, **args) -> dict:
        events = [e async for e in tools[name].stream(
            {"toolUseId": "t", "name": name, "input": args}, {"agent": None})]
        return json.loads(events[-1].tool_result["content"][0]["text"])

    [poll] = (await call("poll_list"))["polls"]
    detail = (await call("poll_read", object=poll["object"]))["poll"]
    assert detail["question"] == "Saturday hike?"
    assert [o["label"] for o in detail["options"]] == ["Sai Kung", "Lantau"]
    assert {t["label"]: t["count"] for t in detail["recorded_tally"]} == {
        "Sai Kung": 1, "Lantau": 1}
    assert detail["recorded_voters"] == 2
