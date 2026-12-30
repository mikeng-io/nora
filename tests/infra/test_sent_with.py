"""What a message was sent with, as people read it in the graph, in a thread and on their own page:
its kind and what it shows, never the marker that stands for it in the stored words. On real
Postgres."""

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.schema import MEDIA_OBJECTS
from nora.memory.adapters.threads_api import _to_detail
from nora.memory.app.subject_claims import SubjectClaimReads
from nora.memory.domain.threads import thread_address
from tests.infra.managed_member_access import claims_page
from tests.infra.test_graph_holdings import NOW, _iso, ago, claim, edge, intention
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import media, message, touch
from tests.infra.test_graph_holdings_told import talk
from tests.infra.test_graph_threads import DM_A, A, B, _Bindings, _Graph, _reads, _screen
from tests.infra.test_retrieval_scope import OTHER_ROOM, UNIT

#: A held picture's handle is the start of its digest, which the fixture takes from its id.
DOG, CAT = "d09d09-dog", "ca7ca7-cat"


def shown(kind: str, description: str | None = None) -> dict[str, Any]:
    return {"kind": kind, "description": description, "picture": None}


async def undescribed(scenario: Any, key: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MEDIA_OBJECTS).where(
            MEDIA_OBJECTS.c.sha256.startswith(key[:6])).values(description=""))


async def one(door: Any, key: str) -> tuple[Any, ...]:
    item = await door.payload(f"/{key}")
    assert "[" not in (item["text"] or "")
    return item["id"], item["form"], item["text"], item["attached"]


async def test_a_message_that_is_only_a_picture_says_what_it_shows(door, scenario):
    """One row on the page, the picture; and while nobody described it, that it is a sticker."""
    dog = await message(scenario, "item:dog", "[image d09d09]", at=ago(minutes=9))
    await media(scenario, DOG, dog, at=ago(minutes=9))
    cat = await message(scenario, "item:cat", "[sticker ca7ca7]", at=ago(minutes=8))
    await media(scenario, CAT, cat, at=ago(minutes=8))
    await undescribed(scenario, CAT)
    page = await door.payload(until=_iso(NOW))
    assert [item["id"] for item in page["items"]] == [CAT, DOG]
    assert await one(door, "item:dog") == (
        DOG, "media", f"a picture: {DOG}", [shown("image", f"a picture: {DOG}")])
    assert await one(door, "item:cat") == (CAT, "media", None, [shown("sticker")])


@pytest.mark.parametrize(("body", "text", "attached"), [
    ("[voice note 00aa11]", None, [shown("voice")]),
    ("[image]", None, [shown("image")]),
    ("the plan [document 00aa11]", "the plan", [shown("document")]),
    ("look [image d09d09]", "look", [shown("image", f"a picture: {DOG}")]),
    ("[image d09d09] [file 00aa11]", None, [
        shown("image", f"a picture: {DOG}"), shown("file")]),
])
async def test_anything_else_it_was_sent_with_stands_beside_its_words(
    door, scenario, body, text, attached,
):
    native = await message(scenario, "item:one", body, at=ago(minutes=9))
    if "d09d09" in body:
        await media(scenario, DOG, native, at=ago(minutes=9))
    page = await door.payload(until=_iso(NOW))
    assert "item:one" in [item["id"] for item in page["items"]]
    assert all(item["attached"] == [] for item in page["items"]), "a list gives no words"
    assert await one(door, "item:one") == ("item:one", "message", text, attached)


async def test_what_is_about_such_a_message_says_what_that_was(door, scenario):
    voice = await message(scenario, "item:voice", "[voice note 00aa11]", at=ago(minutes=9))
    await message(scenario, "item:more", "[file 00aa11]", at=ago(minutes=8))
    key = await talk(scenario, "aggregate:talk", "item:voice", "item:more")
    await touch(scenario, "message_reaction", "item:heart", voice, person=B, emoji="+1")
    for about in (key, "item:heart"):
        assert (await one(door, about))[2:] == (None, [shown("voice")]), about


async def test_another_messages_picture_is_not_told_by_a_handle_somebody_typed(door, scenario):
    """Nor is anything told of what was sent in a direct room."""
    theirs = await message(scenario, "item:theirs", "[image d09d09]", room=DM_A)
    await media(scenario, DOG, theirs, room=DM_A)
    await message(scenario, "item:typed", "see [image d09d09]", at=ago(minutes=9))
    assert await one(door, "item:typed") == ("item:typed", "message", "see", [shown("image")])
    own = await door.payload("/item:theirs")
    assert (own["words"], own["text"], own["attached"]) == ("direct_room", None, [])


async def test_a_thread_says_what_a_message_it_rests_on_was_sent_with(scenario):
    dog = await message(scenario, "item:dog", "[image d09d09]", at=ago(minutes=9))
    await media(scenario, DOG, dog, at=ago(minutes=9))
    both = await message(scenario, "item:both", "her too [image ca7ca7]", at=ago(minutes=8))
    await media(scenario, CAT, both, at=ago(minutes=8))
    await intention(scenario, "intention:walk", at=ago(minutes=5))
    # The picture and the message it came with are told once.
    for basis in ("item:dog", DOG, CAT):
        await edge(scenario, "intention:walk", basis, "rests_on")
    read = await _reads(_Graph(scenario)).get_thread(
        A, thread_id=thread_address(UNIT, "intention:walk"))
    rests = _to_detail(read.payload).model_dump(mode="json")["rests_on"]
    assert [(row["form"], row["text"], row["attached"]) for row in rests] == [
        ("media", f"a picture: {CAT}", [shown("image", f"a picture: {CAT}")]),
        ("message", None, [shown("image", f"a picture: {DOG}")])]


async def test_a_source_of_a_belief_says_what_it_was_sent_with(scenario):
    dog = await message(scenario, "item:dog", "[image d09d09]", at=ago(minutes=9))
    await media(scenario, DOG, dog, at=ago(minutes=9))
    # The page knows this picture from a room its reader is not in, and says nothing of it.
    cat = await message(scenario, "item:cat", "[image ca7ca7]", at=ago(minutes=8))
    await media(scenario, CAT, cat, at=ago(minutes=8), room=OTHER_ROOM)
    await claim(scenario, "claim:dog", part="fact", identities=[A])
    for item in ("item:cat", "item:dog"):
        await edge(scenario, "claim:dog", item, "cites")
    read = await SubjectClaimReads(
        read=claims_page(scenario, UNIT).read, bindings=_Bindings(),
        viewer_access=_Graph(scenario).ask, screen=_screen()).list_claims(A, unit=UNIT)
    (found,) = read.payload.items
    assert [(source.text, [(thing.kind, thing.description) for thing in source.attached])
            for source in found.sources] == [
                (None, [("image", None)]), (None, [("image", f"a picture: {DOG}")])]
    assert "d09d09]" not in json.dumps([source.text for source in found.sources])
