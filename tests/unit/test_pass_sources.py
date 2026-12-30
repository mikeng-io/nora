"""What a pass looked into: gathered from what is put before the model and from what its tools
answer, and kept by what the pass makes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from nora.agent.delivery_acts import note_context
from nora.agent.ports import ToolSpec
from nora.agent.turn_recording import in_room, record_requirement
from nora.domain.asked_about import AskedAbout
from nora.domain.documents_context import DocumentsView
from nora.domain.lineage import (
    ACQUAINTANCE,
    FACE,
    PERCEPTION,
    PLAY,
    PRESENCE,
    SOCIAL,
    Lineage,
    LineageEntry,
    message,
    unresolved,
)
from nora.domain.subagent import SubagentBrief
from nora.domain.turn_record import DisclosureRequirement
from nora.memory import (
    ActAuthority,
    act_event,
    before_the_model,
    gathering,
    looked_into,
    looked_up,
    note_beside,
    note_looked_up,
    note_sources,
)
from tests.unit.test_subagent_tools import PLATFORM, ROOM, _create, _Desk

GAMES, FRIENDS = "signal:games", "signal:friends"
ITS = f"{PLATFORM}:{ROOM}"
FROM_FRIENDS = Lineage.of({"row": (message(FRIENDS),)})


def _held() -> set[LineageEntry]:
    seen = looked_into()
    assert seen is not None
    return set(seen.entries())


async def _answered(name: str, answer: Any = None) -> set[LineageEntry]:
    async def call(**_: Any) -> dict[str, Any]:
        if answer is not None:
            answer()
        return {"status": "ok"}

    with gathering(GAMES):
        spec = in_room(ToolSpec(name=name, description="", schema={}, call=call),
                       platform="signal", conversation_id="games")
        await spec.call()
        return _held()


def test_a_pass_starts_from_its_own_room_and_keeps_each_source_it_is_shown():
    assert looked_into() is None
    with gathering(GAMES):
        assert _held() == {message(GAMES)}
        note_sources(FROM_FRIENDS, Lineage.of({"row": ()}))
        assert _held() == {message(GAMES), message(FRIENDS)}
        note_sources(None)
        assert _held() == {message(GAMES), message(FRIENDS), unresolved(GAMES)}
        with gathering(FRIENDS):
            assert _held() == {message(FRIENDS)}
        assert message(GAMES) in _held()
    assert looked_into() is None


def test_every_pass_that_acts_gathers():
    with act_event("generated-pass", ActAuthority("club", room=GAMES)):
        assert _held() == {message(GAMES)}


async def test_a_look_that_tells_no_source_is_not_known_and_one_that_tells_is_kept():
    assert await _answered("play_status") == {message(GAMES), unresolved(GAMES)}
    assert await _answered("play_status", lambda: note_sources(FROM_FRIENDS)) == {
        message(GAMES), message(FRIENDS)}
    assert await _answered("play_status", lambda: record_requirement(DisclosureRequirement(
        FRIENDS, (message(FRIENDS),), location=True, location_subjects=("ann",)))) == {
        message(GAMES), message(FRIENDS), LineageEntry(PRESENCE, "ann", FRIENDS)}


SHOWN = Lineage.of({"row": (
    LineageEntry(PRESENCE, "ann", FRIENDS), LineageEntry(PRESENCE, "ben"),
    LineageEntry(PLAY, "ann"), LineageEntry(SOCIAL, "ann"), LineageEntry(ACQUAINTANCE, "gil"),
    LineageEntry(FACE, "ann", FRIENDS),
    LineageEntry(PERCEPTION, None, None, (message("signal:trip"),)))})


async def test_what_is_shown_unasked_passes_on_its_rooms_alone_and_what_is_looked_up_all_of_it():
    with gathering(GAMES):
        note_sources(SHOWN)
        assert _held() == {message(GAMES), message(FRIENDS), message("signal:trip")}
    assert await _answered("graph_search", lambda: note_sources(SHOWN)) == {
        message(GAMES), *SHOWN.entries()}


@pytest.mark.parametrize(("entry", "kept"), [
    (unresolved(None), unresolved(GAMES)), (unresolved(FRIENDS), unresolved(FRIENDS)),
    (LineageEntry(FACE, "ann"), unresolved(GAMES)),
    (LineageEntry(PERCEPTION, None, FRIENDS), unresolved(FRIENDS)),
    (LineageEntry("generated-kind", None, FRIENDS, (message(GAMES),)), unresolved(FRIENDS)),
])
def test_what_is_shown_unasked_and_cannot_be_placed_stays_not_known(entry, kept):
    with gathering(GAMES):
        note_sources(Lineage.of({"row": (entry,)}))
        assert _held() == {message(GAMES), kept}


async def test_a_job_that_a_tool_starts_is_shown_its_own_context_unasked():
    async def job() -> set[LineageEntry]:
        with gathering(ITS, before=SHOWN):
            note_sources(Lineage.of({"row": (LineageEntry(PRESENCE, "carl", FRIENDS),)}))
            return _held()

    found = []

    async def call() -> dict[str, str]:
        found.append(await job())
        return {"status": "ok"}

    await in_room(ToolSpec(name="subagent_create", description="", schema={}, call=call),
                  platform="signal", conversation_id="games").call()
    assert found == [{message(ITS), message(FRIENDS), *SHOWN.entries()}]


async def test_an_act_brings_in_nothing():
    assert await _answered("message_send") == {message(GAMES)}


@pytest.mark.parametrize(("job", "about", "known"), [
    ((), None, True), ((Lineage.of({"row": (message("signal:trip"),)}),), None, True),
    ((None,), None, False), ((), AskedAbout(by="ana"), False),
    ((), AskedAbout(missing="not_shown"), True),
])
def test_the_context_a_turn_starts_with_is_part_of_it(job, about, known):
    documents = SimpleNamespace(spec=DocumentsView, sources=(FROM_FRIENDS,))
    jobs = SimpleNamespace(lines=(SimpleNamespace(sources=job),))
    with gathering(GAMES):
        note_context(SimpleNamespace(  # type: ignore[arg-type]
            documents=documents, subagents=jobs, computer=None, asked_about=about))
        assert _held() == {message(GAMES), message(FRIENDS)} | (
            {entry for lineage in job if lineage for entry in lineage.entries()}) | (
            set() if known else {unresolved(GAMES)})


def test_what_a_turn_is_shown_of_the_computer_is_from_the_rooms_it_was_done_for():
    with gathering(GAMES):
        note_context(SimpleNamespace(  # type: ignore[arg-type]
            documents=None, subagents=None, asked_about=None,
            computer=SimpleNamespace(rooms=frozenset({FRIENDS}))))
        assert _held() == {message(GAMES), message(FRIENDS), unresolved(GAMES)}


async def test_a_job_goes_on_from_what_the_turn_that_gave_it_had_looked_into():
    rig = _Desk()
    with gathering(ITS):
        note_sources(FROM_FRIENDS)
        out = await _create(rig)
    row = await rig.store.get(UUID(out["id"]))
    assert row is not None
    kept = SubagentBrief.from_payload(row.payload).sources
    with gathering(ITS, before=Lineage.from_json(kept, origin=ITS)):
        assert _held() == {message(ITS), message(FRIENDS)}
    with gathering(ITS, before=Lineage.from_json(None, origin=ITS)):
        assert _held() == {message(ITS), unresolved(ITS)}


async def test_what_she_looked_up_herself_is_known_apart_from_what_stood_there():
    assert looked_up() is None and before_the_model() is None

    async def looks() -> dict[str, str]:
        note_sources(FROM_FRIENDS, Lineage.of({"row": (message("signal:games-before"),)}))
        note_beside(SHOWN)
        return {"status": "ok"}

    with gathering(GAMES):
        note_sources(SHOWN)
        assert looked_up() == Lineage.of({"row": ()})
        await in_room(ToolSpec(name="graph_search", description="", schema={}, call=looks),
                      platform="signal", conversation_id="games").call()
        assert looked_up({"signal:games-before"}) == FROM_FRIENDS, "and not where it was asked"
        kept = before_the_model()
        assert SHOWN in kept.records and FROM_FRIENDS in kept.records and not kept.untold
        note_looked_up(None)
        assert unresolved(GAMES) in set(looked_up().entries()) and before_the_model().untold


async def test_a_look_that_tells_no_source_counts_as_looked_up():
    async def call() -> dict[str, str]:
        return {"status": "ok"}

    with gathering(GAMES):
        await in_room(ToolSpec(name="play_status", description="", schema={}, call=call),
                      platform="signal", conversation_id="games").call()
        assert set(looked_up().entries()) == {unresolved(GAMES)}
