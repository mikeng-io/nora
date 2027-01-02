"""Which pictures a member is shown on real Postgres, through the public door, and that what they
may not see answers like what does not exist: in the list, the item and both blobs."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.managed import check_unavailable
from nora.media.app import gallery
from nora.memory import wire
from tests.builders import HONG_KONG
from tests.infra.gallery_world import (
    CAPTION,
    FAMILY,
    FRIENDS,
    GalleryWorld,
    gallery_world,
    logged,
    scopes,
    still,
    told,
)

UNKNOWN = "unknown-unit"
#: A generated point: fractions, not a place anybody was.
NORTH, EAST = f"{100 / 7:.5f}", f"{1000 / 9:.5f}"


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


async def _shown(world: GalleryWorld) -> dict[str, Any]:
    """One post with its small copy made, as the list, the item and both blobs show it."""
    await world.post("dinner")
    await world.copies()
    [item] = await world.items()
    full = (await world.one(item["id"]))["payload"]["full"]
    assert (await world.bytes(item["small"]["key"]))[0] == 200
    assert (await world.bytes(full["key"]))[0] == 200
    return {"id": item["id"], "small": item["small"]["key"], "full": full["key"]}


async def _nowhere(world: GalleryWorld, keys: dict[str, Any], viewer: str = "cy") -> None:
    """The item and both blobs answer exactly as those of a medium that was never held."""
    never = {"id": _other(keys["id"]), "small": _other(keys["small"]), "full": _other(keys["full"])}
    assert told(await world.one(keys["id"], viewer)) == told(await world.one(never["id"], viewer))
    assert (await world.one(keys["id"], viewer))["outcome"] == "nothing_found"
    for size in ("small", "full"):
        found, none = [await world.bytes(k[size], viewer) for k in (keys, never)]
        assert found[0] == none[0] == 404
        assert b"nothing_found" in found[1]
        assert told(json.loads(found[1])) == told(json.loads(none[1]))


def _other(key: str) -> str:
    """The same key of a post nobody holds."""
    from nora.domain.api import decode_cursor, encode_cursor

    return encode_cursor({**decode_cursor(key), "m": "00000000-0000-4000-8000-000000000000"})


async def _gone(world: GalleryWorld) -> None:
    await world.world.store.record_state(network="instagram", item_id="dinner", state="gone")


async def _hidden(world: GalleryWorld) -> None:
    await world.world.store.record_state(network="instagram", item_id="dinner", state="hidden")


async def _forgotten(world: GalleryWorld) -> None:
    await wire.memory_intake(world.engine, zone=HONG_KONG).forget(
        unit=FRIENDS, author="ada", targets=(await world.world.graph_id("dinner"),),
        at=await world.world.clock())


async def _poster_off(world: GalleryWorld) -> None:
    await world.bindings.set_social(("ada",), reading=False, set_by="ada")


async def _revoked(world: GalleryWorld) -> None:
    """The picture itself was revoked in the unit, not its post."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) "
            "SELECT unit, media_ref, 'hide', '1' FROM social_item "
            "WHERE unit = :unit AND item_id = 'dinner'"),
            {"unit": FRIENDS})


async def _expired(world: GalleryWorld) -> None:
    [sha] = await world.small()
    await world.world.store.record_tombstone(
        sha256=sha, reason="hard_limit", deleted_at=await world.world.store.now())


ENDS = [_gone, _hidden, _forgotten, _poster_off, _revoked, _expired]


