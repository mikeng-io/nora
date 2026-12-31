"""Small copies on real Postgres and real pixels: made once, upright and saying nothing of where
they were taken, and gone with the original by every path. Every picture is generated."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from io import BytesIO
from typing import Any

import pytest
import sqlalchemy as sa
from PIL import Image, PngImagePlugin

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.schema_gallery import SMALL_COPY
from nora.media.adapters import small_copy_maker
from nora.media.adapters.small_copy_maker import SmallCopyProcess
from nora.media.adapters.small_copy_process import RefusedError
from nora.media.adapters.small_copy_process import shrink as shrunk
from nora.media.app import small_copies
from nora.media.app.small_copies import MADE_A_TICK, STORE_IS_DOWN
from nora.media.domain import small_copies as limits
from nora.media.domain.small_copies import CannotBeMadeError, MadeCopy, MakingFailedError
from nora.subject import sandbox_as_of
from tests.hang_guard import ends
from tests.infra.gallery_world import FRIENDS, GalleryWorld, gallery_world, still
from tests.infra.recognition_world import policy_of
from tests.infra.test_gallery_access import ENDS


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


def shrink(data: bytes, most_pixels: int = limits.MOST_PIXELS) -> MadeCopy:
    copy, small, size = shrunk(data, long_side=limits.LONG_SIDE, most_pixels=most_pixels)
    return MadeCopy(copy, *small, *size)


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


def _claims_to_be(side: int) -> bytes:
    """A PNG whose header says it is that large, with next to nothing behind it."""
    header = still(8, 8, kind="PNG")
    chunk = b"IHDR" + side.to_bytes(4, "big") * 2 + header[24:29]
    return header[:12] + chunk + PngImagePlugin._crc32(chunk).to_bytes(4, "big") + header[33:]


def test_too_many_pixels_are_refused_before_they_are_decoded() -> None:
    with pytest.raises(RefusedError) as refused:
        shrink(_claims_to_be(int(limits.MOST_PIXELS ** 0.5) + 1))
    assert refused.value.size is None, "how a PNG is turned is not known without decoding it"


def test_a_photo_that_cannot_be_shrunk_is_still_measured_upright() -> None:
    photo = _tagged(2000, 1000, 6)
    for data, most in ((photo, 1000), (photo[:-200], limits.MOST_PIXELS)):  # Too large; cut short.
        with pytest.raises(RefusedError) as refused:
            shrink(data, most)
        assert refused.value.size == (1000, 2000)


@pytest.mark.parametrize("data", [b"", b"not a picture", still()[:40], b"<svg/>"])
def test_what_is_no_picture_is_refused(data: bytes) -> None:
    with pytest.raises(RefusedError):
        shrink(data)


@pytest.mark.parametrize(("mode", "ink", "shown"), [
    ("I;16", 0x8000, (128, 128, 128)), ("L", 128, (128, 128, 128)), ("1", 1, (255, 255, 255)),
    ("LA", (128, 255), (128, 128, 128)), ("P", 0, (0, 0, 0)), ("RGB", (9, 99, 199), (9, 99, 199)),
])
def test_every_kind_of_png_keeps_its_brightness(mode: str, ink: Any, shown: Any) -> None:
    out = BytesIO()
    Image.new(mode, (40, 40), ink).save(out, format="PNG")
    seen = Image.open(BytesIO(shrink(out.getvalue()).data)).convert("RGB").getpixel((20, 20))
    assert all(abs(a - b) <= 6 for a, b in zip(seen, shown, strict=True)), seen


# -- a process of its own ----------------------------------------------------------------------


def _running(what: str) -> int:
    listed = subprocess.run(["ps", "-axo", "command"], check=True, capture_output=True, text=True)
    return [line.strip() for line in listed.stdout.splitlines()].count(what)


def _decoders() -> int:
    """How many processes that make a copy this one has running; another worker has its own."""
    listed = subprocess.run(
        ["ps", "-axo", "ppid=,command="], check=True, capture_output=True, text=True)
    return sum(line.split()[0] == str(os.getpid()) and "small_copy_process" in line
               for line in listed.stdout.splitlines())


def _slow_photo() -> bytes:
    """A progressive photo with one scan said again thousands of times: small, and slow to read."""
    out = BytesIO()
    Image.new("L", (5000, 5000), 99).save(out, format="JPEG", progressive=True, quality=30)
    data = out.getvalue()
    last = data.rindex(b"\xff\xda")
    return data[:last] + data[last:-2] * 4000 + data[-2:]


async def test_a_copy_is_made_in_a_process_of_its_own() -> None:
    made = await SmallCopyProcess().make(_tagged(2000, 1000, 6), video=False)
    assert made == shrink(_tagged(2000, 1000, 6))
    with pytest.raises(CannotBeMadeError) as refused:
        await SmallCopyProcess().make(_tagged(2000, 1000, 6)[:-200], video=False)
    assert refused.value.size == (1000, 2000)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.subprocess.Process]:
    """Every decoder that was started; one that was killed never finished its picture."""
    found, start = [], asyncio.create_subprocess_exec

    async def kept(*args: Any, **how: Any) -> asyncio.subprocess.Process:
        found.append(await start(*args, **how))
        return found[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", kept)
    # Else the decoder's own limit ends it, on Linux by the same signal.
    monkeypatch.setattr(small_copy_maker, "MAKE_SECONDS", 3600)
    return found


async def test_decoding_is_stopped_at_the_time_limit_and_nothing_is_left_running(
    started: list[asyncio.subprocess.Process],
) -> None:
    slow = _slow_photo()
    assert len(slow) < limits.MOST_PICTURE_BYTES
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(2):
            await SmallCopyProcess().make(slow, video=False)
    assert [process.returncode for process in started] == [-signal.SIGKILL]
    assert _decoders() == 0


async def test_stopping_nora_stops_the_decoding_at_once(
    world: GalleryWorld, started: list[asyncio.subprocess.Process],
) -> None:
    await world.post("quick", "ada", ago=1)
    await world.post("slow", "ada", _slow_photo(), ago=2)
    tick = asyncio.create_task(world.copies(maker=SmallCopyProcess()))
    async with asyncio.timeout(20):
        # `ps` names a decoder before `started` does: `started[-1]` could still be the first one.
        while not (await world.small() and len(started) == 2 and _decoders()):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
    tick.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tick
    assert started[-1].returncode == -signal.SIGKILL
    assert _decoders() == 0
    assert [i["small"] is not None for i in await world.items()] == [True, False], "it is kept"


async def test_what_decodes_holds_no_setting_and_takes_what_it_started_with_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any,
) -> None:
    script = tmp_path / "stands_in.py"
    script.write_text(
        "import json, os, subprocess, sys\n"
        "subprocess.Popen(['sleep', '3600.0625'], stdout=subprocess.DEVNULL)\n"
        "print(json.dumps({'small': [1, 1], 'size': [1, 1], 'seconds': None}))\n"
        "print(sorted(os.environ))\n")
    monkeypatch.setattr(small_copy_maker, "_SCRIPT", str(script))
    monkeypatch.setenv("GENERATED_SETTING", "generated")
    made = await SmallCopyProcess().make(b"anything", video=True)
    assert b"PATH" in made.data and b"GENERATED_SETTING" not in made.data
    with ends(60):
        while _running("sleep 3600.0625"):  # noqa: ASYNC110 - a killed one is listed for a moment
            await asyncio.sleep(0.01)


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux keeps a limit on memory")
async def test_decoding_past_the_memory_limit_fails_as_a_try() -> None:
    # A PNG is decoded whole; a photo shrinks meanwhile and would fit.
    large = still(6000, 6000, kind="PNG")
    with pytest.raises(MakingFailedError):
        await SmallCopyProcess(memory=150 * 1024 * 1024).make(large, video=False)
    assert (await SmallCopyProcess().make(large, video=False)).width == limits.LONG_SIDE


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


async def test_a_unit_that_is_off_gets_no_copy_made_and_keeps_those_it_has(
    world: GalleryWorld,
) -> None:
    async def copied() -> set[str]:
        async with world.engine.connect() as conn:
            return set(await conn.scalars(sa.select(SMALL_COPY.c.original_sha256).where(
                SMALL_COPY.c.state == "kept")))

    await world.post("before", "dee", still(640, 480))  # Of `FAMILY` alone.
    await world.copies()
    [kept] = await copied()
    await world.post("waiting", "dee", still(800, 600))
    scope = world.engine.get_execution_options()["item_registration"].scope
    scope._policy = policy_of({FRIENDS: ("ada", "bea", "cy")})
    await world.copies(times=2)
    assert await copied() == {kept}
    scope._policy = world.world.policy
    await world.copies()
    assert len(await copied()) == 2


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


@pytest.mark.parametrize("step", ["get", "put"])
async def test_one_picture_the_store_refuses_stops_nothing_older(
    world: GalleryWorld, step: str,
) -> None:
    bad, good = still(colour="red"), still(1280, 640, colour="blue")
    refused = await world.post("new", "ada", bad, ago=1)
    await world.post("old", "ada", good, ago=2)
    works = getattr(world.blobs, step)
    calls = 0

    async def _refuses(**asked: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:  # The newest comes first.
            raise ConnectionError
        return await works(**asked)

    setattr(world.blobs, step, _refuses)
    await world.copies()
    assert [item["small"] is not None for item in await world.items()] == [False, True]
    assert (await world.small())[refused].attempts == 0, "it is not the picture's fault"
    await world.hours_later()
    await world.copies(times=2)
    assert all(item["small"] for item in await world.items())


async def test_pictures_that_can_never_be_read_let_the_older_past(world: GalleryWorld) -> None:
    never = {await world.post(f"new-{n}", ago=1) for n in range(STORE_IS_DOWN * 2)}
    await world.post("old", ago=2)
    get = world.blobs.get

    async def _get(*, key: str) -> Any:
        if key in never:
            raise ConnectionError
        return await get(key=key)

    world.blobs.get = _get
    await world.copies(times=3)
    assert [i["small"] is not None for i in await world.items()] == [False] * len(never) + [True]


async def test_what_was_never_tried_comes_before_what_failed(world: GalleryWorld) -> None:
    never = {await world.post(f"new-{n}", ago=1) for n in range(STORE_IS_DOWN)}
    old = await world.post("old", ago=2)
    get = world.blobs.get

    async def _get(*, key: str) -> Any:
        if key in never:
            raise ConnectionError
        return await get(key=key)

    world.blobs.get = _get
    await world.copies()
    await world.hours_later()  # The newer ones may be tried again too.
    await world.copies()
    assert (await world.small())[old].state == "kept"


async def test_a_maker_that_cannot_start_gives_nothing_up(world: GalleryWorld) -> None:
    await world.post("fine")

    class _Refused:
        async def make(self, data: bytes, *, video: bool) -> Any:
            raise BlockingIOError

    for _ in range(limits.MOST_ATTEMPTS + 1):
        await world.copies(maker=_Refused())
        await world.hours_later()
    await world.copies()
    assert [i["small"] is not None for i in await world.items()] == [True]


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


async def test_a_store_that_is_down_ends_the_tick_and_gives_nothing_up(
    world: GalleryWorld,
) -> None:
    for n in range(STORE_IS_DOWN + 2):
        await world.post(f"post-{n}")
    asked, get = 0, world.blobs.get

    async def _down(*, key: str) -> Any:
        nonlocal asked
        asked += 1
        raise ConnectionError

    world.blobs.get = _down
    await world.copies()
    assert asked == STORE_IS_DOWN
    assert {row.attempts for row in (await world.small()).values()} == {0}
    world.blobs.get = get
    await world.hours_later()
    await world.copies()
    assert all(item["small"] for item in await world.items())


async def test_a_copy_whose_bytes_will_not_go_lets_the_others_past(
    world: GalleryWorld, monkeypatch: Any,
) -> None:
    monkeypatch.setattr(small_copies, "DELETED_A_TICK", 1)
    for item in ("one", "two"):
        await world.post(item, "bea")
    await world.copies()
    for item in ("one", "two"):
        await world.world.store.record_state(network="instagram", item_id=item, state="gone")
    await world.hours_later()
    delete, stuck = world.blobs.delete, []

    async def _delete(*, key: str, **grace: Any) -> Any:
        if key in stuck or not stuck:
            stuck.append(key)
            raise ConnectionError
        return await delete(key=key, **grace)

    world.blobs.delete = _delete
    await world.copies(times=2)
    [row] = (await world.small()).values()
    assert row.small_sha256 == stuck[0]


async def test_an_original_over_the_size_bound_is_never_fetched(world: GalleryWorld) -> None:
    sha = await world.post("huge")
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("UPDATE media_objects SET size = :size WHERE sha256 = :sha"),
                           {"size": limits.MOST_PICTURE_BYTES + 1, "sha": sha})
    world.blobs.get = None
    await world.copies()
    assert (await world.small())[sha].state == "failed"


def _green(path: Any, size: str, seconds: float) -> bytes:
    """A generated video."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("needs ffmpeg")
    subprocess.run(  # noqa: S603 - fixed arguments
        [ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=green:s={size}:d={seconds}"
         ":r=5", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path.read_bytes()


@pytest.fixture
def clip(tmp_path: Any) -> bytes:
    return _green(tmp_path / "clip.mp4", "1280x720", 3)


async def test_a_video_of_too_many_pixels_is_refused_by_its_own_decoder(tmp_path: Any) -> None:
    with pytest.raises(MakingFailedError):
        await SmallCopyProcess().make(_green(tmp_path / "wide.mp4", "8000x6000", 0.2), video=True)


async def test_a_playlist_sent_as_a_video_opens_no_other_file(tmp_path: Any) -> None:
    _green(tmp_path / "private.mp4", "640x360", 3)
    playlist = f"""<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT3S"
 profiles="urn:mpeg:dash:profile:isoff-on-demand:2011"><Period><AdaptationSet mimeType="video/mp4">
<Representation id="0" bandwidth="1"><BaseURL>file:{tmp_path}/private.mp4</BaseURL>
</Representation></AdaptationSet></Period></MPD>""".encode()
    with pytest.raises(MakingFailedError):
        await SmallCopyProcess().make(playlist, video=True)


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
        await world.bindings.set_social(("bea",), reading=False, set_by="bea")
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
    world.bindings.choices_down = True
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
