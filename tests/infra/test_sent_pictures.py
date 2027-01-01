"""The pictures and videos beside the messages of a thread and of the graph, through the public door
on real Postgres: shown to whoever may see the message, and to anybody else not even hinted at."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages
from nora.app.api import build_public_door
from nora.domain.authentication import PersonSession
from nora.domain.lineage import PORTAL
from nora.infra.sql.cognitive_graph_schema import EDGE
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.schema_gallery import SMALL_COPY
from nora.media import media_blob_route
from nora.media import wire as media_wire
from nora.memory.adapters import api, query_engine_member
from nora.memory.adapters.holdings_api import holdings_route
from nora.memory.adapters.threads_api import threads_route
from nora.memory.domain.threads import thread_address
from nora.obs.metrics import Metrics
from nora.testing.blobs import FakeBlobStore
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.gallery_world import still
from tests.infra.test_graph_holdings import NOW, TOKENS, ago, claim, edge, forget, intention
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import media, message, touch
from tests.infra.test_graph_holdings_told import talk
from tests.infra.test_graph_threads import DM_A, A, B, _Bindings, _Graph, _label, _screen
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT

WALK = "intention:walk"


class World:
    """The threads world, where only B views the other room, with bytes behind its pictures."""

    def __init__(self, scenario: Any, limit: float = 60) -> None:
        self.scenario, self.blobs = scenario, FakeBlobStore()
        self.graph = _Graph(scenario, seconds=limit)
        self.fails, self.waits, self.limit = False, 0.0, limit
        self.reads: Any = None
        self.http: Any = None

    async def opened(self, client: Any) -> World:
        async def nobody(_people: Any) -> dict[str, Any]:
            return {}

        async def lines(viewer: str, rows: Any) -> dict[int, tuple[str, ...]]:
            """A is shown each line of their own direct room but one that says "gone"."""
            async with self.scenario.engine.connect() as conn:
                held = await conn.execute(sa.select(MESSAGES.c.id).where(
                    MESSAGES.c.id.in_(rows), MESSAGES.c.direct_owner == viewer,
                    ~MESSAGES.c.body.contains("gone")))
                return {row.id: ("line-key",) for row in held}

        self.reads = reads = media_wire.gallery(
            self.scenario.engine, posts=None, screen=_screen(), blobs=self.blobs,
            social_off=None, names_person=None, references=None, finder=None, told=None,
            rooms=media_wire.room_authority(
                clearances=OwnPages(self.graph.access, LineagePolicy.from_policy(
                    replace(self.scenario.policy, _primary=UNIT), access=self.graph.access)),
                people=nobody, line_keys=lines,
                primary_room=lambda platform, room: room, room_label=_label)).reads

        async def pictures(viewer: str, asked: Any) -> Any:
            if self.fails:
                raise OSError("away")
            await asyncio.sleep(self.waits)
            return await reads.sent_with(viewer, asked)

        sessions = FakeSessionAuthority()
        for person, token in TOKENS.items():
            sessions.mint(token, PersonSession(
                session_id=f"sess-{person}", external_id=person, authenticated_at=NOW,
                expires_at=NOW + timedelta(days=1), methods=("code",)))
        shared: dict[str, Any] = {
            "graph": self.graph.engine, "bindings": _Bindings(), "viewer_access": self.graph.ask,
            "screen": _screen(), "room_label": _label, "read_timeout": self.limit,
            "pictures": pictures}
        self.http = await client(build_public_door(
            routes=(threads_route(**shared), holdings_route(**shared)),
            blobs=(media_blob_route(reads),), metrics=Metrics(), bindings=self.graph.bindings,
            sessions=sessions))
        return self

    async def sent(self, name: str, *, room: str = ROOM, minutes: int = 9, words: str = "",
                   kind: str = "image/jpeg", copied: bool = True, raw: str = "{}",
                   label: str = "") -> str:
        """A message with one picture and the picture's row, as ingest records both."""
        data = still(colour=(minutes * 9 % 256, len(self.blobs.blobs) * 40 % 256, 200))
        sha = await self.blobs.put(data=data)
        label = label or ("video" if kind.startswith("video") else "image")
        key = f"item:{name:0<64}".replace("-", "0")
        native = await message(
            self.scenario, key, f"{words} [{label} {sha[:6]}]".strip(), room=room,
            at=ago(minutes=minutes), raw_json=raw, media_json=json.dumps(
                [{"sha256": sha, "media_type": kind, "size": len(data)}]),
            **({"direct_owner": A} if room == DM_A else {}))
        if room == DM_A:  # The one private chat a unit holds is the one on her own surface.
            async with self.scenario.engine.begin() as conn:
                await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == native).values(
                    platform=PORTAL, origin_room=f"{PORTAL}:{A}"))
        await media(self.scenario, sha, native, room=room, at=ago(minutes=minutes))
        if copied:
            small = await self.blobs.put(data=still(30, 20, colour=(minutes, 1, 2), kind="WEBP"))
            async with self.scenario.engine.begin() as conn:
                await conn.execute(sa.insert(SMALL_COPY).values(
                    original_sha256=sha, state="kept", small_sha256=small, width=30, height=20,
                    original_width=90, original_height=60,
                    seconds=12.5 if label == "video" else None))
        return key

    async def handle_of(self, key: str) -> str:
        async with self.scenario.engine.connect() as conn:
            held = await conn.scalar(sa.select(MESSAGES.c.media_json).where(
                MESSAGES.c.graph_id == key))
        return str(json.loads(held)[0]["sha256"][:6])

    async def resting_on(self, *bases: str) -> None:
        await intention(self.scenario, WALK, at=ago(minutes=5))
        for basis in bases:
            await edge(self.scenario, WALK, basis, "rests_on")

    async def get(self, path: str, viewer: str = A) -> Any:
        response = await self.http.get(
            path, headers={"Authorization": f"Bearer {TOKENS[viewer]}"})
        return await response.json()

    async def thread(self, viewer: str = A) -> Any:
        return await self.get(f"/v1/graph/threads/{thread_address(UNIT, WALK)}", viewer)

    async def listed(self, viewer: str = A) -> Any:
        body = await self.get(f"/v1/graph/threads?{urlencode({'unit': UNIT})}", viewer)
        (item,) = body["payload"]["items"]
        return item

    async def words_of(self, key: str, viewer: str = A) -> Any:
        body = await self.get(
            f"/v1/graph/holdings?{urlencode({'unit': UNIT, 'ids': key})}", viewer)
        return body["payload"]["items"][0]["attached"] if body["payload"] else None

    async def status_of(self, key: str, viewer: str) -> int:
        response = await self.http.get(f"/v1/files/blobs/{key}", headers={
            "Authorization": f"Bearer {TOKENS[viewer]}"})
        return int(response.status)


