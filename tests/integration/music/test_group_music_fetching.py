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
from nora.infra.sql.engine import listen_dsn
from nora.infra.sql.schema import STICKER_INDEX
from nora.infra.sql.schema_group_music import MUSIC_LISTS, MUSIC_SONGS, MUSIC_WORK
from nora.music.app.fetching import MOST_ATTEMPTS
from nora.music.domain.model import Sound
from nora.testing import FakeBlobStore
from tests.integration.music.conftest import UNIT, World, as_, op, track


async def _add(client: Any, count: int, person: str = "mei") -> list[dict[str, Any]]:
    got = await client.post("/v1/music/queries", headers=as_(person),
                            json={"collection": "songs", "unit": UNIT, "words": "low tide"})
    songs: list[dict[str, Any]] = (await got.json())["payload"]["items"]
    for song in songs[:count]:
        await client.post("/v1/music/operations", headers=as_(person),
                          json=op("add", subject=song["id"]))
    return songs


async def _add_one(client: Any, song: str) -> None:
    await client.post("/v1/music/operations", headers=as_("mei"), json=op("add", subject=song))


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


async def _at_once(world: World) -> None:
    """Makes every waiting piece of work due now."""
    await _sql(world, sa.update(MUSIC_WORK).values(not_before=sa.func.now()).returning(
        MUSIC_WORK.c.kind))


