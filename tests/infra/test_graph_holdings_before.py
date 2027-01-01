"""What a row said before Nora revised it, on real Postgres through the public door: told of what
goes on and what she means to do, only where the viewer may see that version too, and only where
all it came from is known and still stands."""

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import (
    DISPUTE,
    EDGE,
    GRAPH_EXCHANGE,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.graph_revocation_schema import GRAPH_RESTORE_REVOCATION
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    SOCIAL_ITEM,
)
from nora.memory.adapters import query_engine_member, query_engine_standing
from tests.infra.test_a_unit_that_is_off import at_time
from tests.infra.test_graph_holdings import (
    NOW,
    SENTENCE,
    A,
    B,
    _iso,
    ago,
    claim,
    door,
    edge,
    forget,
    intention,
)
from tests.infra.test_graph_threads import DM_A, said_in
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT

__all__ = ["door"]


async def _said(scenario: Any, key: str = "said", **fields: Any) -> str:
    await scenario.item(key, "Bob said it", person=B, at=ago(hours=6), origin_room=said_in(ROOM),
                        exposure="external", **fields)
    return key


async def _cites(scenario: Any, key: str, *of: str) -> str:
    """`key` came from `of`, or from a message of its own that stands."""
    for one in of or (await _said(scenario, f"{key}:heard"),):
        await edge(scenario, key, one, "cites")
    return key


async def _revised(scenario: Any, key: str = "dinner", **was: Any) -> str:
    """A situation that replaced the version `was`, which came from a message, two hours later."""
    fields = {"title": "Dinner at the pier", "summary": "At the pier at seven.", **was}
    await _cites(scenario, await claim(
        scenario, f"{key}:was", state="superseded", at=ago(hours=5), **fields))
    now = {name: was[name] for name in ("part", "identities") if name in was}
    return await claim(scenario, key, at=ago(hours=3), replaces=f"{key}:was",
                       title="Dinner at the market", summary="At the market at seven.", **now)


async def _before(door: Any, key: str, viewer: str = A) -> Any:
    [row] = (await door.payload(viewer=viewer, ids=key))["items"]
    assert row["text"] == f"{SENTENCE}: {key}"
    return row["before"]


async def test_a_revised_matter_is_told_with_what_it_said_before(door, scenario):
    key = await _revised(scenario)
    [row] = (await door.payload(ids=key))["items"]
    assert row["written_at"] == _iso(ago(hours=3))
    assert row["before"] == {
        "text": f"{SENTENCE}: dinner:was", "title": "Dinner at the pier",
        "summary": "At the pier at seven.", "due_at": None, "written_at": _iso(ago(hours=5))}
    # Read alone it is the same row, and the version before is no row of its own.
    assert (await door.payload(f"/{key}"))["before"] == row["before"]
    assert (await door.payload(ids=f"{key},{key}:was"))["items"] == [row]


async def test_the_shape_says_when_it_was_written_and_nothing_of_before(door, scenario):
    key = await _revised(scenario)
    [row] = (await door.payload(since=_iso(ago(hours=4)), until=_iso(NOW)))["items"]
    assert (row["id"], row["written_at"], row["before"]) == (key, _iso(ago(hours=3)), None)
    assert "pier" not in await door.bytes_of(open="true")


async def test_an_intention_is_told_with_when_it_was_due(door, scenario):
    await _cites(scenario, await intention(
        scenario, "remind:was", state="superseded", at=ago(hours=5), **at_time(ago(hours=-20))))
    await intention(scenario, "remind", at=ago(hours=3), replaces="remind:was")
    before = await _before(door, "remind")
    assert (before["text"], before["due_at"]) == (
        f"{SENTENCE}: remind:was", _iso(ago(hours=-20)))


async def test_a_version_the_viewer_may_not_see_is_not_told(door, scenario):
    """B views the other room and A does not; and what A was told alone stays A's."""
    key = await _revised(scenario, room=OTHER_ROOM)
    alone = await _revised(scenario, "alone", room=DM_A)
    assert await _before(door, key, B) is not None
    assert await _before(door, key, A) is None
    assert await _before(door, alone, B) is None
    assert "pier" not in await door.bytes_of(f"/{key}", viewer=A)