@pytest.fixture
async def world(
    scenario: Any, aiohttp_client: Any, monkeypatch: pytest.MonkeyPatch,
) -> World:
    # The pictures have a limit of their own beside the read's: these tests ask what is told,
    # not how busy the machine is.
    monkeypatch.setattr(api, "DEFAULT_READ_TIMEOUT_SECONDS", 60)
    return await World(scenario).opened(aiohttp_client)


def pictures(thread: Any) -> list[Any]:
    return [one["picture"] for row in thread["payload"]["rests_on"] for one in row["attached"]]


async def test_a_picture_and_a_film_stand_beside_the_words_they_came_with(world: World) -> None:
    dog = await world.sent("d0", words="look at her")
    film = await world.sent("f1", kind="video/mp4", minutes=8)
    await world.resting_on(dog, film)
    of_film, of_dog = pictures(await world.thread())
    assert (of_dog["kind"], of_dog["width"], of_dog["height"]) == ("picture", 90, 60)
    assert (of_film["kind"], of_film["seconds"]) == ("video", 12.5)
    assert (of_dog["small"]["width"], of_dog["small"]["height"]) == (30, 20)
    assert await world.status_of(of_dog["small"]["key"], A) == 200
    assert (await world.words_of(dog))[0]["picture"] == of_dog
    # A list shows the newest alone.
    assert (await world.listed())["picture"] == of_film


