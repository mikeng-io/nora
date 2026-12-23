"""Small copies on real Postgres and real pixels: made once, upright and saying nothing of where
they were taken, and gone with the original by every path. Every picture is generated."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from io import BytesIO
from typing import Any

import pytest
import sqlalchemy as sa
from PIL import Image, PngImagePlugin

from nora.infra.blocking import BlockingPool
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.schema_gallery import SMALL_COPY
from nora.media.adapters import small_copy_maker
from nora.media.adapters.small_copy_maker import SmallCopyThreads, shrink
from nora.media.app.small_copies import MADE_A_TICK
from nora.media.domain import small_copies as limits
from nora.media.domain.small_copies import CannotBeMadeError, MakersBusyError
from nora.subject import sandbox_as_of
from tests.infra.gallery_world import FRIENDS, GalleryWorld, gallery_world, still
from tests.infra.test_gallery_access import ENDS


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


def _tagged(width: int, height: int, orientation: int) -> bytes:
    """A generated photo, red above and blue below as it was stored, saying where it was taken."""
    image = Image.new("RGB", (width, height), "red")
    image.paste("blue", (0, height // 2, width, height))
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif.get_ifd(0x8825).update({1: "N", 2: (1.0, 2.0, 3.0)})
    exif[0x010F] = "Generated Camera"
    out = BytesIO()
    image.save(out, format="JPEG", exif=exif, comment=b"generated comment",
               icc_profile=b"generated")
    return out.getvalue()


def test_a_small_copy_is_upright_and_carries_nothing_of_the_original() -> None:
    made = shrink(_tagged(2000, 1000, 6))  # Turned a quarter clockwise to be upright.
    assert (made.width, made.height) == (320, 640)
    assert (made.original_width, made.original_height) == (1000, 2000)
    copy = Image.open(BytesIO(made.data))
    assert copy.format == "WEBP" and copy.size == (320, 640)
    left, right = copy.getpixel((40, 320)), copy.getpixel((280, 320))
    assert left[2] > 200 > 60 > left[0] and right[0] > 200 > 60 > right[2]
    assert not copy.getexif() and not {"exif", "icc_profile", "comment", "xmp"} & copy.info.keys()
    for said in (b"Generated Camera", b"generated comment", b"generated"):
        assert said not in made.data


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "GIF", "WEBP"])
def test_a_picture_smaller_than_the_bound_keeps_its_size(kind: str) -> None:
    made = shrink(still(90, 60, kind=kind))
    assert (made.width, made.height) == (90, 60)


def test_a_see_through_picture_stays_see_through() -> None:
    out = BytesIO()
    Image.new("RGBA", (30, 30), (0, 0, 0, 0)).save(out, format="PNG")
    assert Image.open(BytesIO(shrink(out.getvalue()).data)).convert("RGBA").getpixel((5, 5))[3] == 0


def test_too_many_pixels_are_refused_before_they_are_decoded() -> None:
    side = int(limits.MOST_PIXELS ** 0.5) + 1
    header = still(8, 8, kind="PNG")
    size = side.to_bytes(4, "big") * 2
    chunk = b"IHDR" + size + header[24:29]
    crc = PngImagePlugin._crc32(chunk).to_bytes(4, "big")
    with pytest.raises(CannotBeMadeError) as refused:  # Decoding it would fail differently.
        shrink(header[:12] + chunk + crc + header[33:])
    assert refused.value.size is None, "how a PNG is turned is not known without decoding it"


def test_a_photo_that_cannot_be_shrunk_is_still_measured_upright(monkeypatch: Any) -> None:
    photo = _tagged(2000, 1000, 6)
    for data, most in ((photo, 1000), (photo[:-200], limits.MOST_PIXELS)):  # Too large; cut short.
        monkeypatch.setattr(small_copy_maker, "MOST_PIXELS", most)
        with pytest.raises(CannotBeMadeError) as refused:
            shrink(data)
        assert refused.value.size == (1000, 2000)


@pytest.mark.parametrize("data", [b"", b"not a picture", still()[:40], b"<svg/>"])
def test_what_is_no_picture_is_refused(data: bytes) -> None:
    with pytest.raises(CannotBeMadeError):
        shrink(data)


async def test_copies_have_their_own_threads_and_say_when_none_is_free() -> None:
    pool = BlockingPool("copies-test", threads=1, longest_wait=0.05)
    release = asyncio.Event()
    loop = asyncio.get_running_loop()
    busy = asyncio.create_task(pool.run(
        lambda: asyncio.run_coroutine_threadsafe(release.wait(), loop).result()))
    await asyncio.sleep(0)
    with pytest.raises(MakersBusyError):
        await SmallCopyThreads(pool.run).make(still(), video=False)
    release.set()
    await busy
    assert (await SmallCopyThreads(pool.run).make(still(), video=False)).width == 90
    await pool.aclose()


async def test_each_held_picture_gets_one_copy_made_once_for_every_unit_and_post(
    world: GalleryWorld,
) -> None:
    same = still(1280, 960)
    await world.post("one", "ada", same, still(colour="red"))  # Held in two units.
    await world.post("two", "bea", same)
    assert all(item["small"] is None for item in await world.items())
    puts = world.blobs.puts
    await world.copies(times=3)
    assert world.blobs.puts == puts + 2
    items = await world.items()
    assert [(i["small"]["width"], i["small"]["height"]) for i in items if i["small"]] and len(
        {i["small"]["hash"] for i in items}) == 2
    [big] = {(i["small"]["hash"]) for i in items if i["small"]["width"] == 640}
    status, sent, headers = await world.bytes(
        next(i["small"]["key"] for i in items if i["small"]["hash"] == big))
    assert status == 200 and headers["Content-Type"] == "image/webp"
    assert headers["ETag"] == f'"{big}"' and Image.open(BytesIO(sent)).size == (640, 480)
    detail = (await world.one(next(
        i["id"] for i in items if i["small"]["hash"] == big)))["payload"]["full"]
    assert (detail["width"], detail["height"], detail["size"]) == (1280, 960, len(same))
    assert {(i["width"], i["height"]) for i in items if i["small"]["hash"] == big} == {(1280, 960)}
    assert (await world.bytes(detail["key"]))[1] == same


async def test_the_catch_up_is_bounded_and_takes_the_newest_first(world: GalleryWorld) -> None:
    for n in range(MADE_A_TICK + 1):
        await world.post(f"post-{n}", ago=n + 1)
    await world.copies()
    items = await world.items(limit=50)
    assert [item["small"] is not None for item in items] == [True] * MADE_A_TICK + [False]
    await world.copies()
    assert all(item["small"] for item in await world.items(limit=50))


async def test_an_original_that_gives_no_copy_leaves_it_null_and_is_not_tried_again(
    world: GalleryWorld,
) -> None:
    await world.post("broken", "ada", b"\xff\xd8\xff not a picture")
    for _ in range(3):
        await world.copies()
        await world.hours_later()
    [row] = (await world.small()).values()
    assert (row.state, row.attempts) == ("failed", limits.MOST_ATTEMPTS)
    [item] = await world.items()
    assert (item["small"], item["width"], item["height"]) == (None, None, None)
    assert world.world.metrics.get("nora_small_copies_total", outcome="impossible") == 1


async def test_a_picture_that_only_failed_to_shrink_is_shown_with_its_size(
    world: GalleryWorld,
) -> None:
    await world.post("cut", "ada", _tagged(2000, 1000, 6)[:-200])
    assert (await world.items())[0]["width"] is None, "nobody has measured it yet"
    await world.copies()
    [item] = await world.items()
    assert (item["small"], item["width"], item["height"]) == (None, 1000, 2000)
    full = (await world.one(item["id"]))["payload"]["full"]
    assert (full["width"], full["height"]) == (1000, 2000)


async def test_a_tick_that_fails_still_shows_what_it_made(world: GalleryWorld) -> None:
    await world.post("new", ago=1)
    old = await world.post("old", ago=2)
    get = world.blobs.get

    async def _loses_one(*, key: str) -> Any:
        if key == old:
            raise ConnectionError
        return await get(key=key)

    world.blobs.get = _loses_one
    with pytest.raises(ConnectionError):
        await world.copies()
    assert [item["small"] is not None for item in await world.items()] == [True, False]


async def test_an_original_that_fails_for_a_passing_reason_is_tried_a_few_times(
    world: GalleryWorld,
) -> None:
    await world.post("slow")

    class _Slow:
        tries = 0

        async def make(self, data: bytes, *, video: bool) -> Any:
            self.tries += 1
            await asyncio.Event().wait()

    slow = _Slow()
    await world.copies(times=2, maker=slow, make_seconds=0.01)
    assert slow.tries == 1, "it rests between two tries"
    for _ in range(5):
        await world.hours_later()
        await world.copies(maker=slow, make_seconds=0.01)
    assert slow.tries == limits.MOST_ATTEMPTS


async def test_a_store_that_is_down_counts_against_no_original(world: GalleryWorld) -> None:
    await world.post("dinner")
    get = world.blobs.get

    async def _down(*, key: str) -> Any:
        raise ConnectionError

    world.blobs.get = _down
    with pytest.raises(ConnectionError):
        await world.copies()
    assert await world.small() == {}
    world.blobs.get = get
    await world.copies()
    assert (await world.items())[0]["small"]


async def test_an_original_over_the_size_bound_is_never_fetched(world: GalleryWorld) -> None:
    sha = await world.post("huge")
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("UPDATE media_objects SET size = :size WHERE sha256 = :sha"),
                           {"size": limits.MOST_PICTURE_BYTES + 1, "sha": sha})
    world.blobs.get = None
    await world.copies()
    assert (await world.small())[sha].state == "failed"


@pytest.fixture
def clip(tmp_path: Any) -> bytes:
    """A generated video, 3 s of green."""
    ffmpeg, path = shutil.which("ffmpeg"), tmp_path / "clip.mp4"
    if ffmpeg is None:
        pytest.skip("needs ffmpeg")
    subprocess.run(  # noqa: S603 - fixed arguments
        [ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "color=c=green:s=1280x720:d=3:r=5",
         "-pix_fmt", "yuv420p", str(path)], check=True)
    return path.read_bytes()


async def test_a_videos_copy_is_a_still_and_its_length_is_told(
    world: GalleryWorld, clip: bytes,
) -> None:
    await world.video("clip", clip)
    [before] = await world.items()
    assert (before["kind"], before["seconds"], before["small"]) == ("video", None, None)
    await world.copies()
    [item] = await world.items()
    assert item["seconds"] == pytest.approx(3, abs=0.3)
    assert (item["small"]["width"], item["small"]["height"]) == (640, 360)
    status, sent, headers = await world.bytes(item["small"]["key"])
    assert status == 200 and Image.open(BytesIO(sent)).getpixel((9, 9))[1] > 80
    full = (await world.one(item["id"]))["payload"]["full"]
    status, sent, headers = await world.bytes(full["key"])
    assert (status, sent, headers["Content-Type"]) == (200, clip, "video/mp4")


# -- it goes with its original ----------------------------------------------------------------


async def _retired(world: GalleryWorld) -> None:
    async with world.engine.begin() as conn:
        await tombstone_items(conn, SOCIAL_ITEM, SOCIAL_ITEM.c.item_id == "dinner")


@pytest.mark.parametrize("end", [*ENDS, _retired])
async def test_a_copys_bytes_go_with_its_original_by_every_path(
    world: GalleryWorld, end: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    await world.post("dinner", "bea")  # A poster whose post one unit holds.
    await world.copies()
    [row] = (await world.small()).values()
    if end.__name__ == "_poster_off":
        world.registry.identities["bea"]["traits"]["social"] = False
    else:
        await end(world)
    await world.hours_later()
    await world.copies()
    assert await world.small() == {}
    assert row.small_sha256 not in world.blobs.blobs


async def test_while_making_is_off_none_is_made_and_those_there_still_go(
    world: GalleryWorld,
) -> None:
    await world.post("dinner", "bea")
    await world.copies()
    await world.post("later", "bea", still(kind="PNG"))
    await world.copies(making=False)
    [row] = (await world.small()).values()  # Only the one made before.
    await _retired(world)
    await world.hours_later()
    await world.copies(making=False)
    assert await world.small() == {}
    assert row.small_sha256 not in world.blobs.blobs


async def test_a_copy_stays_while_another_unit_may_read_the_original(world: GalleryWorld) -> None:
    await world.post("dinner", "ada")  # Held in two units; one forgets it.
    await world.copies()
    [forget] = [end for end in ENDS if end.__name__ == "_forgotten"]
    await forget(world)
    await world.hours_later()
    await world.copies()
    [row] = (await world.small()).values()
    assert row.state == "kept" and row.small_sha256 in world.blobs.blobs


async def test_bytes_something_else_names_are_kept(world: GalleryWorld) -> None:
    """The same thumbnail can come from two originals, or be posted again by somebody."""
    first, second = still(kind="PNG"), still(kind="PNG", pnginfo=_note())
    await world.post("dinner", "bea", first)
    await world.post("lunch", "bea", second)
    await world.copies()
    rows = await world.small()
    [small] = {row.small_sha256 for row in rows.values()}
    assert len(rows) == 2
    for item, left in (("dinner", 1), ("lunch", 0)):
        await world.world.store.record_state(network="instagram", item_id=item, state="gone")
        await world.hours_later()
        await world.copies()
        assert len(await world.small()) == left
        assert (small in world.blobs.blobs) is bool(left)


def _note() -> PngImagePlugin.PngInfo:
    note = PngImagePlugin.PngInfo()
    note.add_text("note", "generated")
    return note


async def test_nobody_answering_for_a_poster_deletes_nothing(world: GalleryWorld) -> None:
    await world.post("dinner")
    await world.copies()
    world.registry.down = True
    await world.hours_later()
    await world.copies()
    [row] = (await world.small()).values()
    assert row.state == "kept"


async def test_a_stop_while_a_copy_is_written_leaves_no_bytes_behind(world: GalleryWorld) -> None:
    await world.post("dinner")
    put = world.blobs.put

    async def _stops(*, data: bytes) -> str:
        await put(data=data)
        raise asyncio.CancelledError

    world.blobs.put = _stops
    with pytest.raises(asyncio.CancelledError):
        await world.copies()
    world.blobs.put = put
    [row] = (await world.small()).values()
    assert (await world.items())[0]["small"] is None, "not shown before it is whole"
    await world.copies()
    assert row.small_sha256 in world.blobs.blobs, "it may still be on its way in"
    await world.world.store.record_state(network="instagram", item_id="dinner", state="gone")
    await world.hours_later()
    await world.copies()
    assert await world.small() == {} and row.small_sha256 not in world.blobs.blobs


async def test_another_process_leaves_alone_a_copy_being_written(world: GalleryWorld) -> None:
    await world.post("dinner")
    puts, put = world.blobs.puts, world.blobs.put

    async def _overlaps(*, data: bytes) -> str:
        world.blobs.put = put
        await world.copies()
        return await put(data=data)

    world.blobs.put = _overlaps
    await world.copies()
    assert (await world.items())[0]["small"]
    assert world.blobs.puts == puts + 1, "made once"


async def test_a_restore_brings_no_copy_back(
    world: GalleryWorld, clean_pg_url: str, pg_template: Any,
) -> None:
    await world.post("dinner")
    await world.copies()
    cut = await world.world.clock()
    await world.world.store.record_state(network="instagram", item_id="dinner", state="gone")
    async with sandbox_as_of(
        clean_pg_url, cut, template=pg_template, revocation_authority_url=clean_pg_url,
    ) as (url, _):
        target = create_sql_engine(url)
        try:
            async with target.connect() as conn:
                assert await conn.scalar(sa.select(sa.func.count()).select_from(SOCIAL_ITEM)
                                         .where(SOCIAL_ITEM.c.unit == FRIENDS)) == 1
                assert await conn.scalar(
                    sa.select(sa.func.count()).select_from(SMALL_COPY)) == 0
        finally:
            await target.dispose()