@pytest.mark.parametrize("part", ["fact", "trait"])
async def test_an_old_belief_about_somebody_is_never_told(door, scenario, part):
    assert await _before(door, await _revised(scenario, part=part, identities=[A])) is None


@pytest.mark.parametrize("state", ["retired", "awaiting_weighing"])
async def test_only_a_version_that_gave_way_is_told(door, scenario, state):
    await _cites(scenario, await claim(scenario, "matter:was", state=state, at=ago(hours=5)))
    assert await _before(door, await claim(
        scenario, "matter", at=ago(hours=3), replaces="matter:was")) is None


async def _dispute(scenario: Any, target: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=f"dispute:{target}", unit=UNIT, kind="item", table_name="dispute"))
        await conn.execute(sa.insert(DISPUTE).values(
            graph_id=f"dispute:{target}", unit=UNIT, author=B, claim_id=target,
            asserted_at=ago(hours=4)))


async def test_a_version_somebody_disputed_is_not_told_nor_what_repeats_it(door, scenario):
    key = await _revised(scenario)
    await _cites(scenario, await claim(scenario, "first", at=ago(hours=7), state="superseded"))
    last = await claim(scenario, "last", at=ago(hours=1), replaces=await _cites(
        scenario, await claim(
            scenario, "middle", at=ago(hours=5), state="superseded", replaces="first")))
    assert await _before(door, key) is not None and await _before(door, last) is not None
    await _dispute(scenario, f"{key}:was")
    await _dispute(scenario, "first")
    assert await _before(door, key) is None and await _before(door, last) is None


async def _on(scenario: Any, key: str, table: sa.Table, **fields: Any) -> str:
    """A row of `table` that belongs to the message `key`."""
    found = f"{key}:{table.name}"
    async with scenario.engine.begin() as conn:
        native = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == key))
        await conn.execute(sa.insert(REGISTRY).values(id=found, unit=UNIT, kind="item"))
        await conn.execute(sa.insert(table).values(
            graph_id=found, unit=UNIT, message_id=native, origin_room=said_in(ROOM),
            occurred_at=ago(hours=4), asserted_at=ago(hours=4), **fields))
    return found


_THEN = int(ago(hours=4).timestamp() * 1000)


async def _taken_back(scenario: Any, key: str) -> None:
    await _on(scenario, key, MESSAGE_DELETE, sender_id="fixture", ts=_THEN)


async def _edited(scenario: Any, key: str) -> str:
    return await _on(scenario, key, MESSAGE_EDIT, body="Bob never said it", ts=_THEN)


async def _gone(scenario: Any, key: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(REGISTRY).where(REGISTRY.c.id == key).values(
            state="tombstoned", content_hash="0" * 64, tombstoned_at=NOW))


async def _hidden(scenario: Any, key: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == key).values(
            hidden_at=int(NOW.timestamp() * 1000)))


@pytest.mark.parametrize("change", [_taken_back, _edited, _hidden, _gone, forget])
async def test_a_version_is_told_no_more_once_what_it_came_from_was_changed(
    door, scenario, change,
):
    key = await _revised(scenario)
    await edge(scenario, f"{key}:was", await _said(scenario), "cites")
    assert await _before(door, key) is not None
    await change(scenario, "said")
    assert await _before(door, key) is None


@pytest.mark.parametrize("way", [
    "a talk", "a picture", "her own edit", "another belief", "the version before it"])
async def test_what_a_version_came_from_is_followed_to_its_end(door, scenario, way):
    key, said = await _revised(scenario), "said"
    if way == "a talk":
        await scenario.exchange("talk", at=ago(hours=6), person=B, origin_room=said_in(ROOM))
        said = "talk-message"
        await edge(scenario, f"{key}:was", "talk", "cites")
    elif way == "a picture":
        await edge(scenario, f"{key}:was", await _on(
            scenario, await _said(scenario), MEDIA_ITEM, sha256="0" * 64, media_type="image/png",
        ), "cites")
    elif way == "her own edit":
        await edge(scenario, f"{key}:was", await _edited(
            scenario, await _said(scenario, is_nora=1)), "cites")
    else:
        await _cites(scenario, await claim(
            scenario, "earlier", at=ago(hours=6), state="superseded"), await _said(scenario))
        if way == "another belief":
            await edge(scenario, f"{key}:was", "earlier", "draws_on")
        else:
            key = await claim(scenario, "last", at=ago(hours=1), replaces=await _cites(
                scenario, await claim(
                    scenario, "middle", at=ago(hours=5), state="superseded", replaces="earlier")))
    assert await _before(door, key) is not None
    await _taken_back(scenario, said)
    assert await _before(door, key) is None


