"""Reading a conversation back, and what a reaction was to, leave out the messages that are closed
to somebody here because they were said of them before they joined."""

from __future__ import annotations

from typing import Any

import pytest

from nora.agent.tool_deps import ToolDeps
from nora.domain.models import EditTarget, NormalizedMessage
from nora.domain.observations import ReactionPayload
from nora.domain.quote_window import QuoteWindow
from nora.obs.metrics import Metrics
from nora.testing.observations import FakeObservationStore
from nora.testing.records import FakeRecordStore
from tests.unit import test_platform_observation_wired as wired
from tests.unit.test_room_list_and_read import _call, _tools
from tests.unit.test_room_list_and_read import persons as persons
from tests.unit.test_room_list_and_read import policy as policy
from tests.unit.test_room_list_and_read import store as store


async def _down(self: Any) -> frozenset[int]:
    raise OSError("down")


async def test_no_room_is_read_back_with_what_is_closed_here(
    policy, persons, store, monkeypatch,
) -> None:
    ids = {row.body: row.id for room in ("SIGNAL-FRIENDS-ID", "WA-FRIENDS-ID")
           for row in await store.recent(conversation_id=room, limit=10)}

    async def closed(self: Any) -> frozenset[int]:
        return frozenset({ids["here"], ids["dinner at 8?"]})

    monkeypatch.setattr(ToolDeps, "closed_lines", closed)
    read = _tools(policy, persons, store)["transcript_read"]
    other = await _call(read, room="Friends WA")
    assert [line["body"] for line in other["messages"]] == ["old news", "I'm in", "noted"]
    assert not (await _call(read)).get("messages")

    monkeypatch.setattr(ToolDeps, "closed_lines", _down)
    for asked in ({}, {"room": "Friends WA"}):
        assert (await _call(read, **asked))["status"] == "unavailable"


@pytest.mark.parametrize("known", [True, False], ids=["closed", "nobody could look"])
async def test_a_reaction_to_a_closed_message_does_not_say_what_it_was_to(
    monkeypatch, known: bool,
) -> None:
    audit = FakeRecordStore()
    observed = FakeObservationStore(records=audit)
    audit.observations = observed
    said = await audit.append(message=NormalizedMessage(
        platform="signal", conversation_id=wired.CID, conversation_type="group",
        sender_id="+852111", sender_name="Ada", timestamp=wired.NOW_MS - 200 * wired.MIN,
        body="he is divorced", raw={}, message_id="said"))
    await observed.append(
        observation=wired._obs(kind="reaction", ref="msg:said", op="add",
                               payload=ReactionPayload(emoji="👍"), ago=5,
                               target=EditTarget(message_id="said")),
        event_id="r", source_digest="r", target_message_id=said)

    async def closed(*_: Any) -> frozenset[int]:
        if not known:
            raise OSError("down")
        return frozenset({said})

    assembler = wired._assembler(audit, observed)
    assembler._quote_window = QuoteWindow(record_store=audit, metrics=Metrics())
    assembler._quote_window.closed = closed
    prompt = wired._prompt(await assembler.assemble(request=wired._request()))
    assert "target_unresolved" in prompt and "divorced" not in prompt

    monkeypatch.setattr(ToolDeps, "closed_lines", closed)
    handle = wired.object_handle("reaction", "msg:said", account_key=wired.SCOPE.account_key)
    history = await wired._call(
        wired._tools(audit, observed), "observation_query", object=handle, history=True)
    assert history["status"] == "ok" and "divorced" not in str(history)