@pytest.mark.parametrize("end", ENDS)
async def test_a_picture_that_may_no_longer_be_read_answers_like_one_never_held(
    world: GalleryWorld, end: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    empty = told(await world.list())
    keys = await _shown(world)
    await end(world)
    assert told(await world.list()) == empty
    await _nowhere(world, keys)


async def test_a_unit_the_viewer_reads_no_room_of_answers_like_one_that_does_not_exist(
    world: GalleryWorld,
) -> None:
    keys = await _shown(world)
    for viewer in ("dee", "eve"):  # One reads another unit, one reads none.
        assert told(await world.list(viewer)) == told(await world.list(viewer, UNKNOWN))
        assert (await world.list(viewer))["outcome"] == "nothing_found"
        await _nowhere(world, keys, viewer)


async def test_a_member_of_two_units_is_shown_each_units_posts_apart(world: GalleryWorld) -> None:
    await world.post("shared", "ada")
    await world.post("ours", "bea")
    await world.post("theirs", "dee")
    friends, family = await world.items("ada"), await world.items("ada", FAMILY)
    by = [{i["source"]["posted_by"]["id"]: i["id"] for i in found} for found in (friends, family)]
    assert by[0].keys() == {"ada", "bea"} and by[1].keys() == {"ada", "dee"}
    assert by[0]["ada"] != by[1]["ada"], "an id names one unit's copy"
    assert (await world.one(by[0]["ada"], "cy"))["outcome"] == "ok"
    assert (await world.one(by[1]["ada"], "cy"))["outcome"] == "nothing_found"


async def test_a_person_who_lost_the_room_while_it_was_read_is_given_nothing(
    world: GalleryWorld,
) -> None:
    keys = await _shown(world)

    async def _reads() -> list[bool]:
        return [(await world.list())["outcome"] == "ok",
                (await world.one(keys["id"]))["outcome"] == "ok",
                *[(await world.bytes(keys[size]))[0] == 200 for size in ("small", "full")]]

    assert await _reads() == [True] * 4
    for last in (1, 2):  # Lost after the first answer about access, then after the second.
        for read in range(4):
            start = world.asked

            async def _lose(asked: int, start: int = start, last: int = last) -> None:
                world.scopes["cy"] = scopes(*([FRIENDS] if asked < start + last else []))

            world.on_ask = _lose
            released = [
                lambda: world.list(), lambda: world.one(keys["id"]),
                lambda: world.bytes(keys["small"]), lambda: world.bytes(keys["full"])][read]
            answer = await released()
            world.on_ask, world.scopes["cy"] = None, scopes(FRIENDS)
            outcome = answer[0] if isinstance(answer, tuple) else answer["outcome"]
            assert outcome not in (200, "ok"), (read, last)


@pytest.mark.parametrize("end", ENDS)
async def test_a_picture_that_ends_while_its_bytes_are_checked_is_not_sent(
    world: GalleryWorld, end: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    keys = await _shown(world)
    opened = world.blobs.open

    async def _open(*, key: str) -> Any:
        blob = await opened(key=key)
        await end(world)
        return blob

    world.blobs.open = _open
    assert (await world.bytes(keys["full"]))[0] == 404


async def test_an_outage_is_unavailable_and_never_nothing_found(world: GalleryWorld) -> None:
    keys = await _shown(world)
    world.bindings.choices_down = True
    assert (await world.list())["outcome"] == "unavailable"
    assert (await world.one(keys["id"]))["outcome"] == "unavailable"
    assert (await world.bytes(keys["full"]))[0] == 503
    world.bindings.choices_down = False
    world.scopes["cy"] = check_unavailable("access")
    assert (await world.list())["outcome"] == "unavailable"


async def test_a_poster_nobody_can_answer_for_hides_only_their_own_posts(
    world: GalleryWorld,
) -> None:
    keys = await _shown(world)  # Posted by ada.
    await world.post("lunch", "bea", ago=2)
    del world.bindings.social["ada"]
    body = await world.list()
    assert (body["outcome"], body["payload"]["complete"]) == ("ok", False)
    assert [i["source"]["posted_by"]["id"] for i in body["payload"]["items"]] == ["bea"]
    assert (await world.one(keys["id"]))["outcome"] == "unavailable"
    assert (await world.bytes(keys["full"]))[0] == 503


async def test_each_picture_and_video_of_a_post_is_a_row_newest_first_and_paged(
    world: GalleryWorld,
) -> None:
    for n in range(3):
        await world.post(f"post-{n}", "ada", still(colour=(n, 0, 0)), still(colour=(n, 1, 0)),
                         ago=5 if n else 1)  # Two were posted at the same moment.
    every = [item["id"] for item in await world.items(limit=50)]
    assert len(set(every)) == 6
    walked: list[str] = []
    query: dict[str, Any] = {"limit": 1}
    while True:
        page = (await world.list(**query))["payload"]
        walked += [item["id"] for item in page["items"]]
        assert page["complete"] is True
        if page["next_cursor"] is None:
            break
        query["cursor"] = page["next_cursor"]
    assert walked == every
    dates = [item["shared_at"] for item in await world.items(limit=50)]
    assert dates == sorted(dates, reverse=True)
    assert (await world.search(words="generated", limit=50))["payload"]["items"] == (
        await world.items(limit=50)), "a search answers with the list's own rows"
    other = await world.http.get(
        "/v1/files/media", params={"unit": FAMILY, "cursor": query["cursor"]},
        headers={"Authorization": "Bearer token-ada"})
    assert other.status == 400, "a cursor belongs to the unit it walks"


async def test_the_pictures_of_one_post_keep_its_order_on_every_page(world: GalleryWorld) -> None:
    widths = [70, 30, 90, 10, 50]
    await world.post("album", "ada", *(still(width, 60) for width in widths))
    await world.copies()
    page = (await world.list(limit=2))["payload"]
    rest = await world.items(limit=50, cursor=page["next_cursor"])
    assert [item["width"] for item in [*page["items"], *rest]] == widths


async def test_a_window_and_words_narrow_the_list(world: GalleryWorld) -> None:
    await world.post("old", ago=48)
    sha = await world.post("new", ago=1)
    [new, old] = await world.items()
    cut = (world.world.now - timedelta(hours=24)).isoformat()
    assert await world.items(since=cut) == [new]
    assert await world.items(until=cut) == [old]
    assert await world.items(since=new["shared_at"]) == [new], "since is in the window"
    assert await world.items(until=new["shared_at"]) == [old], "until is not"
    await world.world.media_objects.comprehend(
        sha256=sha, title="", description="four people around a hotpot 100%", content="",
        model="generated")
    assert (await world.search(words="HOTPOT people"))["payload"]["items"] == [new]
    assert (await world.search(words="hotpot nobody"))["payload"]["items"] == []
    assert (await world.search(words="100% caption"))["payload"]["items"] == [new]
    assert (await world.search(words="_"))["payload"]["items"] == [], "matched as written"
    assert len((await world.search(words=CAPTION))["payload"]["items"]) == 2
    detail = (await world.one(new["id"]))["payload"]
    assert detail["caption"] == CAPTION
    assert detail["reading"] == "four people around a hotpot 100%"


def _set(column: str, value: str) -> Callable[[GalleryWorld], Awaitable[None]]:
    async def _change(world: GalleryWorld) -> None:
        async with world.engine.begin() as conn:
            await conn.execute(sa.text(
                f"UPDATE social_item SET {column} = {value} WHERE item_id = 'dinner'"))  # noqa: S608

    _change.__name__ = f"{column}={value}"
    return _change


async def _registration_gone(world: GalleryWorld) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE registry SET state = 'tombstoned', tombstoned_at = now(), content_hash = 'x' "
            "WHERE id IN "
            "(SELECT graph_id FROM social_item WHERE item_id = 'dinner')"))


