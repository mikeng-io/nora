"""`draft_create`: what the tool saves, what it refuses, and what it keeps from the room the words
go to. The world is that of `test_drafts`. Generated placeholders."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa

from nora.conversation.adapters.tools.drafts import _make_draft_create
from nora.conversation.adapters.tools.rooms import _culture_preview
from nora.domain.identity import room_handle
from nora.domain.lineage import PORTAL, ROW, Lineage, RoomFacts, message
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.spoken import spoken_envelope
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.schema_drafts import DRAFTS
from nora.memory import ActAuthority, act_event, note_looked_up, note_sources
from nora.memory.adapters.graph_row_render import render_graph_row
from tests.builders import HONG_KONG
from tests.infra.test_drafts import ADA, BEN, HERE, T0, THERE, UNIT, WORDS, World, _relay
from tests.infra.test_drafts import engine as engine
from tests.infra.test_drafts import world as world
from tests.unit.test_graph_row_render import CLAIM


def _tool(world: World, *, tagger: str | None = ADA, platform: str = "signal",
          conversation: str = HERE, relay_turn: bool = False, line: str = "",
          asked: str = "", raw: dict[str, Any] | None = None) -> Any:
    class Deps:
        store = world.records
        message = SimpleNamespace(conversation_id=conversation, sender_id=conversation,
                                  message_id=line, timestamp=1, body=asked,
                                  raw=raw or {}) if line or asked else None
        metrics, relay, grant = world.metrics, world.relay(), None
        relay_requester = PersonRef(tagger, tagger.title()) if tagger else None
        relay_platform, conversation_id = platform, conversation
        now_fn = staticmethod(world.clock)

    Deps.relay_turn = relay_turn
    return _make_draft_create(Deps)


async def test_the_tool_saves_plain_words_and_sends_nothing(world):
    result = await _tool(world)(room=room_handle(f"signal:{THERE}"), text=f"**{WORDS}**")
    assert (result["status"], result["text"]) == ("ok", WORDS)
    _, body = await world.ask("GET", "/v1/graph/drafts")
    (item,) = body["payload"]["items"]
    assert (item["text"], item["state"]) == (WORDS, "waiting")
    assert world.heard() == []
    assert "transcript_read(room=" in result["note"] and "beside the draft" in result["note"]


async def test_a_draft_keeps_what_she_looked_up_for_it_and_not_where_it_was_asked(world):
    found = Lineage.of({ROW: (message("signal:generated-friends"),)})
    with act_event("generated-pass", ActAuthority(UNIT, room=f"signal:{HERE}")):
        note_sources(Lineage.of({ROW: (message("signal:generated-beside"),)}))
        note_looked_up(found, Lineage.of({ROW: (message(f"signal:{HERE}"),)}))
        assert (await _tool(world)(room=room_handle(f"signal:{THERE}"), text=WORDS))[
            "status"] == "ok"
    async with world.engine.connect() as conn:
        assert await conn.scalar(sa.select(DRAFTS.c.sources)) == found.to_json()


KEPT = "The generated pier was visited on every single evening of that generated week"


@pytest.mark.parametrize(("exposure", "direct", "location", "asked", "status"), [
    ("location", False, False, "", "refused"), ("location", False, True, "", "ok"),
    ("external", True, True, "", "refused"), ("external", True, True, f"Tell them: {KEPT}", "ok"),
    ("external", False, False, "", "ok"), ("internal", False, True, KEPT, "refused"),
], ids=["a location, for a room without", "a location, for a room with", "from the direct room",
        "from the direct room, as the asker wrote it", "for anybody", "nobody's to hear"])
async def test_the_tool_keeps_from_a_room_what_it_may_not_hear(
    world, exposure, direct, location, asked, status,
):
    world.location = location
    world.members(there={ADA, BEN})
    rooms = frozenset({f"{PORTAL}:{ADA}"})
    here = RoomFacts(PORTAL, frozenset({ADA}), UNIT, None, location=True)
    row = replace(CLAIM, content=KEPT, exposure=exposure,
                  origin_room=f"{PORTAL}:{ADA}" if direct else f"signal:{THERE}")
    with act_event("generated-pass", ActAuthority(UNIT)):
        render_graph_row(row, now=T0, reading_room=here, dm_rooms=rooms, zone=HONG_KONG)
        result = await _tool(world, platform=PORTAL, conversation=ADA, asked=asked)(
            room=room_handle(f"signal:{THERE}"), text=f"By the way, {KEPT}.")
        relayed = await _relay(world, KEPT)
    assert result["status"] == status, result
    assert relayed == ("refused" if exposure == "internal" else "ok")  # a relay is as it was


async def test_words_said_aloud_in_a_call_are_not_the_askers_own_writing(world):
    world.members(there={ADA, BEN})
    row = replace(CLAIM, content=KEPT, exposure="external", origin_room=f"{PORTAL}:{ADA}")
    here = RoomFacts(PORTAL, frozenset({ADA}), UNIT, None, location=True)
    with act_event("generated-pass", ActAuthority(UNIT)):
        render_graph_row(row, now=T0, reading_room=here, dm_rooms=frozenset({f"{PORTAL}:{ADA}"}),
                         zone=HONG_KONG)
        results = [await _tool(
            world, platform=PORTAL, conversation=ADA, asked=f"Tell them: {KEPT}", raw=raw,
        )(room=room_handle(f"signal:{THERE}"), text=f"By the way, {KEPT}.")
            for raw in (spoken_envelope("generated-call", 0), {})]
    assert [result["status"] for result in results] == ["refused", "ok"]


@pytest.mark.parametrize(("exposure", "direct", "status"), [
    ("location", False, "refused"), ("external", True, "refused"), ("external", False, "ok"),
], ids=["a location", "from the direct room", "for anybody"])
async def test_the_tool_keeps_from_a_room_what_a_room_profile_showed(
    world, exposure, direct, status,
):
    row = replace(CLAIM, content={"text": KEPT}, exposure=exposure)
    read = SimpleNamespace(
        profile=SimpleNamespace(
            status="ok", limits=(), cause=None, parts=(("fact", (row,)),)),
        origin_marker=lambda _row: "", from_direct_room=lambda _row: direct)
    with act_event("generated-pass", ActAuthority(UNIT)):
        shown = _culture_preview(read, content_checks=True, location=True)
        result = await _tool(world)(
            room=room_handle(f"signal:{THERE}"), text=f"By the way, {KEPT}.")
    assert (shown["summary"], result["status"]) == (KEPT, status)


async def test_a_draft_asked_for_in_the_portal_can_be_approved(world):
    line = await world.records.append(message=NormalizedMessage(
        platform=PORTAL, conversation_id=ADA, conversation_type="dm", sender_id=ADA,
        sender_name="Ada", body="Generated words", timestamp=1, raw={},
        message_id="generated-operation"), person_id=ADA)
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(MESSAGES).values(
            id=line, platform=PORTAL, conversation_id=ADA, conversation_type="dm", sender_id=ADA,
            ts=1, body="Generated words", is_nora=0))
    result = await _tool(world, platform=PORTAL, conversation=ADA, line="generated-operation")(
        room=room_handle(f"signal:{THERE}"), text=WORDS)
    assert result["status"] == "ok"
    _, body = await world.ask("GET", "/v1/graph/drafts")
    (item,) = body["payload"]["items"]
    assert item["message"] == str(line)
    await world.approve(UUID(item["id"]))
    await world.say()
    assert world.heard() == [(THERE, f"{ADA.title()}: {WORDS}")]


@pytest.mark.parametrize("asked", [
    {"tagger": None}, {"relay_turn": True}, {"room": "generated-elsewhere"},
    {"room": room_handle(f"signal:{HERE}")}, {"text": "  "}, {"text": "x" * 1801}, {"lost": True},
    {"unnamed": True},
], ids=["nobody asked", "a relayed turn", "no such room", "the same room", "no words", "too long",
        "a room the asker is not in", "a room without a name"])
async def test_the_tool_saves_nothing_it_could_not_send(world, asked):
    if asked.pop("lost", False):
        world.members(there={BEN})
    if asked.pop("unnamed", False):
        world.label = " "
        world.members(there={ADA, BEN})
    room, text = asked.pop("room", room_handle(f"signal:{THERE}")), asked.pop("text", WORDS)
    result = await _tool(world, **asked)(room=room, text=text)
    assert result["status"] == "refused" and result["note"]
    assert await world.drafts.page(frozenset({ADA}), before=None, limit=5) == ()
