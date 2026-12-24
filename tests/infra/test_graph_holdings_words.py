"""Holdings never show what was not said, nor words an edit took away, nor a line to a row the
read never sends. On real Postgres, through the public door, in the threads world."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.schema import MESSAGES
from tests.infra.test_graph_holdings import NOW, _iso, ago, claim, edge
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import full, media, message, row, touch
from tests.infra.test_graph_threads import CANARY
from tests.infra.test_retrieval_scope import ROOM, UNIT


async def test_noras_message_never_delivered_and_what_touches_it_are_never_shown(
    door, scenario,
):
    """Her undelivered words, their picture, edit, reaction and removal: no row, no line, no
    byte of any answer; the same message delivered is shown."""
    await message(scenario, "item:nora-sent", "delivered words", person=None, is_nora=1,
                         delivery_status="sent", at=ago(minutes=30))
    key = await claim(scenario, "claim:about-her-words", at=ago(minutes=5))
    await edge(scenario, key, "item:nora-sent", "cites")
    asks = [("", {"until": _iso(NOW)}), ("", {"ids": f"{key},item:nora-sent"}), (f"/{key}", {})]
    before = [await door.bytes_of(path, **query) for path, query in asks]
    hidden: list[str] = []
    for status, at in (("pending", 10), ("failed", 11)):
        native = await message(scenario, f"item:nora-{status}", "words never said", person=None,
                               is_nora=1, delivery_status=status, at=ago(minutes=at))
        hidden += [f"item:nora-{status}",
                   await media(scenario, f"item:nora-{status}-media", native,
                               at=ago(minutes=at, seconds=1)),
                   await touch(scenario, "message_edit", f"item:nora-{status}-edit", native,
                               person=None, body="edited unsaid", at=ago(minutes=at, seconds=2)),
                   await touch(scenario, "message_reaction", f"item:nora-{status}-reaction",
                               native, emoji="+1", at=ago(minutes=at, seconds=3)),
                   await touch(scenario, "message_delete", f"item:nora-{status}-delete",
                               native, at=ago(minutes=at, seconds=4))]
    for target in hidden:
        await edge(scenario, key, target, "cites")
    assert [await door.bytes_of(path, **query) for path, query in asks] == before
    for target in hidden:
        _, body = await door.get(f"/{target}")
        assert body["outcome"] == "nothing_found", target
    shown = await door.payload(f"/{key}")
    assert shown["lines"] == [{"type": "cites", "to": "item:nora-sent"}]


async def _unsent(scenario: Any, count: int) -> None:
    rows = [{"graph_id": f"item:unsent-{n:04}", "unit": UNIT, "kind": "item", "basis": "observed",
             "writer": "fixture", "state": "live", "exposure": "external",
             "origin_room": full(ROOM), "identities": [],
             "occurred_at": ago(minutes=1, seconds=n), "asserted_at": ago(minutes=1),
             "platform": "signal", "conversation_id": ROOM, "conversation_type": "group",
             "sender_id": "nora", "ts": 0, "body": "unsent", "is_nora": 1,
             "delivery_status": "pending"} for n in range(count)]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": r["graph_id"], "unit": UNIT, "kind": "item", "table_name": "messages"}
            for r in rows])
        await conn.execute(sa.insert(MESSAGES), rows)


async def test_her_undelivered_messages_are_never_walked(door, scenario):
    """1,100 undelivered messages, newer than every shown row, never take a candidate's place."""
    await message(scenario, "item:older", at=ago(hours=2))
    await _unsent(scenario, 1100)
    page = await door.payload(limit=1, until=_iso(NOW))
    assert [item["id"] for item in page["items"]] == ["item:older"] and page["complete"]


async def test_a_message_edited_to_no_words_is_no_row_and_never_its_first_words(door, scenario):
    native = await message(scenario, "item:emptied", "the first words", at=ago(minutes=3))
    await touch(scenario, "message_edit", "item:emptied-edit", native, body="",
                at=ago(minutes=2))
    _, body = await door.get("/item:emptied")
    assert body["outcome"] == "nothing_found"
    page = await door.payload(until=_iso(NOW))
    assert "item:emptied" not in {item["id"] for item in page["items"]}


async def test_an_edit_its_message_cannot_take_gives_no_words(door, scenario):
    """An edit whose limits differ from its message's is not applied, and the old words are
    not offered in its place."""
    native = await message(scenario, "item:held", "the first words", at=ago(minutes=3))
    await touch(scenario, "message_edit", "item:held-edit", native, body="later words",
                exposure="internal", at=ago(minutes=2))
    words = await door.payload(ids="item:held")
    assert [(item["words"], item["text"]) for item in words["items"]] == [("none", None)]


async def test_a_line_to_a_row_the_read_never_sends_is_absent(door, scenario):
    """A grade, a skill, or a post's count the viewer may be shown but this read never sends:
    a line to it would say it exists, so none is drawn; a line to a message is."""
    key = await claim(scenario, "claim:rests-on-much", at=ago(minutes=5))
    await message(scenario, "item:said", at=ago(minutes=9))
    ends = ["item:said",
            await claim(scenario, "claim:a-grade", part="grade", identities=["fixture-thread-a"],
                        at=ago(minutes=8)),
            await claim(scenario, "claim:a-skill", part="skill", at=ago(minutes=7)),
            await row(scenario, "social_item_count", "item:a-count", room=None,
                      network="instagram", item_id="post-1", likes=1, likes_hidden=False)]
    for target in ends:
        await edge(scenario, key, target, "cites")
    for ask in ({"until": _iso(NOW)}, {"ids": key}):
        page = await door.payload(**ask)
        lines = {item["id"]: item["lines"] for item in page["items"]}[key]
        assert lines == [{"type": "cites", "to": "item:said"}], ask


async def test_a_message_with_no_time_is_left_out_of_the_window(door, scenario):
    """Messages are walked on `occurred_at`, which their writer always sets: one without it is
    in no window."""
    await message(scenario, "item:timed", at=ago(minutes=3))
    await message(scenario, "item:untimed", at=ago(minutes=2))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == "item:untimed")
                           .values(occurred_at=None))
    page = await door.payload(until=_iso(NOW))
    assert [item["id"] for item in page["items"]] == ["item:timed"]


async def test_a_claim_is_named_only_where_its_words_are_given(door, scenario):
    """What it is called travels with its text: by id, never in a window; and a claim whose
    text is withheld is not told of by its title either."""
    parts = {"title": "Release 8.0.3", "summary": "It waits for the client.",
             "attribute": "status", "value": "Waiting for approval"}
    key = await claim(scenario, "claim:release", part="fact", at=ago(minutes=5),
                      **parts)
    secret = await claim(scenario, "claim:secret", part="fact", at=ago(minutes=6), **parts,
                         content={"text": f"a note with {CANARY}"})
    [named] = (await door.payload(ids=key))["items"]
    assert {name: named[name] for name in parts} == parts
    assert {name: (await door.payload(f"/{key}"))[name] for name in parts} == parts
    unnamed = dict.fromkeys(parts)
    [withheld] = (await door.payload(ids=secret))["items"]
    assert (withheld["words"], {name: withheld[name] for name in parts}) == ("none", unnamed)
    for listed in (await door.payload(until=_iso(NOW)))["items"]:
        assert (listed["words"], {name: listed[name] for name in parts}) == ("not_sent", unnamed)
