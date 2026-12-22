"""The work a group's music sets going, over a real database: what plays now and next is fetched
from recorded work by whichever process claims it, once; a song that can never be had is passed
over; a related song follows when nobody added one; a sound is let go once it is played; and a
change notifies the unit's members, a report only when a quiet device is heard again."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import uuid4

import asyncpg  # type: ignore[import-untyped]  # asyncpg ships no type stubs
import sqlalchemy as sa

from nora.domain.changes import CHANGES_CHANNEL
from nora.infra.sql.changes import listen_dsn
from nora.infra.sql.schema import STICKER_INDEX
from nora.infra.sql.schema_group_music import MUSIC_LISTS, MUSIC_SONGS, MUSIC_WORK
from nora.music.app.fetching import MOST_ATTEMPTS
from nora.testing import FakeBlobStore
from tests.integration.music.conftest import UNIT, World, as_, op, track


async def _add(client: Any, count: int, person: str = "mei") -> list[dict[str, Any]]:
    got = await client.post("/v1/music/queries", headers=as_(person),
                            json={"collection": "songs", "unit": UNIT, "words": "low tide"})
    songs: list[dict[str, Any]] = (await got.json())["payload"]["items"]
    for song in songs[:count]:
        await client.post("/v1/music/operations", headers=as_(person),
                          json=op("add", song=song["id"]))
    return songs


async def _list(client: Any) -> dict[str, Any]:
    got = await client.get(f"/v1/music/lists?unit={UNIT}", headers=as_("mei"))
    listed: dict[str, Any] = (await got.json())["payload"]["items"][0]
    return listed


async def _drain(world: World) -> None:
    fetching = world.fetching()
    while await fetching.once():
        pass


async def _sql(world: World, statement: Any) -> Any:
    engine = world.store()._engine
    async with engine.begin() as conn:
        return (await conn.execute(statement)).all()


async def test_what_plays_now_and_next_is_fetched_by_a_fetching_that_started_later(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    await _add(client, 3)
    assert world.maker.made == []
    await _drain(world)
    assert world.maker.made == [track(1).locator, track(2).locator]


async def test_fetchings_that_ask_at_once_each_do_a_different_piece(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    await _add(client, 2)
    did = await asyncio.gather(*(world.fetching(f"f{n}").once() for n in range(3)))
    assert sorted(did) == [False, True, True]
    assert sorted(world.maker.made) == [track(1).locator, track(2).locator]


async def test_a_claim_whose_owner_died_is_taken_up_after_it_expires(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    await _add(client, 2)
    dead = world.store()
    assert None not in (await dead.claim("gone", 600.0), await dead.claim("gone", 600.0))
    assert not await world.fetching().once()
    await _sql(world, sa.update(MUSIC_WORK).values(expires=sa.func.now() - sa.text(
        "interval '1 second'")).returning(MUSIC_WORK.c.kind))
    await _drain(world)
    assert sorted(world.maker.made) == [track(1).locator, track(2).locator]


async def test_a_song_that_can_never_be_had_is_marked_and_passed_over(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.maker.never.add(track(1).locator)
    songs = await _add(client, 2)
    await _drain(world)
    listed = await _list(client)
    assert (listed["now"]["song"]["song"], listed["next"]) == (songs[1]["id"], [])
    [(unplayable, played_at)] = await _sql(world, sa.select(
        MUSIC_SONGS.c.unplayable, MUSIC_SONGS.c.played_at).where(
        MUSIC_SONGS.c.locator == track(1).locator))
    assert (unplayable, played_at) == (True, None)
    passed = await client.get(f"/v1/music/blobs/{songs[0]['id']}", headers=as_("mei"))
    assert passed.status == 404


async def test_a_source_that_is_away_is_asked_again_and_then_passed_over_but_never_marked(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.maker.away = True
    songs = await _add(client, 1)
    tries = 0
    while await world.fetching().once():
        tries += world.maker.made.count(track(1).locator) > tries
        assert (await _list(client))["now"] is not None or tries == MOST_ATTEMPTS
        await _sql(world, sa.update(MUSIC_WORK).values(not_before=sa.func.now()).returning(
            MUSIC_WORK.c.kind))
    assert (tries, (await _list(client))["now"]) == (MOST_ATTEMPTS, None)
    world.maker.away = False
    await client.post("/v1/music/operations", headers=as_("mei"),
                      json=op("add", song=songs[0]["id"]))
    await _drain(world)
    got = await client.get(f"/v1/music/blobs/{songs[0]['id']}", headers=as_("mei"))
    assert got.status == 200


async def test_a_song_like_the_last_follows_when_nobody_added_what_comes_next(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.source.like_these = [track(1), track(9)]
    await _add(client, 1)
    await _drain(world)
    listed = await _list(client)
    [picked] = listed["next"]
    assert (picked["title"], picked["added_by"]) == ("Song 9", None)
    assert world.maker.made == [track(1).locator, track(9).locator]


async def test_a_sound_is_let_go_once_it_was_played_and_is_on_no_list(
    aiohttp_client: Any, world: World,
) -> None:
    now = [0.0]
    world.blobs = FakeBlobStore(clock=lambda: now[0])
    client = await aiohttp_client(world.door())
    await _add(client, 2)
    await _drain(world)
    assert len(world.blobs.blobs) == 2
    entry = (await _list(client))["now"]["song"]["id"]
    await client.post("/v1/music/operations", headers=as_("theo"),
                      json=op("go_past", entry=entry))
    now[0] = 3600.0
    await _drain(world)
    assert list(world.blobs.blobs.values()) == [b"sound of " + track(2).locator.encode()]


async def test_a_sound_whose_bytes_something_else_of_noras_holds_is_not_deleted(
    aiohttp_client: Any, world: World,
) -> None:
    now = [0.0]
    world.blobs = FakeBlobStore(clock=lambda: now[0])
    client = await aiohttp_client(world.door())
    await _add(client, 2)
    await _drain(world)
    [shared] = [k for k, v in world.blobs.blobs.items() if track(1).locator.encode() in v]
    # Somebody sent the same file in a chat: the store keeps one copy for both.
    await _sql(world, sa.insert(STICKER_INDEX).values(
        {"platform": "signal", "fetch_token": "t", "sha256": shared},
    ).returning(STICKER_INDEX.c.sha256))
    entry = (await _list(client))["now"]["song"]["id"]
    await client.post("/v1/music/operations", headers=as_("theo"),
                      json=op("go_past", entry=entry))
    now[0] = 3600.0
    await _drain(world)
    assert shared in world.blobs.blobs


async def test_what_was_only_searched_for_is_forgotten_after_a_day(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.source.found = [track(n) for n in range(1, 5)]
    await _add(client, 2)
    listed = await _list(client)
    await client.post("/v1/music/operations", headers=as_("mei"),
                      json=op("go_past", entry=listed["now"]["song"]["id"]))
    await _sql(world, sa.update(MUSIC_SONGS).values(
        found_at=sa.func.now() - sa.text("interval '25 hours'")).returning(MUSIC_SONGS.c.id))
    world.source.found = [track(9)]
    await _add(client, 0)
    kept = {row.locator for row in await _sql(world, sa.select(MUSIC_SONGS.c.locator))}
    # Played, on the list, and found just now; the two nobody added are gone.
    assert kept == {track(1).locator, track(2).locator, track(9).locator}


async def test_a_change_tells_the_unit_and_a_report_only_a_quiet_device_heard_again(
    aiohttp_client: Any, world: World,
) -> None:
    heard: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    listener = await asyncpg.connect(listen_dsn(world.url))
    await listener.add_listener(CHANGES_CHANNEL, lambda *a: heard.put_nowait(json.loads(a[3])))
    try:
        client = await aiohttp_client(world.door())
        await _add(client, 2)
        assert (await asyncio.wait_for(heard.get(), 5)) == {
            "contract": "music", "collections": ["lists"], "scope": [UNIT]}
        while not heard.empty():
            heard.get_nowait()
        playing = op("play_on", device="phone-1")
        await client.post("/v1/music/operations", headers=as_("mei"), json=playing)
        await asyncio.wait_for(heard.get(), 5)
        report = op("report", playing=playing["id"], number=1, at=2.0)
        await client.post("/v1/music/operations", headers=as_("mei"), json=report)
        await client.post("/v1/music/operations", headers=as_("mei"), json=op("pause"))
        paused = await asyncio.wait_for(heard.get(), 5)
        assert heard.empty() and paused["collections"] == ["lists"]
        await client.post("/v1/music/operations", headers=as_("mei"), json=op("resume"))
        await asyncio.wait_for(heard.get(), 5)
        await _sql(world, sa.update(MUSIC_LISTS).values(
            heard=sa.func.now() - sa.text("interval '1 minute'"),
            as_of=sa.func.now() - sa.text("interval '1 minute'")).returning(MUSIC_LISTS.c.unit))
        again = op("report", playing=playing["id"], number=2, at=4.0, id=str(uuid4()))
        await client.post("/v1/music/operations", headers=as_("mei"), json=again)
        assert (await asyncio.wait_for(heard.get(), 5))["scope"] == [UNIT]
    finally:
        await listener.close()