async def test_while_the_source_gives_nothing_every_song_waits_for_it(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.maker.away = True
    await _add(client, 3)
    before = await _list(client)
    for _ in range(MOST_ATTEMPTS * 2 + 2):
        await _at_once(world)
        assert await world.fetching().once()
    assert world.maker.made.count(track(1).locator) >= MOST_ATTEMPTS
    assert await _list(client) == before
    world.maker.away = False
    await _at_once(world)
    await _drain(world)
    got = await client.get(f"/v1/music/blobs/{before['now']['song']['song']}", headers=as_("mei"))
    assert got.status == 200


async def test_work_that_keeps_failing_is_tried_ever_less_often(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.maker.away = True
    await _add(client, 1)
    waits = []
    for _ in range(MOST_ATTEMPTS + 6):
        await _at_once(world)
        await _drain(world)
        waits.append((await _sql(world, sa.select(sa.func.max(
            sa.extract("epoch", MUSIC_WORK.c.not_before - sa.func.clock_timestamp()))
        ).where(MUSIC_WORK.c.kind == "sound")))[0][0])
    assert waits[MOST_ATTEMPTS - 1] <= 15 < waits[MOST_ATTEMPTS] < waits[-1] <= 300
    assert waits[-1] > 250
    # Weeks of failing are no error either.
    await _sql(world, sa.update(MUSIC_WORK).values(attempts=5000).returning(MUSIC_WORK.c.kind))
    await _at_once(world)
    await _drain(world)
    [(attempts, owner)] = await _sql(world, sa.select(
        MUSIC_WORK.c.attempts, MUSIC_WORK.c.owner).where(MUSIC_WORK.c.kind == "sound"))
    assert (attempts, owner) == (5001, None)


async def test_an_outage_costs_no_song_though_another_was_made_before_it(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    await _add(client, 3)
    assert await world.fetching().once()
    before = await _list(client)
    world.maker.away = True
    for _ in range(MOST_ATTEMPTS + 3):
        await _at_once(world)
        await _drain(world)
    assert world.maker.made.count(track(2).locator) > MOST_ATTEMPTS
    assert await _list(client) == before


async def _try(world: World, times: int = MOST_ATTEMPTS + 1) -> None:
    for _ in range(times):
        await _at_once(world)
        await _drain(world)


async def _go_past(client: Any) -> None:
    entry = (await _list(client))["now"]["song"]["id"]
    assert (await client.post("/v1/music/operations", headers=as_("mei"),
                              json=op("go_past", subject=entry))).ok


def _songs(listed: dict[str, Any]) -> list[str]:
    return [e["song"] for e in ([listed["now"]["song"]] if listed["now"] else []) + listed["next"]]


async def test_in_an_outage_a_song_that_is_here_goes_first_and_the_other_stays_next(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    songs = await _add(client, 2)
    await _drain(world)
    await _add_one(client, songs[2]["id"])
    world.maker.away = True
    third = (await _list(client))["next"][1]["id"]
    await client.post("/v1/music/operations", headers=as_("mei"),
                      json=op("put_next", subject=third))
    await _go_past(client)
    assert _songs(await _list(client)) == [songs[2]["id"], songs[1]["id"]]
    await _try(world)
    assert _songs(await _list(client)) == [songs[1]["id"], songs[2]["id"]]
    got = await client.get(f"/v1/music/songs?unit={UNIT}", headers=as_("mei"))
    assert [e["id"] for e in (await got.json())["payload"]["items"]] == [songs[0]["id"]]


async def test_what_was_paused_stays_paused_when_the_list_goes_on_without_a_song(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.maker.late = {track(1).locator}
    songs = await _add(client, 3)
    await client.post("/v1/music/operations", headers=as_("mei"), json=op("pause"))
    await _try(world)
    listed = await _list(client)
    assert (listed["now"]["song"]["song"], listed["now"]["paused"]) == (songs[1]["id"], True)
    # The same when one stands aside while the source is away.
    world.maker.away = True
    await _add_one(client, songs[3]["id"])
    fourth = next(e["id"] for e in (await _list(client))["next"] if e["song"] == songs[3]["id"])
    await client.post("/v1/music/operations", headers=as_("mei"),
                      json=op("put_next", subject=fourth))
    await _go_past(client)
    await client.post("/v1/music/operations", headers=as_("mei"), json=op("pause"))
    await _try(world)
    listed = await _list(client)
    assert (listed["now"]["song"]["song"], listed["now"]["paused"]) == (songs[2]["id"], True)


async def test_songs_that_do_not_come_one_after_another_do_not_stop_the_list(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.source.found = [track(n) for n in range(1, 5)]
    world.maker.late = {track(1).locator, track(2).locator}
    songs = await _add(client, 1)
    for song in (songs[0], songs[1], songs[2], songs[3]):
        await _add_one(client, song["id"])
    assert len(_songs(await _list(client))) == 5
    await _try(world, MOST_ATTEMPTS * 2 + 1)
    assert (await _list(client))["now"]["song"]["song"] == songs[2]["id"]
    # The one that still does not come gives way at once from here on.
    await _go_past(client)
    await _drain(world)
    assert (await _list(client))["now"]["song"]["song"] == songs[3]["id"]


async def test_a_next_song_that_does_not_come_though_the_current_one_did_is_gone_past(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.maker.away = True
    songs = await _add(client, 2)
    await _drain(world)
    world.maker.away = False
    world.maker.late = {track(2).locator}
    await _try(world)
    assert _songs(await _list(client)) == [songs[0]["id"]]


async def test_a_song_that_failed_is_tried_at_once_when_its_turn_comes_or_it_is_added_again(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    await _add(client, 1)
    songs = await _add(client, 0)
    await _drain(world)
    world.maker.away = True
    await _add_one(client, songs[1]["id"])
    await _try(world, MOST_ATTEMPTS + 3)
    world.maker.away = False
    await _drain(world)
    assert world.maker.made.count(track(2).locator) == MOST_ATTEMPTS + 3
    await client.post("/v1/music/operations", headers=as_("mei"),
                      json=op("remove", subject=(await _list(client))["next"][0]["id"]))
    assert await _sql(world, sa.select(MUSIC_WORK.c.subject).where(
        MUSIC_WORK.c.kind == "sound")) == []
    world.maker.away = True
    await _add_one(client, songs[1]["id"])
    await _try(world, MOST_ATTEMPTS + 3)
    world.maker.away = False
    await _go_past(client)
    await _drain(world)
    got = await client.get(f"/v1/music/blobs/{songs[1]['id']}", headers=as_("mei"))
    assert got.status == 200


async def test_a_song_that_can_never_be_had_leaves_its_place_before_its_turn(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.maker.never.add(track(2).locator)
    songs = await _add(client, 3)
    await _drain(world)
    listed = await _list(client)
    assert listed["now"]["song"]["song"] == songs[0]["id"]
    assert [e["song"] for e in listed["next"]] == [songs[2]["id"]]


async def test_a_song_that_does_not_come_while_another_does_is_gone_past_and_was_not_played(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    world.maker.late.add(track(1).locator)
    world.source.like_these = [track(1), track(8)]
    songs = await _add(client, 2)
    for _ in range(MOST_ATTEMPTS + 6):
        await _at_once(world)
        await world.fetching().once()
    listed = await _list(client)
    assert listed["now"]["song"]["song"] == songs[1]["id"]
    # It rests: what Nora picks to follow is another, and it is not said to have been played.
    assert [e["title"] for e in listed["next"]] == ["Song 8"]
    got = await client.get(f"/v1/music/songs?unit={UNIT}", headers=as_("mei"))
    assert (await got.json())["payload"]["items"] == []
    # It may still be added, and is had once it comes.
    world.maker.late.clear()
    added = await client.post("/v1/music/operations", headers=as_("mei"),
                              json=op("add", subject=songs[0]["id"]))
    assert (await added.json())["outcome"] == "complete"


async def test_a_claim_takes_one_piece_however_few_the_database_believes_there_are(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    await _sql(world, sa.insert(MUSIC_WORK).values(
        kind="drop", subject="k", not_before=sa.func.now()).returning(MUSIC_WORK.c.kind))
    async with world.store()._engine.connect() as conn:
        await (await conn.execution_options(isolation_level="AUTOCOMMIT")).execute(
            sa.text("ANALYZE music_work"))
    await _add(client, 3)
    assert await world.store().claim("one", 600.0) is not None
    held = await _sql(world, sa.select(MUSIC_WORK.c.owner).where(MUSIC_WORK.c.owner.isnot(None)))
    assert len(held) == 1


async def test_a_song_taken_off_the_list_or_claimed_by_another_meanwhile_keeps_no_sound(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    await _add(client, 2)
    store = world.store()
    works = {w.subject: w for w in [await store.claim("a", 600.0), await store.claim("a", 600.0)]
             if w is not None}
    listed = await _list(client)
    now, following = listed["now"]["song"], listed["next"][0]
    made = Sound(key="k", sha256="0" * 64, size=1, levels=b"", sounds_from=0.0, sounds_to=1.0)
    await client.post("/v1/music/operations", headers=as_("mei"),
                      json=op("remove", subject=following["id"]))
    await store.keep_sound(works[following["song"]], made)
    assert await store.sound(following["song"]) is None
    await _sql(world, sa.update(MUSIC_WORK).values(owner="b").where(
        MUSIC_WORK.c.kind == "sound").returning(MUSIC_WORK.c.kind))
    assert not await store.keep_sound(works[now["song"]], made)
    assert await store.sound(now["song"]) is None


async def test_nobody_is_picked_while_the_source_is_silent_and_somebody_is_once_it_speaks(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.door())
    await _add(client, 1)
    await _drain(world)
    assert (await _list(client))["next"] == []
    world.source.like_these = [track(9)]
    await _at_once(world)
    await _drain(world)
    assert [e["title"] for e in (await _list(client))["next"]] == ["Song 9"]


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
                      json=op("go_past", subject=entry))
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
                      json=op("go_past", subject=entry))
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
                      json=op("go_past", subject=listed["now"]["song"]["id"]))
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
    heard: asyncio.Queue[Any] = asyncio.Queue()
    listener = await asyncpg.connect(listen_dsn(world.url))
    await listener.add_listener(CHANGES_CHANNEL, lambda *a: heard.put_nowait(json.loads(a[3])))

    async def told() -> list[Any]:
        """Every notice sent since the last call: Postgres delivers in commit order, so all of
        them come before a mark sent now."""
        await listener.execute("SELECT pg_notify($1, 'null')", CHANGES_CHANNEL)
        notices = []
        while (notice := await asyncio.wait_for(heard.get(), 5)) is not None:
            notices.append(notice)
        return notices

    lists = {"contract": "music", "collections": ["lists"], "scope": [UNIT]}
    try:
        client = await aiohttp_client(world.door())
        await _add(client, 2)
        assert await told() == [lists, lists]
        playing = op("play_on", subject="phone-1")
        await client.post("/v1/music/operations", headers=as_("mei"), json=playing)
        assert await told() == [lists]
        report = op("report", subject=playing["id"], number=1, played_seconds=2.0)
        await client.post("/v1/music/operations", headers=as_("mei"), json=report)
        assert await told() == []
        await client.post("/v1/music/operations", headers=as_("mei"), json=op("pause"))
        await client.post("/v1/music/operations", headers=as_("mei"), json=op("resume"))
        assert await told() == [lists, lists]
        await _sql(world, sa.update(MUSIC_LISTS).values(
            heard=sa.func.now() - sa.text("interval '1 minute'"),
            as_of=sa.func.now() - sa.text("interval '1 minute'")).returning(MUSIC_LISTS.c.unit))
        again = op("report", subject=playing["id"], number=2, played_seconds=4.0, id=str(uuid4()))
        await client.post("/v1/music/operations", headers=as_("mei"), json=again)
        assert await told() == [lists]
    finally:
        await listener.close()