async def test_who_is_in_one_of_two_rooms_learns_nothing_of_the_others_picture(
    world: World,
) -> None:
    ours, theirs = await world.sent("a0"), await world.sent("b0", room=OTHER_ROOM, minutes=3)
    await world.resting_on(ours, theirs)
    both = pictures(await world.thread(B))
    assert len(both) == 2 and (await world.listed(B))["picture"] == both[0]
    hidden = both[0]
    seen = await world.thread(A)
    assert pictures(seen) == [both[1]] and seen["from"]["complete"] is True
    listed = await world.listed(A)
    assert listed["picture"] == both[1]
    for told in (seen, listed, await world.words_of(ours)):
        assert hidden["id"] not in json.dumps(told)
        assert hidden["small"]["key"] not in json.dumps(told)
    assert await world.words_of(theirs, A) is None
    assert [await world.status_of(hidden["small"]["key"], who) for who in (B, A)] == [200, 404]


async def test_a_list_finds_the_picture_in_a_stretch_of_talk(world: World) -> None:
    dog = await world.sent("d0")
    await world.resting_on(await talk(world.scenario, "aggregate:talk", dog))
    assert (await world.listed())["picture"]["kind"] == "picture"


@pytest.mark.parametrize("why", ["vanishes", "removed", "forgotten", "direct", "expired"])
async def test_what_is_not_shown_in_the_gallery_is_not_shown_here(world: World, why: str) -> None:
    raw = json.dumps({"envelope": {"dataMessage": {"expiresInSeconds": 60}}})
    key = await world.sent("d0", words="look", room=DM_A if why == "direct" else ROOM,
                           raw=raw if why == "vanishes" else "{}")
    if why == "removed":
        async with world.scenario.engine.connect() as conn:
            native = await conn.scalar(sa.text("SELECT id FROM messages WHERE graph_id = :k"),
                                       {"k": key})
        await touch(world.scenario, "message_delete", "item:gone", native)
    elif why == "forgotten":
        await forget(world.scenario, key)
    elif why == "expired":
        async with world.scenario.engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE messages SET media_json = NULL WHERE graph_id = :k"), {"k": key})
    await world.resting_on(key)
    thread = await world.thread()
    assert [one for one in pictures(thread) if one] == []
    assert (await world.listed())["picture"] is None
    assert all(one["picture"] is None for one in await world.words_of(key) or ())


async def test_words_are_told_while_pictures_cannot_be_and_it_says_so(world: World) -> None:
    await world.resting_on(await world.sent("d0", words="look at her"))
    world.fails = True
    thread = await world.thread()
    (row,) = thread["payload"]["rests_on"]
    assert (row["text"], row["attached"][0]["picture"]) == ("look at her", None)
    assert thread["from"]["complete"] is False


async def test_a_picture_without_a_small_copy_is_still_named(world: World) -> None:
    await world.resting_on(await world.sent("d0", copied=False))
    (one,) = pictures(await world.thread())
    assert one["small"] is None and one["id"]


async def test_the_gallery_alone_withholds_what_it_is_asked_for_by_name(world: World) -> None:
    """Asked for a message its viewer may not see, whatever memory thought of it."""
    theirs = await world.sent("b0", room=OTHER_ROOM)
    own = await world.sent("c0", room=DM_A, minutes=8)
    gone = await world.sent("d0", room=DM_A, minutes=7, words="gone")
    asked = {(key, await world.handle_of(key)) for key in (theirs, own, gone)}
    assert {key for key, _ in await world.reads.sent_with(A, asked)} == {own}
    assert {key for key, _ in await world.reads.sent_with(B, asked)} == {theirs}


async def test_a_list_leaves_a_direct_rooms_picture_out_as_the_thread_does(world: World) -> None:
    shared = await world.sent("a0")
    await world.resting_on(shared, await world.sent("c0", room=DM_A, minutes=2))
    assert len(pictures(await world.thread())) == 1
    assert (await world.listed())["picture"] == pictures(await world.thread())[0]


async def test_a_list_goes_on_to_the_newest_that_is_shown(world: World) -> None:
    raw = json.dumps({"envelope": {"dataMessage": {"expiresInSeconds": 60}}})
    seen = await world.sent("a0")
    await world.resting_on(seen, await world.sent("b0", minutes=3, raw=raw),
                           await world.sent("c0", minutes=2, room=OTHER_ROOM))
    (shown,) = [one for one in pictures(await world.thread()) if one]
    assert (await world.listed())["picture"] == shown