REFUSED = [
    *ENDS, _registration_gone, _set("exposure", "'internal'"), _set("exposure", "'location'"),
    _set("origin_room", "'signal:room-elsewhere'"),
    _set("lineage", """'[["message", null, "signal:room-elsewhere"]]'"""),
    _set("lineage", """'[["social", "ada", null]]'"""),
]


@pytest.mark.parametrize("end", REFUSED, ids=lambda end: end.__name__)
async def test_a_post_refused_by_any_rule_never_hides_what_is_older(
    world: GalleryWorld, end: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    """The page's own query lets through no post that memory refuses: a page that ends on one
    has no row its cursor may name."""
    await world.post("dinner")
    [old] = [await world.post("lunch", "bea", ago=2)]
    await world.copies()  # `_expired` ends the one picture that has a copy.
    if end is _expired:
        [sha] = [s for s in await world.small() if s != old]
        await world.world.store.record_tombstone(
            sha256=sha, reason="hard_limit", deleted_at=await world.world.store.now())
    else:
        await end(world)
    first = await world.list(limit=1)
    assert (first["outcome"], first["payload"]["next_cursor"]) == ("ok", None), first
    assert [i["source"]["posted_by"]["id"] for i in first["payload"]["items"]] == ["bea"]


def _said(caption: str, reading: str) -> Any:
    async def _say(world: GalleryWorld, item: str = "dinner") -> None:
        async with world.engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE social_item SET caption = :said WHERE item_id = :item"),
                {"said": caption, "item": item})
            await conn.execute(sa.text(
                "UPDATE media_objects SET description = :said WHERE sha256 IN (SELECT media_ref "
                "FROM social_item WHERE item_id = :item)"), {"said": reading, "item": item})

    return _say


