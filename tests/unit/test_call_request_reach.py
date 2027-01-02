"""What a turn that answers a live call may reach: whoever was near the phone may have asked, so it
acts for the caller alone, in this room, and with nothing that acts by itself."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from nora.agent.surface import call_request_tools, turn_reach
from nora.domain.models import NormalizedMessage
from nora.domain.spoken import spoken_envelope
from nora.memory import ActAuthority, act_pass
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.memory.domain.admission import fields
from nora.memory.domain.admission_ports import AdmissionResult, Stored
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.unit.test_cognitive_graph_admission import PASS

ROOM = SimpleNamespace(tools=frozenset({"generated-server"}))
_OPEN = {
    "content": "Remind Ada of supper.", "op": "open", "form": "achieve", "owner": "nora",
    "owed_to": "nora", "condition": {"form": "untyped", "value": "Ada was reminded."},
    "deadline": "2027-01-02T10:00:00+08:00", "delivery": "choose_moment",
    "trigger": {"kind": "time", "at": "2027-01-01T11:00:00+08:00", "zone": "Asia/Hong_Kong"},
}


def _message(raw: dict) -> NormalizedMessage:
    return NormalizedMessage(
        platform="portal", conversation_id="ada", conversation_type="dm", sender_id="ada",
        sender_name="Ada", body="Remind me of supper", timestamp=1, raw=raw)


def test_a_request_of_a_call_reaches_less_than_the_same_words_typed() -> None:
    servers, tools, _ = turn_reach(_message(spoken_envelope("generated-pass", 0)), ROOM)
    assert (servers, tools) == (frozenset(), call_request_tools())
    assert turn_reach(_message({}), ROOM)[:2] == (ROOM.tools, None)


def test_what_acts_by_itself_or_tells_somebody_else_is_out_of_reach() -> None:
    reach = call_request_tools()
    assert {"message_send", "graph_commit", "graph_search"} <= reach
    assert not reach & {"web_browse", "subagent_create", "subagent_cancel", "memory_forget"}


@pytest.fixture
def commit():
    admission = AsyncMock(side_effect=lambda proposals, *_: AdmissionResult(
        tuple(Stored(fields(proposal).id) for proposal in proposals), (), ()))
    return _make_graph_commit(SimpleNamespace(
        intention_admission=SimpleNamespace(admit=admission, zone=HONG_KONG),
        metrics=Metrics())), admission


async def _committed(commit, operation: dict, *, spoken: bool) -> tuple[dict, AsyncMock]:
    tool, admission = commit
    context = replace(PASS, writer="engagement", spoken=spoken)
    shown = frozenset({operation["base"]}) if "base" in operation else frozenset()
    with act_pass(ActAuthority(context.unit, pass_context=context), shown=shown):
        return await tool([operation]), admission


@pytest.mark.parametrize("operation", [
    {**_OPEN, "rooms": ["room-2"]}, {"op": "drop", "base": "intention:other"},
    {**_OPEN, "op": "revise", "base": "intention:other"},
], ids=["another room", "drop another", "change another"])
async def test_a_voice_changes_no_other_promise(commit, operation) -> None:
    result, admission = await _committed(commit, operation, spoken=True)
    [outcome] = result["operations"]
    assert (result["status"], outcome["reason"]) == ("refused", "asked_aloud")
    assert "this room" in outcome["note"]
    admission.assert_not_awaited()


@pytest.mark.parametrize(("operation", "spoken"), [
    (_OPEN, True), ({"op": "drop", "base": "intention:other"}, False)],
    ids=["a new promise asked aloud", "the same drop, typed"])
async def test_a_promise_kept_here_is_admitted(commit, operation, spoken) -> None:
    result, admission = await _committed(commit, operation, spoken=spoken)
    assert result["operations"][0].get("reason") != "asked_aloud"
    admission.assert_awaited_once()
