"""What a tool brings into a pass says where it is from, or is on the one list of those that
cannot (`nora.agent.turn_recording.NOT_KNOWN`)."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.mcp import McpToolGroup, aggregate_budgeted_tools
from nora.agent.turn_recording import NOT_KNOWN, _brings_in, _room_disclosed
from nora.documents.adapters.tools import session_tool_specs
from nora.domain.lineage import SOCIAL, Lineage, LineageEntry
from nora.memory import before_the_model, looked_up
from tests.unit.test_before_sending import ANNA, FRIENDS, GAMES, G, _pass
from tests.unit.test_tools_ask_clearance import Tools

MOUNTED = "mcp"
BRINGS_IN = {name for name in NATIVE_TOOLS if _brings_in(name) and not _room_disclosed(name)}
#: What the tools need to be asked at all.
ASKED: dict[str, Any] = {"name": "Anna", "names": ["Anna"], "id": "x", "poll": "x",
                         "document_id": "x", "job": "x", "version": "v1", "platform": "instagram"}


def _least(call: Any) -> dict[str, Any]:
    needed = (p for p in inspect.signature(call).parameters.values() if p.default is p.empty)
    return {p.name: ASKED.get(p.name, "x") for p in needed}


class _NothingFound:
    async def read(self, *_: Any, **__: Any) -> dict[str, Any]:
        return {"status": "nothing_found"}

    transcript_history = read


@pytest.mark.parametrize("tool", sorted(BRINGS_IN - set(NOT_KNOWN)))
async def test_a_tool_says_its_sources_or_is_listed_with_the_reason(tool) -> None:
    world = Tools()
    world.graph = _NothingFound()
    # The list of documents is a tool of a background session alone.
    of_a_session = {spec.name: spec.call for spec in session_tool_specs(None, None, lambda: None)}
    call = {**of_a_session, **world.at(GAMES)}[tool]
    with _pass(G):
        await call(**_least(call))
        seen = before_the_model()
    assert seen is not None and not seen.untold, f"{tool} says no sources: NOT_KNOWN, or say them"


def test_the_list_names_only_tools_that_bring_something_in() -> None:
    assert set(NOT_KNOWN) - {MOUNTED} <= BRINGS_IN
    assert all(NOT_KNOWN.values())


class _Instagram:
    async def read(self, **_: Any) -> dict[str, Any]:
        return {"status": "ok", "text": "a profile"}


@pytest.mark.parametrize(("asked", "sources", "untold"), [
    ({"person": "Anna"}, {LineageEntry(SOCIAL, ANNA)}, False),
    ({"handle": "somebody"}, set(), True),
])
async def test_a_members_live_account_is_theirs_and_anothers_is_not_known(
    asked, sources, untold,
) -> None:
    world = Tools()
    world.live = _Instagram()
    with _pass(G):
        answer = await world.ask(
            GAMES, "social_fetch", platform="instagram", what="profile", **asked)
        found, seen = looked_up(), before_the_model()
    assert answer["status"] == "ok"
    assert isinstance(found, Lineage) and seen is not None
    assert seen.untold is untold
    assert sources <= set(found.entries())


async def test_what_a_mounted_tool_answers_goes_to_no_other_room() -> None:
    class _Mounted:
        tool_name, tool_spec, tool_type = "somebody_elses", {}, "mcp"

        async def stream(self, *_: Any, **__: Any) -> Any:
            yield {"answered": True}

    class _Envelope:
        def stream(self, _act: Any, run: Any, *_: Any) -> Any:
            return run()

    tool, = aggregate_budgeted_tools(McpToolGroup(1, (_Mounted(),), MOUNTED), _Envelope())
    world = Tools()
    with _pass(G):
        assert [e async for e in tool.stream({"toolUseId": "1", "input": {}}, {})] == [
            {"answered": True}]
        found = looked_up({G})
    assert isinstance(found, Lineage)
    assert await world.sending.there("signal", FRIENDS, found) == "closed"