@pytest.mark.parametrize(("caption", "reading", "found", "secret"), [
    (f"Lunch at {NORTH}, {EAST} today", "a table", ["lunch", "today", "table"],
     [NORTH[:5], NORTH, EAST, NORTH[-4:]]),
    ("a table", f"Map pin {NORTH}, {EAST}", ["table", "pin"], [NORTH, EAST[:6]]),
    ("unsayable supper", "a table", ["table"], ["unsayable", "supper"]),
    ("a table", "unsayable supper", ["table"], ["unsayable", "supper"]),
])
async def test_a_search_finds_only_what_the_item_shows(
    world: GalleryWorld, caption: str, reading: str, found: list[str], secret: list[str],
) -> None:
    await world.post("dinner")
    await _said(caption, reading)(world)
    [item] = await world.items()
    shown = (await world.one(item["id"]))["payload"]
    released = f"{shown['caption']} {shown['reading']}".casefold()
    for word in found:
        assert word in released
        assert (await world.search(words=word))["payload"]["items"] == [item]
    nowhere = told(await world.search(words="zebra"))
    for word in secret:
        assert word not in released
        assert told(await world.search(words=word)) == nowhere, "like a word that is nowhere"


async def test_a_search_looks_through_so_much_a_page_and_goes_on_from_its_cursor(
    world: GalleryWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gallery, "_LOOKED_THROUGH", 2)
    for n in range(5):
        await world.post(f"post-{n}", ago=n + 1)
    await _said("a zebra", "")(world, "post-3")
    pages, cursor = [], {}
    while True:
        page = (await world.search(words="zebra", limit=2, **cursor))["payload"]
        assert page["complete"] is True
        pages.append(len(page["items"]))
        if page["next_cursor"] is None:
            break
        cursor = {"cursor": page["next_cursor"]}
    assert pages == [0, 1, 0]


async def test_a_search_stops_at_its_limit_and_misses_none(world: GalleryWorld) -> None:
    for n in range(4):
        await world.post(f"post-{n}", ago=n + 1)
    first = (await world.search(words="generated", limit=2))["payload"]
    rest = (await world.search(words="generated", limit=2, cursor=first["next_cursor"]))["payload"]
    assert [*first["items"], *rest["items"]] == await world.items()
    assert rest["next_cursor"] is None


async def test_a_type_no_browser_is_sent_has_no_full_file(world: GalleryWorld) -> None:
    sha = await world.post("dinner")
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE media_objects SET media_type = 'image/heic' WHERE sha256 = :sha"), {"sha": sha})
    [item] = await world.items()
    assert (await world.one(item["id"]))["payload"]["full"] is None


async def test_a_text_the_screen_withholds_is_left_out(world: GalleryWorld) -> None:
    sha = await world.post("dinner")
    await world.world.media_objects.comprehend(
        sha256=sha, title="", description="unsayable words", content="", model="generated")
    [item] = await world.items()
    detail = (await world.one(item["id"]))["payload"]
    assert detail["reading"] is None and detail["caption"] == CAPTION


async def test_no_key_or_id_holds_a_hash_or_a_platforms_id(world: GalleryWorld) -> None:
    from nora.domain.api import decode_cursor

    keys = await _shown(world)
    [(sha, row)] = (await world.small()).items()
    for key in keys.values():
        said = str(decode_cursor(key))
        assert sha not in said and row.small_sha256 not in said and "dinner" not in said


async def test_nothing_logs_a_hash_a_name_or_a_caption(
    world: GalleryWorld, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG", logger="nora")
    keys = await _shown(world)
    [(sha, row)] = (await world.small()).items()
    await world.search(words=CAPTION)
    del world.blobs.blobs[sha]
    world.blobs.blobs[row.small_sha256] = b"other bytes"
    assert (await world.bytes(keys["full"]))[0] == 404
    assert (await world.bytes(keys["small"]))[0] == 503
    world.bindings.choices_down = True
    await world.list()
    said = logged(caplog)
    assert "files.media read failed" in said and "files.media_blobs" in said
    for secret in (sha, row.small_sha256, CAPTION, "Name of ada", keys["small"], keys["full"]):
        assert secret not in said
