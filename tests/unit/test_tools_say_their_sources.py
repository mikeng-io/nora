"""What a tool brings into a pass says where it is from, or is on the one list of those that
cannot (`nora.agent.turn_recording.NOT_KNOWN`)."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from nora.agent import turn_recording
from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.mcp import McpToolGroup, aggregate_budgeted_tools
from nora.agent.tool_deps import MediaDeps
from nora.agent.turn_recording import NOT_KNOWN, _brings_in, _room_disclosed, in_room
from nora.documents.adapters.tools import _make_session_document_list, session_tool_specs
from nora.domain.lineage import PLAY, PORTAL, ROW, SOCIAL, Lineage, LineageEntry, message
from nora.domain.turn_record import DisclosureRequirement
from nora.memory import before_the_model, looked_up, note_looked_up
from nora.testing.media import FakeMediaObjectStore
from tests.unit.test_before_sending import ANNA, BEN, FRIENDS, GAMES, F, G, _pass
from tests.unit.test_document_tools import ROOM, _doc, _service, _tools
from tests.unit.test_tools_ask_clearance import Tools, _job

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
    of_a_session = {spec.name: in_room(spec, platform="signal", conversation_id=GAMES).call
                    for spec in session_tool_specs(None, None, lambda: None)}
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


async def _noted(call: Any, **asked: Any) -> tuple[Any, set[Any], bool]:
    """An answer, all that the pass in Games was shown for it, and whether some is not known."""
    with _pass(G):
        answer = await call(**asked)
        seen = before_the_model()
        assert seen is not None
        return answer, {e for made_from in seen.records for e in made_from.entries()}, seen.untold


NOWHERE = {"room": "nowhere"}


@pytest.mark.parametrize(("tool", "asked", "untold"), [
    ("transcript_read", NOWHERE, False), ("transcript_read", {"before": "no time"}, False),
    ("activity_read", {"names": ["Nobody"]}, False),
    ("social_fetch", {"platform": "x", "handle": "somebody"}, False),
    ("media_search", {}, False), ("media_search", {"scope": "room"}, False),
    ("media_fetch", {"code": "abcdef"}, False), ("media_fetch", {"code": "igstory-1"}, True),
])
async def test_an_answer_with_nothing_in_it_is_known_to_be_from_nobody(
    tool, asked, untold,
) -> None:
    world = Tools()
    world.media = MediaDeps(media_store=FakeMediaObjectStore())
    answer, entries, not_known = await _noted(world.at(GAMES)[tool], **asked)
    assert answer["status"] in ("ok", "nothing_found", "unavailable")
    assert (not_known, entries <= {message(G)}) == (untold, not untold)


async def test_a_list_without_a_room_is_from_nobody() -> None:
    answer, entries, untold = await _noted(
        Tools({FRIENDS: {BEN}, GAMES: {BEN}}).at(ANNA)["room_list"])
    assert answer["status"] == "nothing_found"
    assert entries <= {message(G), message(f"{PORTAL}:{ANNA}")} and not untold


async def test_a_list_of_rooms_is_from_each_it_tells_of_and_what_its_profile_is_made_from() -> None:
    class _Profiles:
        async def read_profiles(self, _reading: Any, subjects: Any, *_: Any, **__: Any) -> Any:
            row = SimpleNamespace(
                content={"text": "They like games"},
                evidence=(SimpleNamespace(deleted_source=False),),
                exposure="external",
                graph_id="g", made_from=Lineage.of({ROW: (message("signal:elsewhere"),)}))
            return {key: SimpleNamespace(
                profile=SimpleNamespace(status="ok", parts=(("about", (row,)),)),
                origin_marker=lambda _row: "", from_direct_room=lambda _row: False)
                for key in subjects}

    world = Tools()
    world.profiles = _Profiles()
    answer, entries, untold = await _noted(world.at(GAMES)["room_list"])
    assert "They like games" in str(answer)
    assert (entries, untold) == ({message(F), message(G), message("signal:elsewhere")}, False)


async def test_the_record_of_a_turn_says_where_what_was_read_here_is_from() -> None:
    held: list[DisclosureRequirement] = []
    token = turn_recording._CURRENT.set(held)
    try:
        await Tools().ask(GAMES, "transcript_read")
    finally:
        turn_recording._CURRENT.reset(token)
    assert held and all(asked.resolved and asked.origin == G for asked in held)


async def test_a_job_that_is_read_is_from_all_that_it_was_made_from() -> None:
    world, its = Tools(), Lineage.of({ROW: (message(F), LineageEntry(PLAY, ANNA))})
    job = _job(GAMES, its, its)
    await world.jobs.create(job)
    answer, entries, untold = await _noted(world.at(GAMES)["subagent_read"], id=str(job.id))
    assert answer["status"] == "ok"
    assert (entries, untold) == ({message(F), message(G), LineageEntry(PLAY, ANNA)}, False)


async def test_a_document_that_is_read_is_from_all_that_it_was_made_from() -> None:
    service, played = _service(), LineageEntry(PLAY, "miles")
    tools = _tools(service)
    with _pass(f"signal:{ROOM}"):
        note_looked_up(Lineage.of({ROW: (played,)}))
        made = await tools["document_publish"](spec=_doc())
    assert made["status"] == "ok", made
    answer, entries, untold = await _noted(
        tools["document_read"], document_id=made["document_id"])
    assert answer["status"] == "ok"
    assert played in entries and not untold


async def test_a_background_list_of_documents_is_from_all_that_they_were_made_from() -> None:
    view = SimpleNamespace(unavailable=False, lines=(1,), sources=(
        Lineage.of({ROW: (message(F),)}),))
    reader = SimpleNamespace(read=AsyncMock(return_value=view))
    listed = _make_session_document_list(
        reader, lambda _room: (object(), "signal", GAMES), lambda _view: None)
    answer, entries, untold = await _noted(listed)
    assert answer["status"] == "ok" and not untold and message(F) in entries


async def test_a_background_read_of_no_document_is_from_nobody() -> None:
    read = {spec.name: in_room(spec, platform="signal", conversation_id=GAMES)
            for spec in session_tool_specs(None, None, lambda: None)}["document_read"]
    _, entries, untold = await _noted(read.call, document_id="x", agenda_room="x")
    assert entries <= {message(G)} and not untold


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
