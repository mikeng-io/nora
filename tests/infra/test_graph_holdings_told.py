"""Holdings that only hold another row, are about one, or have nothing to say. On real Postgres,
through the public door, in the threads world."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import sqlalchemy as sa

from nora.infra.sql.schema import ROLLUP_BUILD
from nora.memory.app.holdings import HoldingReads
from tests.infra.test_graph_holdings import NOW, _iso, ago, claim, edge, make_door
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import media, message, row, touch
from tests.infra.test_graph_threads import DM_A, A, B, _Bindings, _screen
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT


async def talk(scenario: Any, key: str, *members: str, room: str = ROOM, minutes: float = 5,
               **fields: Any) -> str:
    """A conversation of `members`, with a line to each, as the exchange writer leaves it."""
    await row(scenario, "graph_exchange", key, room=room, at=ago(minutes=minutes), people=(A,),
              platform="signal", conversation_id=room, first_ts=0, first_id=0, last_ts=0,
              last_id=0, text="A: stored text", members=list(members), **fields)
    for member in members:
        await edge(scenario, key, member, "cites")
    return key


async def _ids(door: Any, **query: Any) -> list[str]:
    return [item["id"] for item in (await door.payload(until=_iso(NOW), **query))["items"]]


async def test_a_conversation_of_one_message_is_that_message_everywhere(door, scenario):
    """No row in the window, one line where a claim cites both, and its id answers with it."""
    await message(scenario, "item:alone", "words said alone", at=ago(minutes=6))
    await talk(scenario, "aggregate:alone", "item:alone")
    note = await claim(scenario, "claim:note", at=ago(minutes=1))
    await edge(scenario, note, "aggregate:alone", "cites")
    await edge(scenario, note, "item:alone", "cites")
    page = await door.payload(until=_iso(NOW))
    assert [(item["id"], item["lines"]) for item in page["items"]] == [
        (note, [{"type": "cites", "to": "item:alone"}]), ("item:alone", [])]
    for ask in ("aggregate:alone", "aggregate:alone,item:alone"):
        words = await door.payload(ids=ask)
        assert [(item["id"], item["text"]) for item in words["items"]] == [
            ("item:alone", "words said alone")], ask
    detail = await door.payload("/aggregate:alone")
    assert (detail["id"], detail["form"], detail["text"]) == (
        "item:alone", "message", "words said alone")


async def test_a_question_about_it_is_answered_under_the_id_that_was_asked(door, scenario):
    """What a chat asked about keeps its id there, whatever row it is told as."""
    await message(scenario, "item:alone", "words said alone")
    await talk(scenario, "aggregate:alone", "item:alone")
    reads = HoldingReads(graph=door.graph.engine, bindings=_Bindings(),
                         viewer_access=door.graph.ask, screen=_screen())
    found = await reads.current_words(A, unit=UNIT, ids=("aggregate:alone",))
    assert {key: held.id for key, held in found.payload.items()} == {
        "aggregate:alone": "item:alone"}


async def test_a_conversation_never_leads_to_a_message_its_reader_may_not_see(door, scenario):
    await message(scenario, "item:kept-inside", "never to be read", exposure="internal")
    await talk(scenario, "aggregate:hidden", "item:kept-inside")
    note = await claim(scenario, "claim:note", at=ago(minutes=1))
    await edge(scenario, note, "aggregate:hidden", "cites")
    page = await door.payload(until=_iso(NOW))
    assert [(item["id"], item["lines"]) for item in page["items"]] == [(note, [])]
    _, body = await door.get("/aggregate:hidden")
    assert body["outcome"] == "nothing_found"


async def test_in_a_direct_room_the_words_stay_there_whichever_row_is_asked(door, scenario):
    await message(scenario, "item:one", "said to Nora", room=DM_A, at=ago(minutes=8))
    await message(scenario, "item:two", "and more", room=DM_A, at=ago(minutes=7))
    await talk(scenario, "aggregate:alone", "item:one", room=DM_A)
    await talk(scenario, "aggregate:talk", "item:one", "item:two", room=DM_A)
    words = await door.payload(ids="aggregate:alone,aggregate:talk")
    assert [(item["id"], item["words"], item["text"]) for item in words["items"]] == [
        ("item:one", "direct_room", None), ("aggregate:talk", "direct_room", None)]
    for key in ("aggregate:alone", "aggregate:talk"):
        _, body = await door.get(f"/{key}", viewer=B)
        assert body["outcome"] == "nothing_found"


async def test_a_message_that_is_only_a_picture_is_that_picture(door, scenario):
    """On its own, as the one message of a conversation, and as the start of a longer one."""
    native = await message(scenario, "item:bare", "", at=ago(minutes=9))
    await media(scenario, "item:picture", native, at=ago(minutes=9))
    await message(scenario, "item:reply", "what a view", at=ago(minutes=8))
    await talk(scenario, "aggregate:alone", "item:bare", minutes=7)
    await talk(scenario, "aggregate:talk", "item:bare", "item:reply", minutes=6)
    page = await door.payload(until=_iso(NOW))
    assert [(item["id"], [line["to"] for line in item["lines"]]) for item in page["items"]] == [
        ("aggregate:talk", ["item:picture", "item:reply"]), ("item:reply", []),
        ("item:picture", [])]
    shown = {ask: await door.payload(f"/{ask}") for ask in (
        "item:bare", "aggregate:alone", "aggregate:talk")}
    assert {ask: (item["id"], item["text"]) for ask, item in shown.items()} == {
        "item:bare": ("item:picture", "a picture: item:picture"),
        "aggregate:alone": ("item:picture", "a picture: item:picture"),
        "aggregate:talk": ("aggregate:talk", "a picture: item:picture")}


class _Titled:
    """The member engine, with a title on some claims as their column holds it."""

    def __init__(self, engine: Any, titles: dict[str, str]) -> None:
        self.engine, self.titles = engine, titles

    @asynccontextmanager
    async def open_member(self, *args: Any) -> AsyncIterator[Any]:
        titles = self.titles

        class _Read:
            def __getattr__(self, name: str) -> Any:
                return getattr(read, name)

            async def open_rows(self, ids: tuple[str, ...], **kind: Any) -> Any:
                found = await read.open_rows(ids, **kind)
                return replace(found, values=tuple(
                    replace(one, image={**(one.image or {}), "title": titles[one.graph_id]})
                    if one.graph_id in titles else one for one in found.values))

        async with self.engine.open_member(*args) as read:
            yield _Read()


async def test_a_conversation_is_called_by_the_newest_live_note_its_reader_may_see(
    scenario, aiohttp_client,
):
    titles = {"claim:older": "An older name", "claim:newer": "A dinner on Friday",
              "claim:elsewhere": "Of another room", "claim:replaced": "No longer held"}
    door = await make_door(scenario, aiohttp_client,
                           engine=lambda engine: _Titled(engine, titles))
    await message(scenario, "item:one", "friday then?", at=ago(minutes=9))
    await message(scenario, "item:two", "friday it is", at=ago(minutes=8))
    key = await talk(scenario, "aggregate:talk", "item:one", "item:two")
    assert (await door.payload(f"/{key}"))["title"] is None
    await claim(scenario, "claim:older", at=ago(minutes=4))
    await claim(scenario, "claim:newer", at=ago(minutes=3))
    await claim(scenario, "claim:untitled", at=ago(minutes=2))
    await claim(scenario, "claim:elsewhere", room=OTHER_ROOM, at=ago(minutes=1))
    await claim(scenario, "claim:replaced", state="superseded", at=ago(seconds=30))
    for note, kind in (("claim:older", "cites"), ("claim:newer", "rests_on"),
                       ("claim:untitled", "cites"), ("claim:elsewhere", "cites"),
                       ("claim:replaced", "cites")):
        await edge(scenario, note, key, kind)
    detail = await door.payload(f"/{key}")
    assert (detail["title"], detail["text"]) == ("A dinner on Friday", "friday then?")


async def _count(scenario: Any, key: str, native: int, **found: Any) -> str:
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.select(ROLLUP_BUILD.c.id).where(
            ROLLUP_BUILD.c.status == "current")) or await conn.scalar(
            sa.insert(ROLLUP_BUILD).values(
                code_version="fixture", params_sha256="fixture", status="current",
            ).returning(ROLLUP_BUILD.c.id))
    return await row(scenario, "rollup_response", key, build_id=build, build_lineage=[],
                     valid_from_ms=0, valid_to_ms=0, as_of_ms=0, message_id=native,
                     platform="signal", conversation_id=ROOM, sent_ts=0, edits=0, follows=0,
                     responders=[], named_persons=[], outcome="open", **found)


async def _platform(scenario: Any, table: str, key: str, kind: str, **fields: Any) -> str:
    held = {"platform": "signal", "account_key": "account", "conversation_id": ROOM,
            "source_kind": kind, "object_ref": key, "coverage": {}}
    if table == "platform_observation":
        held |= {"contract": 1, "event_id": key, "source_digest": key, "received_ms": 0,
                 "actor_status": "known", "time_quality": "bridge_local"}
    return await row(scenario, table, key, **(held | fields))


async def test_a_row_with_nothing_to_say_is_nowhere_and_its_neighbour_that_says_something_is(
    door, scenario,
):
    """Each kind beside one that does say something, so neither is there by chance."""
    native = await message(scenario, "item:said", at=ago(minutes=40))
    gone = await message(scenario, "item:gone", "taken back", at=ago(minutes=39))
    await touch(scenario, "message_delete", "item:gone-removal", gone)
    named = {"fields": {"name": "Hikers"}}
    says = {
        "item:said", "item:gone-removal",
        await touch(scenario, "message_reaction", "item:heart", native, emoji="+1"),
        await touch(scenario, "message_edit", "item:last-edit", native, body="as it stands",
                    at=ago(minutes=1)),
        await _count(scenario, "aggregate:answers", native, replies=2, reactions=0),
        await _platform(scenario, "platform_observation", "item:named", "room",
                        operation="revise", payload=named),
        await _platform(scenario, "platform_object_state", "aggregate:poll", "poll",
                        source_state={"question": "Which day?"}),
    }
    silent = [
        "item:gone",
        await media(scenario, "item:gone-picture", gone),
        await message_without_words(scenario),
        await touch(scenario, "message_reaction", "item:heart-back", native, emoji="+1",
                    removed=1),
        await touch(scenario, "message_reaction", "item:to-gone", gone, emoji="+1"),
        await _count(scenario, "aggregate:no-answer", native, replies=0, reactions=0),
        await _platform(scenario, "platform_observation", "item:flags", "message_metadata",
                        operation="create", payload={"view_once": True}),
        await _platform(scenario, "platform_observation", "item:pin-unknown", "pin",
                        operation="add", payload={}),
        await _platform(scenario, "platform_observation", "item:as-reported", "room",
                        operation="snapshot", payload=named),
        await _platform(scenario, "platform_object_state", "aggregate:room", "room",
                        source_state=named),
    ]
    note = await claim(scenario, "claim:note", at=ago(seconds=1))
    for target in (*says, *silent):
        await edge(scenario, note, target, "cites")
    page = await door.payload(until=_iso(NOW))
    assert {item["id"] for item in page["items"]} == {note, *says}
    assert {line["to"] for line in page["items"][0]["lines"]} == says
    for key in silent:
        _, body = await door.get(f"/{key}")
        assert body["outcome"] == "nothing_found", key


async def message_without_words(scenario: Any) -> str:
    await message(scenario, "item:wordless", "  ")
    return "item:wordless"


async def test_only_the_last_edit_of_a_message_is_a_row(door, scenario):
    native = await message(scenario, "item:said", "first", at=ago(minutes=9))
    await touch(scenario, "message_edit", "item:edit-1", native, body="second", at=ago(minutes=8))
    await touch(scenario, "message_edit", "item:edit-2", native, body="third", at=ago(minutes=7))
    assert await _ids(door) == ["item:edit-2", "item:said"]
    (edit,) = (await door.payload(ids="item:edit-2"))["items"]
    assert (edit["text"], edit["of"]) == ("third", "item:said")


async def test_conversations_of_one_message_never_take_a_place_on_a_page(door, scenario):
    """A page of three holds three rows that say something, with 300 newer ones that do not."""
    for n in range(4):
        await message(scenario, f"item:seen-{n}", at=ago(hours=2, minutes=n))
    before = await door.bytes_of(limit=3, until=_iso(NOW))
    for n in range(300):
        await row(scenario, "graph_exchange", f"aggregate:alone-{n:03}", at=ago(minutes=5),
                  platform="signal", conversation_id=ROOM, first_ts=n, first_id=n, last_ts=n,
                  last_id=n, text="A: words", members=["item:seen-0"])
    assert await door.bytes_of(limit=3, until=_iso(NOW)) == before