@pytest.mark.parametrize("step", ["a talk", "a picture", "another belief"])
async def test_what_was_asked_to_be_forgotten_on_the_way_ends_it_though_the_message_stands(
    door, scenario, step,
):
    key, one = await _revised(scenario), "talk"
    if step == "a talk":
        await scenario.exchange(one, at=ago(hours=6), person=B, origin_room=said_in(ROOM))
    elif step == "a picture":
        one = await _on(scenario, await _said(scenario), MEDIA_ITEM, sha256="0" * 64,
                        media_type="image/png")
    else:
        one = await _cites(scenario, await claim(scenario, "earlier", at=ago(hours=6)))
    await edge(scenario, f"{key}:was", one, "draws_on" if step == "another belief" else "cites")
    assert await _before(door, key) is not None
    await forget(scenario, one)
    assert await _before(door, key) is None


async def test_a_message_that_was_taken_out_of_a_talk_still_counts(door, scenario):
    """The talk no longer names it, and only its retired line says that it was there."""
    key = await _revised(scenario)
    await scenario.exchange("talk", at=ago(hours=6), person=B, origin_room=said_in(ROOM))
    await _cites(scenario, "talk", await _said(scenario, "other"))
    await edge(scenario, f"{key}:was", "talk", "cites")
    assert await _before(door, key) is not None
    await _taken_back(scenario, "talk-message")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == "talk").values(members=["other"]))
        left = await conn.execute(sa.update(EDGE).where(
            EDGE.c.src_id == "talk", EDGE.c.dst_id == "talk-message").values(state="retired"))
    assert left.rowcount == 1
    assert await _before(door, key) is None


async def test_whom_a_version_is_about_is_no_source_of_it(door, scenario):
    key = await _revised(scenario)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id="bob", unit=UNIT, kind="entity"))
    await edge(scenario, f"{key}:was", "bob", "about")
    assert await _before(door, key) is not None


async def test_a_plan_is_told_no_more_once_the_belief_it_rests_on_lost_its_words(door, scenario):
    await intention(scenario, "remind:was", state="superseded", at=ago(hours=5))
    await intention(scenario, "remind", at=ago(hours=3), replaces="remind:was")
    await claim(scenario, "belief", at=ago(hours=6))
    await edge(scenario, "remind:was", "belief")
    await edge(scenario, "belief", await _said(scenario), "cites")
    assert await _before(door, "remind") is not None
    await _taken_back(scenario, "said")
    assert await _before(door, "remind") is None


async def _post(scenario: Any) -> str:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="post", unit=UNIT, kind="item", table_name="social_item"))
        await conn.execute(sa.insert(SOCIAL_ITEM).values(
            graph_id="post", unit=UNIT, network="instagram", item_id="post", account="fixture",
            source_kind="post", person=B, identities=[B], origin="poll", taken_at=ago(hours=6),
            seen_at=ago(hours=6), occurred_at=ago(hours=6), asserted_at=ago(hours=6)))
    return "post"


async def _reaction(scenario: Any) -> str:
    return await _on(scenario, await _said(scenario), MESSAGE_REACTION, sender_id="fixture",
                     person_id=B, emoji="+1", ts=_THEN)


async def _removal(scenario: Any) -> str:
    return await _on(scenario, await _said(scenario), MESSAGE_DELETE, sender_id="fixture",
                     ts=_THEN)


async def _registered(scenario: Any, kind: str) -> str:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id="other", unit=UNIT, kind=kind))
    return "other" if kind == "item" else await _cites(scenario, "other")


async def _recognised(scenario: Any) -> str:
    return await _cites(scenario, await claim(
        scenario, "seen", part="sighting", at=ago(hours=6), identities=[B]))


@pytest.mark.parametrize("source", [
    _post, _reaction, _removal, lambda s: _registered(s, "item"),
    lambda s: _registered(s, "aggregate"), lambda s: _registered(s, "entity")])
