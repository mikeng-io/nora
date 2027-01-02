"""Who is named in the gallery on real Postgres: only a live sighting of somebody who may be named
now, gone from the next read with what ends it, and who is told when recognition is turned off."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from copy import copy
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app import api
from nora.app.composition_recognition import recognition_erasers
from nora.domain.api import Caller, CallerKind
from nora.domain.changes import Change, ChangeFeed, SharedAudience, media_changed, media_lost
from nora.domain.managed import PersonLifecycle
from nora.infra.sql.changes import ChangeListener, publish
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import listen_dsn
from nora.infra.sql.item_retention import hide_message_in, tombstone_items
from nora.infra.sql.schema import MESSAGES, SOCIAL_ITEM
from nora.memory import HoldingChangeAudience, posts_view, wire
from nora.memory.adapters import query_engine_member
from nora.memory.domain.query_engine import GraphReadResult
from tests.builders import HONG_KONG
from tests.infra.gallery_world import (
    FAMILY,
    FRIENDS,
    GalleryWorld,
    gallery_world,
    names,
    scopes,
    told,
)
from tests.infra.recognition_world import MEMBERS, policy_of, refuse


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


async def _off(world: GalleryWorld, person: str = "bea") -> None:
    await world.world.choices.turn_off((person,), set_by=person, erasers=recognition_erasers())


async def _off_with_the_sighting_left(world: GalleryWorld) -> None:
    await world.world.choices.turn_off(("bea",), set_by="bea", erasers=())


async def _left(world: GalleryWorld) -> None:
    rest = {unit: [p for p in people if p != "bea"] for unit, people in MEMBERS.items()}
    world.world.access = type(world.world.access)(
        file_persons=world.world.persons, file_policy=policy_of(rest))


async def _disputed(world: GalleryWorld) -> None:
    await wire.memory_intake(world.engine, zone=HONG_KONG).dispute(
        unit=FRIENDS, author="bea", claim_id=await world.sighting(),
        at=await world.world.clock())


async def _sighting_forgotten(world: GalleryWorld) -> None:
    await wire.memory_intake(world.engine, zone=HONG_KONG).forget(
        unit=FRIENDS, author="bea", targets=(await world.sighting(),),
        at=await world.world.clock())


async def _suspended(world: GalleryWorld) -> None:
    world.bindings.people["bea"] = replace(
        world.bindings.people["bea"], lifecycle=PersonLifecycle.SUSPENDED)


async def _recognition_stopped(world: GalleryWorld) -> None:
    world.recognition = False
    await world.door()


@pytest.mark.parametrize("end", [
    _off, _off_with_the_sighting_left, _left, _disputed, _sighting_forgotten, _suspended,
    _recognition_stopped,
])
async def test_a_name_is_gone_from_the_next_read_and_the_picture_stays(
    world: GalleryWorld, end: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    # Who posted it is still told, so they are known to the page when their name must not be.
    await world.post("dinner", "bea", shows=["bea"])
    [item] = await world.items()
    assert names(item) == ["Name of bea"]
    assert names((await world.one(item["id"]))["payload"]) == ["Name of bea"]
    assert await world.items(person="bea") == [item]
    nobody = told(await world.list(person="cy"))
    await end(world)
    assert [(i["id"], names(i)) for i in await world.items()] == [(item["id"], [])]
    assert names((await world.one(item["id"]))["payload"]) == []
    assert told(await world.list(person="bea")) == nobody, "like somebody who is in no picture"


async def test_filtering_by_somebody_who_is_off_or_unknown_answers_alike_whatever_the_page(
    world: GalleryWorld,
) -> None:
    for n in range(3):
        await world.post(f"post-{n}", shows=["bea"])
    assert (await world.list(person="bea", limit=1))["payload"]["next_cursor"]
    nobody = told(await world.list(person="cy", limit=1))
    await _off_with_the_sighting_left(world)
    for person in ("bea", "nobody-known", "dee"):
        assert told(await world.list(person=person, limit=1)) == nobody


async def test_the_person_filter_pages_over_only_their_pictures(world: GalleryWorld) -> None:
    for n in range(4):
        await world.post(f"post-{n}", ago=n + 1, shows=["bea"] if n % 2 else ["cy"])
    every = await world.items()
    first = (await world.list(person="bea", limit=1))["payload"]
    second = (await world.list(person="bea", limit=1, cursor=first["next_cursor"]))["payload"]
    assert [*first["items"], *second["items"]] == [every[1], every[3]]
    assert second["next_cursor"] is None


async def test_the_person_filter_does_not_count_a_name_that_may_not_be_told(
    world: GalleryWorld,
) -> None:
    for n in range(3):
        await world.post(f"post-{n}", shows=["bea"])
    nobody = told(await world.list(person="ada", limit=1))
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE claim SET exposure = 'location' WHERE part = 'sighting'"))
    assert [names(item) for item in await world.items()] == [[], [], []]
    assert told(await world.list(person="bea", limit=1)) == nobody


async def test_a_name_is_told_in_the_unit_that_recognised_it_only(world: GalleryWorld) -> None:
    await world.post("shared", "ada", shows=["ada"], unit=FAMILY)
    assert [names(i) for i in await world.items("ada", FAMILY)] == [["Name of ada"]]
    assert [names(i) for i in await world.items("ada", FRIENDS)] == [[]]


async def test_a_person_nobody_can_answer_for_is_not_named_and_the_page_says_so(
    world: GalleryWorld,
) -> None:
    await world.post("dinner", shows=["bea", "cy"])
    known = world.world.references

    class _Unreadable:
        async def standings(self, unit: str, people: Any) -> Any:
            found = await known.standings(unit, people)
            return {p: replace(s, standing="unreadable") if p == "bea" else s
                    for p, s in found.items()}

    world._standings = _Unreadable().standings
    await world.door()
    page = (await world.list())["payload"]
    assert [names(i) for i in page["items"]] == [["Name of cy"]]
    assert page["complete"] is False
    assert (await world.list(person="bea"))["outcome"] == "unavailable"


def _registry_loses(*people: str) -> Callable[[GalleryWorld], None]:
    def _lose(world: GalleryWorld) -> None:
        for person in people:
            del world.bindings.social[person]
    return _lose


def _bindings_down(world: GalleryWorld) -> None:
    def _but_the_caller(asks: Any) -> Any:
        async def _ask(person_id: str) -> Any:
            if person_id == "cy":  # Who is calling is asked first, by the door.
                return await asks(person_id)
            raise ConnectionError
        return _ask

    world.bindings.person = _but_the_caller(world.bindings.person)
    world.bindings.canonical_person = _but_the_caller(world.bindings.canonical_person)


def _names_down(world: GalleryWorld) -> None:
    """Who may look is known, and what anybody is called is not."""
    async def _down(_: Any) -> Any:
        raise ConnectionError

    world.naming = copy(world.bindings)
    world.naming.standings_of = _down


def _standings_down(world: GalleryWorld) -> None:
    async def _down(unit: str, people: Any) -> Any:
        raise ConnectionError

    world._standings = _down


@pytest.mark.parametrize(("outage", "outcome", "complete"), [
    (lambda world: None, "ok", True), (_registry_loses("ada"), "ok", False),
    (_registry_loses("ada", "bea"), "unavailable", None),
    (_bindings_down, "unavailable", None), (_names_down, "unavailable", None),
    (_standings_down, "unavailable", None),
], ids=["all well", "one poster unread", "every poster unread", "people unread", "names unread",
        "choices unread"])
async def test_no_outage_tells_somebody_who_is_off_from_somebody_in_no_picture(
    world: GalleryWorld, outage: Any, outcome: str, complete: bool | None,
) -> None:
    await world.post("dinner", "bea", shows=["bea"])
    await world.post("lunch", "ada", ago=2)
    await _off_with_the_sighting_left(world)
    outage(world)
    await world.door()
    nobody = await world.list(person="ada")
    assert nobody["outcome"] == outcome
    if complete is not None:
        assert nobody["payload"]["complete"] is complete
    # An id nobody ever had has no name to read, so losing the names alone says nothing of it.
    others = ("bea",) if outage is _names_down else ("bea", "nobody-known")
    for person in others:
        assert told(await world.list(person=person)) == told(nobody)
        assert told(await world.search(words="zebra", person=person)) == told(
            await world.search(words="zebra", person="ada"))


def _sightings_down(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _down(self: Any, posts: Any) -> Any:
        return GraphReadResult("unavailable", cause="generated")

    monkeypatch.setattr(query_engine_member.SqlMemberRead, "sighted", _down)


@pytest.mark.parametrize("outage", [_names_down, _standings_down, None])
async def test_names_that_cannot_be_read_take_no_picture_with_them(
    world: GalleryWorld, monkeypatch: pytest.MonkeyPatch, outage: Any,
) -> None:
    await world.post("dinner", shows=["bea"])
    await world.copies()
    [item] = await world.items()
    assert names(item) == ["Name of bea"]
    if outage is None:
        _sightings_down(monkeypatch)
    else:
        outage(world)
        await world.door()
    page = (await world.list())["payload"]
    assert [(i["id"], names(i)) for i in page["items"]] == [(item["id"], [])]
    assert page["complete"] is False
    detail = await world.one(item["id"])
    assert (detail["outcome"], names(detail["payload"])) == ("ok", [])
    assert (await world.bytes(detail["payload"]["full"]["key"]))[0] == 200
    assert (await world.bytes(item["small"]["key"]))[0] == 200
    asked_for = ("bea",) if outage is None else ("bea", "ada", "dee")
    assert {(await world.list(person=p))["outcome"] for p in asked_for} == {"unavailable"}


async def test_the_bytes_ask_about_nobodys_name(world: GalleryWorld) -> None:
    """Reading them asks the same whether or not somebody is in the picture."""
    await world.post("dinner", shows=["bea"])
    await world.post("nobody", ago=2)
    items = await world.items()
    keys = [(await world.one(item["id"]))["payload"]["full"]["key"] for item in items]
    asked: list[Any] = []
    standings, person = world._standings, world.bindings.person

    async def _standing(unit: str, people: Any) -> Any:
        asked.append(people)
        return await standings(unit, people)

    async def _person(person_id: str) -> Any:
        asked.append(person_id)
        return await person(person_id)

    world._standings, world.bindings.person = _standing, _person
    await world.door()
    seen = []
    for key in keys:
        asked.clear()
        assert (await world.bytes(key))[0] == 200
        seen.append(tuple(map(str, asked)))
    assert seen[0] == seen[1]


# -- who is told ------------------------------------------------------------------------------


class _Heard:
    def __init__(self) -> None:
        self.changes: asyncio.Queue[Change] = asyncio.Queue()

    def received(self, change: Change) -> None:
        self.changes.put_nowait(change)

    def missed(self) -> None:
        raise AssertionError("every notice of the feed can be read")

    def listening(self, on: bool) -> None: ...


@pytest.fixture
async def heard(clean_pg_url: str) -> AsyncIterator[_Heard]:
    receiver = _Heard()
    listener = ChangeListener(listen_dsn(clean_pg_url), receiver, health_interval=5,
                              health_timeout=15, backoff=(0.05,))
    await listener.start()
    yield receiver
    await listener.close()


async def _published(world: GalleryWorld, heard: _Heard) -> list[Change]:
    """What was published of the posts, so of a whole unit; Postgres keeps commit order."""
    marker = media_lost("marker")
    async with world.engine.begin() as conn:
        await publish(conn, marker)
    seen = []
    while (change := await asyncio.wait_for(heard.changes.get(), 15)) != marker:
        seen.append(change)
    return [c for c in seen if c.collections == ("media",) and len(c.scope) == 1]


async def test_turning_off_tells_only_the_units_whose_pictures_showed_the_name(
    world: GalleryWorld, heard: _Heard,
) -> None:
    await world.post("dinner", "bea", shows=["bea"])
    await world.post("home", "ada", shows=["ada"], unit=FAMILY)
    await _published(world, heard)
    await _off(world)
    assert await _published(world, heard) == [media_lost(FRIENDS)]
    await _off(world)
    assert await _published(world, heard) == [], "nothing was left to lose"
    await _off(world, "cy")
    assert await _published(world, heard) == [], "nobody ever saw that name"


async def test_turning_off_works_however_often_somebody_was_named(
    world: GalleryWorld, heard: _Heard,
) -> None:
    await world.post("dinner", "bea", shows=["bea"])
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        for table in ("claim", "edge"):  # Each names them in an item of its own.
            source = "part = 'sighting'" if table == "claim" else (
                "type = 'cites' AND t.src_id IN (SELECT id FROM claim WHERE part = 'sighting')")
            fresh = "'id', t.id || ':' || n" if table == "claim" else (
                "'id', gen_random_uuid(), 'src_id', t.src_id || ':' || n, "
                "'dst_id', t.dst_id || ':' || n")
            await conn.execute(sa.text(
                f"INSERT INTO {table} SELECT (jsonb_populate_record(t, jsonb_build_object("  # noqa: S608
                f"{fresh}))).* FROM {table} t, "
                f"generate_series(1, 20000) n WHERE {source}"))
    await _published(world, heard)
    async with world.engine.begin() as conn:
        # Without the claims' own triggers, whose cost for so many rows is not what this asks.
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        await wire.SightingErasure().erase(conn, ("bea",), unit=None)
    assert await _published(world, heard) == [media_lost(FRIENDS)]
    assert names((await world.items())[0]) == []


async def _message_with(world: GalleryWorld, sha: str) -> int:
    """A line of the unit that carried the same picture; its row id."""
    at = world.world.now
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="line:picture", unit=FRIENDS, kind="item", table_name="messages"))
        return (await conn.execute(sa.insert(MESSAGES).values(
            graph_id="line:picture", unit=FRIENDS, platform="signal",
            conversation_id="room-friends", conversation_type="group",
            origin_room="signal:room-friends", sender_id="line", ts=int(at.timestamp() * 1000),
            occurred_at=at, asserted_at=at, valid_from=at, person_id="cy", identities=["cy"],
            body="look", created_at=at.isoformat(), media_json=json.dumps(
                [{"sha256": sha, "media_type": "image/jpeg"}])).returning(MESSAGES.c.id))
        ).scalar_one()


async def _source_gone(world: GalleryWorld, sha: str) -> None:
    await world.world.store.record_state(network="instagram", item_id="dinner", state="gone")


async def _source_hidden(world: GalleryWorld, sha: str) -> None:
    await world.world.store.record_state(network="instagram", item_id="dinner", state="hidden")


async def _post_forgotten(world: GalleryWorld, sha: str) -> None:
    await wire.memory_intake(world.engine, zone=HONG_KONG).forget(
        unit=FRIENDS, author="bea", targets=(await world.world.graph_id("dinner"),),
        at=await world.world.clock())


async def _bytes_expired(world: GalleryWorld, sha: str) -> None:
    await world.world.store.record_tombstone(
        sha256=sha, reason="hard_limit", deleted_at=await world.world.store.now())


async def _retention(world: GalleryWorld, sha: str) -> None:
    async with world.engine.begin() as conn:
        await tombstone_items(conn, SOCIAL_ITEM, SOCIAL_ITEM.c.item_id == "dinner")


async def _same_picture_hidden(world: GalleryWorld, sha: str) -> None:
    line = await _message_with(world, sha)
    async with world.engine.begin() as conn:
        assert await hide_message_in(conn, line, 1, exchanges=None, on_evidence_revoked=None)


async def _same_picture_forgotten(world: GalleryWorld, sha: str) -> None:
    await _message_with(world, sha)
    await wire.memory_intake(world.engine, zone=HONG_KONG).forget(
        unit=FRIENDS, author="cy", targets=("line:picture",), at=await world.world.clock())


async def _name_disputed(world: GalleryWorld, sha: str) -> None:
    await _disputed(world)


async def _name_forgotten(world: GalleryWorld, sha: str) -> None:
    await _sighting_forgotten(world)


async def _reference_removed(world: GalleryWorld, sha: str) -> None:
    await refuse(world.world.references, "bea", sha)


@pytest.mark.parametrize("end", [
    _source_gone, _source_hidden, _post_forgotten, _bytes_expired, _retention,
    _same_picture_hidden, _same_picture_forgotten, _name_disputed, _name_forgotten,
    _reference_removed,
])
async def test_whatever_takes_a_post_or_a_name_says_so_with_its_write(
    world: GalleryWorld, heard: _Heard, end: Callable[[GalleryWorld, str], Awaitable[None]],
) -> None:
    sha = await world.post("dinner", "bea", shows=["bea"])  # Held in one unit.
    before = await world.items()
    await _published(world, heard)
    await end(world, sha)
    assert set(await _published(world, heard)) == {media_lost(FRIENDS)}
    assert await world.items() != before


async def test_a_change_to_a_post_no_longer_shown_tells_nobody(
    world: GalleryWorld, heard: _Heard,
) -> None:
    sha = await world.post("dinner", "bea", shows=["bea"])
    await _source_gone(world, sha)
    await _published(world, heard)
    for end in (_source_hidden, _name_disputed, _bytes_expired, _post_forgotten):
        await end(world, sha)
    assert await _published(world, heard) == []


async def test_a_new_post_a_name_and_a_reading_are_told_to_the_units_that_show_them(
    world: GalleryWorld, heard: _Heard,
) -> None:
    await world.post("home", "ada")  # Held in two units.
    assert await _published(world, heard) == [media_changed(FAMILY), media_changed(FRIENDS)]
    await world.name("home", "ada", FAMILY)
    assert await _published(world, heard) == [media_changed(FAMILY)]
    await world.world.store.record_perception(
        network="instagram", item_id="home", person="ada", units=(FAMILY,), origin="poll",
        outcome="ok", calls=1, at=world.world.now)
    assert await _published(world, heard) == [media_changed(FAMILY), media_changed(FRIENDS)]


async def test_one_question_about_access_serves_both_feeds(
    world: GalleryWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _scopes(viewer: str, **_: Any) -> Any:
        return await world.ask(viewer)

    async def _no_rooms(viewer: str, **_: Any) -> Any:
        return frozenset()

    monkeypatch.setattr(api, "viewer_scopes", _scopes)
    monkeypatch.setattr(api, "named_viewable_rooms", _no_rooms)
    await HoldingChangeAudience(world.graph, world.ask).reach("cy")
    once, world.asked = world.asked, 0
    nothing: Any = None
    hub = api.live_changes(
        database_url="postgresql+asyncpg://x/y", topology=nothing, authority=nothing,
        thread_graph=lambda access: world.graph).hub
    hub.listening(True)
    caller = Caller(kind=CallerKind.PERSON, person_id="cy", session_id="sess-cy")
    stream = await hub.open(caller, lambda: caller)
    assert stream is not None and world.asked == once
    assert {ChangeFeed.HOLDINGS, ChangeFeed.POSTS} <= set(stream._baseline)
    hub.release(stream)


async def test_turning_off_tells_nobody_when_the_picture_was_no_longer_shown(
    world: GalleryWorld, heard: _Heard,
) -> None:
    await world.post("dinner", "bea", shows=["bea"])
    await world.world.store.record_state(network="instagram", item_id="dinner", state="gone")
    await _published(world, heard)
    await _off(world)
    assert await _published(world, heard) == []


async def test_copies_made_together_are_told_once_to_each_unit_that_shows_them(
    world: GalleryWorld, heard: _Heard,
) -> None:
    for n in range(3):
        await world.post(f"post-{n}", "bea")  # Held in one unit.
    await _published(world, heard)
    await world.copies()
    assert await _published(world, heard) == [media_changed(FRIENDS)]
    await world.copies()
    assert await _published(world, heard) == [], "nothing new was made"
    await world.post("home", "ada")  # Held in two.
    await _published(world, heard)
    await world.copies()
    assert await _published(world, heard) == [media_changed(FAMILY), media_changed(FRIENDS)]


async def test_only_those_who_may_see_the_units_posts_are_told(world: GalleryWorld) -> None:
    audience = SharedAudience(HoldingChangeAudience(world.graph, world.ask), posts_view)
    for viewer, sees in (("cy", True), ("ada", True), ("dee", False), ("eve", False)):
        view = await audience.reach(viewer)
        assert view is not None and view.sees(media_lost(FRIENDS)) is sees
    before = await audience.reach("cy")
    world.scopes["cy"] = scopes()
    after = await audience.reach("cy")
    assert before is not None and after is not None
    assert after.lost_since(before) and not after.gained_since(before)