async def test_a_long_talk_hides_no_other_threads_newest_picture(world: World) -> None:
    busy = [f"item:busy-{n}" for n in range(230)]
    for n, key in enumerate(busy):
        await message(world.scenario, key, "words", at=ago(minutes=400 + n))
    await talk(world.scenario, "aggregate:busy", *busy)
    await intention(world.scenario, "intention:busy", at=ago(minutes=5))
    await edge(world.scenario, "intention:busy", "aggregate:busy", "rests_on")
    talks = [await talk(world.scenario, f"aggregate:t{n}", await world.sent(
        f"a{n}", minutes=30 - n)) for n in range(3)]
    await world.resting_on(*talks)
    body = await world.get(f"/v1/graph/threads?{urlencode({'unit': UNIT})}")
    told = {item["anchor"]: item["picture"] for item in body["payload"]["items"]}
    assert told["intention:busy"] is None
    assert told[WALK] == pictures(await world.thread())[0]


@pytest.mark.parametrize("fault", ["1/0", "pg_sleep(600)"])
async def test_a_picture_that_cannot_be_looked_up_costs_a_list_no_words(
    scenario: Any, aiohttp_client: Any, monkeypatch: pytest.MonkeyPatch, fault: str,
) -> None:
    world = await World(scenario, limit=1.5).opened(aiohttp_client)
    await world.resting_on(await world.sent("d0"))

    def broken(*_: Any) -> Any:
        return sa.select(sa.cast(sa.text(fault), sa.Text)).order_by(sa.text("1"))

    monkeypatch.setattr(query_engine_member, "newest_media", broken)
    body = await world.get(f"/v1/graph/threads?{urlencode({'unit': UNIT})}")
    (item,) = body["payload"]["items"]
    assert item["text"] and item["picture"] is None and body["payload"]["complete"] is False


async def test_words_do_not_wait_for_a_slow_gallery(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api, "DEFAULT_READ_TIMEOUT_SECONDS", 0.1)
    await world.resting_on(await world.sent("d0", words="look at her"))
    world.waits = 30
    thread = await asyncio.wait_for(world.thread(), 20)
    assert thread["payload"]["rests_on"][0]["text"] == "look at her"
    assert thread["from"]["complete"] is False


async def test_a_list_shows_no_picture_that_only_a_belief_cites(world: World) -> None:
    """The thread's page shows the belief and not what it rests on; nor is a direct room's shown."""
    await claim(world.scenario, "claim:fact", part="fact", identities=[A])
    for key in (await world.sent("a0"), await world.sent("c0", room=DM_A, minutes=3)):
        await edge(world.scenario, "claim:fact", key, "cites")
    await world.resting_on("claim:fact")
    assert (await world.listed())["picture"] is None


async def test_neither_stickers_nor_covers_take_a_pictures_place(world: World) -> None:
    keys = [await world.sent("a0", minutes=30)]
    keys += [await world.sent(f"b{n}", minutes=20 - n, label="sticker") for n in range(8)]
    keys += [await world.sent(f"c{n}", minutes=10 - n) for n in range(8)]
    async with world.scenario.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE media_item SET role = 'cover' WHERE message_id IN "
            "(SELECT id FROM messages WHERE graph_id LIKE 'item:c%')"))
        await conn.execute(sa.text(
            "UPDATE messages SET media_json = jsonb_set(media_json::jsonb, '{0,role}', "
            "'\"cover\"')::text WHERE graph_id LIKE 'item:c%'"))
    await world.resting_on(await talk(world.scenario, "aggregate:talk", *keys))
    assert (await world.listed())["picture"] is not None


async def test_a_line_that_was_forgotten_leads_to_no_picture(world: World) -> None:
    await world.resting_on(await talk(world.scenario, "aggregate:talk", await world.sent("a0")))
    assert (await world.listed())["picture"] is not None
    async with world.scenario.engine.connect() as conn:
        line = await conn.scalar(sa.select(EDGE.c.id).where(EDGE.c.src_id == "aggregate:talk"))
    await forget(world.scenario, line)
    assert (await world.listed())["picture"] is None