async def test_what_came_from_a_kind_that_is_not_followed_is_not_told(door, scenario, source):
    """Though it stands, and there is a message beside it that stands too."""
    key = await _revised(scenario)
    assert await _before(door, key) is not None
    await _cites(scenario, f"{key}:was", await source(scenario))
    assert await _before(door, key) is None


@pytest.mark.parametrize("under", [
    _recognised, lambda s: claim(s, "bare", at=ago(hours=6)),
    lambda s: claim(s, "bare", at=ago(hours=6), state="superseded")])
async def test_a_belief_that_names_no_source_or_a_face_ends_the_way(door, scenario, under):
    key = await _revised(scenario)
    assert await _before(door, key) is not None
    await edge(scenario, f"{key}:was", await under(scenario), "draws_on")
    assert await _before(door, key) is None


async def test_a_version_that_names_no_source_is_not_told_though_the_one_before_it_does(
    door, scenario,
):
    await _cites(scenario, await claim(scenario, "first", at=ago(hours=7), state="superseded"))
    last = await claim(scenario, "last", at=ago(hours=1), replaces=await claim(
        scenario, "middle", at=ago(hours=5), state="superseded", replaces="first"))
    assert await _before(door, last) is None
    await _cites(scenario, "middle")
    assert await _before(door, last) is not None


_SENT = "a" * 64


async def _lost(scenario: Any) -> None:
    """What was sent in one message is taken back, and so wherever else it was sent."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=UNIT, key_kind="media_objects", key_value=_SENT))


@pytest.mark.parametrize("way", ["in a message", "a picture", "a picture a message carries"])
async def test_what_was_sent_twice_and_taken_back_once_is_told_no_more(door, scenario, way):
    key = await _revised(scenario)
    said = await _said(scenario, media_json=json.dumps(
        [{"sha256": _SENT, "media_type": "audio/ogg"}]) if way == "in a message" else None)
    picture = None if way == "in a message" else await _on(
        scenario, said, MEDIA_ITEM, sha256=_SENT, media_type="image/png")
    if way == "a picture a message carries":
        await edge(scenario, said, picture, "carries")
    await _cites(scenario, f"{key}:was", picture if way == "a picture" else said)
    assert await _before(door, key) is not None
    await _lost(scenario)
    assert await _before(door, key) is None


async def test_noras_own_message_is_edited_while_she_writes_it(door, scenario):
    key = await _revised(scenario)
    await edge(scenario, f"{key}:was", await _said(scenario, is_nora=1), "cites")
    await _edited(scenario, "said")
    assert await _before(door, key) is not None


async def test_what_cannot_be_followed_to_its_end_is_not_told(door, scenario, monkeypatch):
    key = await _revised(scenario)
    await edge(scenario, f"{key}:was", await _said(scenario), "cites")
    monkeypatch.setattr(query_engine_standing, "MOST", 1)
    query_engine_standing._standing.cache_clear()
    try:
        assert await _before(door, key) is None
    finally:
        query_engine_standing._standing.cache_clear()


async def test_where_it_cannot_be_asked_what_changed_the_words_are_not_there(
    door, scenario, monkeypatch,
):
    async def fails(*_: Any) -> Any:
        raise TimeoutError

    key = await _revised(scenario)
    monkeypatch.setattr(query_engine_member, "standing_ids", fails)
    _, body = await door.get(ids=key)
    assert (body["outcome"], body["payload"]) == ("unavailable", None)


@pytest.mark.parametrize("field", ["text", "title", "summary"])
async def test_no_part_of_what_it_said_before_goes_out_unscreened(door, scenario, field):
    point = "12.3456, 78.9012"
    words = {"content": {"text": f"At {point}"}} if field == "text" else {field: f"At {point}"}
    key = await _revised(scenario, **words)
    assert "12.34" not in await door.bytes_of(ids=key)
    assert (await _before(door, key))["written_at"] == _iso(ago(hours=5))


async def test_what_was_asked_to_be_forgotten_takes_its_revision_along(door, scenario):
    key = await _revised(scenario)
    await forget(scenario, f"{key}:was")
    _, body = await door.get(ids=key)
    assert (body["outcome"], body["payload"]) == ("nothing_found", None)
