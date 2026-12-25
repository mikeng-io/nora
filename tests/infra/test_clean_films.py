"""Clean films on real Postgres and real films: the same pictures and sound with nothing a camera
wrote beside them, for whoever may view the shared room, and gone with the original by every path.
Every film is generated, and every place, maker and day in one is invented."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.api import encode_cursor
from nora.infra.sql.schema import MESSAGES
from nora.media import wire as media_wire
from nora.media.adapters import small_copy_maker
from nora.media.adapters.clean_film import UncleanError, read_back
from nora.media.adapters.small_copy_maker import CleanFilmProcess
from nora.media.app.small_copies import FILMS_A_TICK
from nora.media.domain import small_copies as limits
from nora.media.domain.small_copies import CannotBeMadeError, MakingFailedError
from tests.infra.film_fixtures import (
    DAY,
    NORTH,
    SECRETS,
    WEST,
    _box,
    android,
    beside_setup,
    cut,
    dolby,
    ffmpeg,
    frames,
    iphone,
)
from tests.infra.gallery_rooms_world import DIRECT, ROOM, RoomsWorld
from tests.infra.gallery_world import FRIENDS, gallery_world, scopes, told
from tests.infra.test_gallery_names import _Heard
from tests.infra.test_gallery_names import heard as heard
from tests.infra.test_gallery_rooms import (
    DISCORD,
    ENDS,
    WHATSAPP,
    _keys,
    _nowhere,
    _published,
    _told,
    _view,
)

PHONES = [(iphone, "hevc"), (iphone, "h264"), (android, "h264"), (android, "hevc")]


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[RoomsWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client, RoomsWorld) as found:
        yield found


async def _clean(film: bytes) -> bytes:
    return (await CleanFilmProcess().make(film, video=True)).data


# -- the copy ---------------------------------------------------------------------------------


@pytest.mark.parametrize("sound", [True, False], ids=["sound", "mute"])
@pytest.mark.parametrize(("phone", "codec"), PHONES)
async def test_a_phones_film_is_the_same_film_and_says_nothing_of_its_camera(
    tmp_path: Path, phone: Callable[..., bytes], codec: str, sound: bool,
) -> None:
    film = phone(tmp_path, codec, sound=sound)
    known = {NORTH.encode(), WEST.encode(), b"InventedMake", b"InventedPhone", b"NOTED", DAY}
    assert known <= {said for said in (*SECRETS, DAY) if said in film}, "or nothing is proved"
    made = await CleanFilmProcess().make(film, video=True)
    assert [said for said in (*SECRETS, DAY) if said in made.data] == []
    assert frames(made.data, tmp_path) == frames(film, tmp_path)
    assert (made.facts.width, made.facts.height) == (90, 160), "it stands upright"
    assert made.facts.seconds == pytest.approx(2, abs=0.15)
    picture = "hvc1.1.6.L30.90" if codec == "hevc" else "avc1.64000A"
    assert made.facts.codecs == (f"{picture},mp4a.40.2" if sound else picture)
    assert made.data.index(b"moov") < made.data.index(b"mdat"), "it plays before all of it is there"


async def test_a_phones_film_with_wide_colours_keeps_what_says_how_they_look(
    tmp_path: Path,
) -> None:
    light = b"\0\0\0\x10amve" + (3145900).to_bytes(4, "big") + bytes.fromhex("3d134042")
    film = beside_setup(iphone(tmp_path), light)
    assert light in await _clean(film)
    assert read_back(await _clean(dolby(film, 8, 4)))  # Its colours are also those of another.


def _of(tmp_path: Path, *how: Any, name: str = "film.mov", seconds: int = 2) -> bytes:
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=160x90:r=10:d={seconds}", "-f", "lavfi", "-i",
           f"sine=d={seconds}", *how, tmp_path / name)
    return (tmp_path / name).read_bytes()


async def test_a_film_no_browser_could_play_right_gives_none(tmp_path: Path) -> None:
    for how in (("-c:v", "mjpeg"), ("-c:v", "libx264", "-c:a", "pcm_s16le")):
        with pytest.raises(CannotBeMadeError):
            await _clean(_of(tmp_path, *how))
    with pytest.raises(CannotBeMadeError):  # And never tried again.
        await _clean(_of(tmp_path, "-c:v", "libvpx", "-an", name="film.webm"))
    with pytest.raises(CannotBeMadeError):  # Only Dolby's own notes explain its colours.
        await _clean(dolby(iphone(tmp_path), 5, 0))
    # A player can begin in its middle only by a note, which is taken out.
    how = ("-pix_fmt", "yuv420p", "-c:v", "libx264", "-x264-params")
    groups = "keyint=10:bframes=2:open-gop="
    assert await _clean(_of(tmp_path, *how, groups + "0", seconds=4))
    with pytest.raises(CannotBeMadeError):
        await _clean(_of(tmp_path, *how, groups + "1", seconds=4))


_H264 = ("-pix_fmt", "yuv420p", "-c:v", "libx264", "-bf", "2", "-c:a", "aac")
_KEYED = ("-x264-params", "scenecut=0:keyint=")


def _filmed(tmp_path: Path, *more: Any, every: int = 10) -> bytes:
    """Six seconds as phones encode them; `every` so many pictures a player can begin."""
    return _of(tmp_path, *_H264, _KEYED[0], f"{_KEYED[1]}{every}", *more, name="film.mp4",
               seconds=6)


@pytest.mark.parametrize("sound", [True, False], ids=["sound", "mute"])
async def test_a_film_that_was_cut_without_encoding_it_again_gives_none(
    tmp_path: Path, sound: bool,
) -> None:
    mute = () if sound else ("-an",)
    dense, sparse = _filmed(tmp_path, *mute), _filmed(tmp_path, *mute, every=60)
    for whole in (dense, sparse, cut(dense, (0, 6))):
        assert read_back(await _clean(whole)), "or nothing is proved"
    (tmp_path / "sparse.mp4").write_bytes(sparse)
    ffmpeg("-ss", "4", "-t", "1", "-i", tmp_path / "sparse.mp4", "-c", "copy", tmp_path / "by.mp4")
    trimmed = {
        "by the tool": (tmp_path / "by.mp4").read_bytes(),
        "at its beginning": cut(dense, (2.5, 3.5)), "at its end": cut(dense, (0, 3.5)),
        "at both": cut(dense, (1.5, 2)), "in its middle": cut(dense, (0, 1.5), (4.5, 1.5)),
        # No packet is marked then: only their number tells.
        "just where a player can begin": cut(_filmed(tmp_path, *mute, "-bf", "0"), (3, 3)),
    }
    for how, film in trimmed.items():
        with pytest.raises(CannotBeMadeError):
            await _clean(film)
            pytest.fail(f"cut {how}")


async def test_sound_alone_or_a_streamed_film_that_was_cut_gives_none(
    tmp_path: Path,
) -> None:
    whole = _filmed(tmp_path)
    parts = cut(whole, (0, 3))
    # The pictures' own marks again, so that only sound is hidden.
    kept, short = cut(whole, (0, 6)), parts.rindex(b"elst")
    with pytest.raises(CannotBeMadeError):
        await _clean(kept[:short] + parts[short:short + 24] + kept[short + 24:])
    streamed = _filmed(tmp_path, "-movflags", "frag_keyframe+empty_moov+default_base_moof")
    assert b"moof" in streamed and read_back(await _clean(streamed))
    for shown in ((0, 3), (2, 2), (2, 0)):  # No length means up to the end.
        with pytest.raises(CannotBeMadeError):
            await _clean(cut(streamed, shown))


def _sound_index(film: bytes, kind: bytes) -> int:
    """Where a table of the film's sound begins, which is its second track."""
    return film.index(kind, film.index(b"soun"))


async def test_a_wrong_index_brings_no_other_bytes_in_as_sound(tmp_path: Path) -> None:
    film = android(tmp_path)
    place = film.rindex(b"InventedMake")
    sizes, chunks = _sound_index(film, b"stsz"), _sound_index(film, b"stco")
    # A piece of the sound is said to be where the phone's maker stands.
    for chunk in (0, 3):
        with pytest.raises(CannotBeMadeError):
            await _clean(_changed(film, chunks + 12 + 4 * chunk, place.to_bytes(4, "big")))
    with pytest.raises(CannotBeMadeError):  # One sample is said to reach far beyond itself.
        await _clean(_changed(film, sizes + 16 + 4 * 5, (4000).to_bytes(4, "big")))


async def test_a_broken_film_and_a_playlist_give_none(tmp_path: Path) -> None:
    whole = android(tmp_path)
    (tmp_path / "private.mp4").write_bytes(whole)
    playlist = f"""<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT2S"
 profiles="urn:mpeg:dash:profile:isoff-on-demand:2011"><Period><AdaptationSet mimeType="video/mp4">
<Representation id="0" bandwidth="1"><BaseURL>file:{tmp_path}/private.mp4</BaseURL>
</Representation></AdaptationSet></Period></MPD>""".encode()
    for broken in (whole[:len(whole) // 2], b"", b"\0\0\0\x18ftypmp42" + playlist, playlist):
        with pytest.raises((CannotBeMadeError, MakingFailedError)):
            await _clean(broken)


async def test_a_film_over_the_bound_is_not_begun_and_none_is_written_larger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    film = android(tmp_path)
    process, asked = small_copy_maker._answer_of, []

    async def _smaller(said: str, data: bytes, folder: str) -> bytes:
        asked.append(said)
        return await process(said.replace(str(limits.MOST_VIDEO_BYTES), "9999"), data, folder)

    monkeypatch.setattr(small_copy_maker, "_answer_of", _smaller)
    with pytest.raises(MakingFailedError):
        await _clean(film)
    monkeypatch.setattr(small_copy_maker, "MOST_VIDEO_BYTES", len(film) - 1)
    with pytest.raises(CannotBeMadeError):
        await _clean(film)
    assert len(asked) == 1


def _changed(film: bytes, at: int, new: bytes) -> bytes:
    return film[:at] + new + film[at + len(new):]


def _moved(film: bytes, by: int) -> bytes:
    """The film with its samples said to be `by` further on, for what is put before them."""
    at = film.find(b"stco")
    while at != -1:
        for one in range(at + 12, at + 12 + 4 * int.from_bytes(film[at + 8:at + 12], "big"), 4):
            film = _changed(
                film, one, (int.from_bytes(film[one:one + 4], "big") + by).to_bytes(4, "big"))
        at = film.find(b"stco", at + 4)
    return film


def _in_index(film: bytes, box: bytes) -> bytes:
    at = film.index(b"moov")
    size = int.from_bytes(film[at - 4:at], "big")
    longer = _changed(_moved(film, len(box)), at - 4, (size + len(box)).to_bytes(4, "big"))
    return longer[:at - 4 + size] + box + longer[at - 4 + size:]


def _run_together(film: bytes, many: int) -> bytes:
    """The film with nearly all of its first `many` samples of sound said to be the first one."""
    at = _sound_index(film, b"stsz") + 16
    whole = sum(int.from_bytes(film[n:n + 4], "big") for n in range(at, at + 4 * many, 4))
    return _changed(film, at, (whole - many + 1).to_bytes(4, "big")
                    + (1).to_bytes(4, "big") * (many - 1))


def _longer(film: bytes, kind: bytes, parents: tuple[bytes, ...]) -> bytes:
    """The film with words behind the numbers of its last box of a kind."""
    at, words = film.rindex(kind) - 4, b"Invented"
    end = at + int.from_bytes(film[at:at + 4], "big")
    film = _moved(film[:end] + words + film[end:], len(words))
    for one in (kind, *parents):
        at = film.rindex(one, 0, at + 8) - 4
        film = _changed(film, at, (int.from_bytes(
            film[at:at + 4], "big") + len(words)).to_bytes(4, "big"))
    return film


#: Every box of numbers, by where it stands.
_TABLE, _ENTRY = (b"stbl", b"minf", b"mdia", b"trak", b"moov"), (b"avc1", b"stsd")
NUMBERS = {
    b"mvhd": (b"moov",), b"tkhd": (b"trak", b"moov"), b"elst": (b"edts", b"trak", b"moov"),
    b"mdhd": (b"mdia", b"trak", b"moov"), b"vmhd": (b"minf", b"mdia", b"trak", b"moov"),
    b"smhd": (b"minf", b"mdia", b"trak", b"moov"), b"pasp": _ENTRY + _TABLE,
    **dict.fromkeys((b"stts", b"ctts", b"stss", b"stsc", b"stsz", b"stco", b"sdtp", b"sgpd",
                     b"sbgp"), _TABLE),
    b"btrt": (b"mp4a", b"stsd", *_TABLE),
}


@pytest.mark.parametrize("kind", NUMBERS, ids=bytes.decode)
async def test_a_box_of_numbers_with_words_behind_them_is_refused(
    tmp_path: Path, kind: bytes,
) -> None:
    # Only the encoder of HEVC says here which pictures nobody else needs.
    how = ("-c:v", "libx265", "-x265-params", "log-level=error") if kind == b"sdtp" else ()
    clean = await _clean(_filmed(tmp_path, *how))
    assert read_back(clean)
    with pytest.raises(UncleanError):
        read_back(_longer(clean, kind, NUMBERS[kind]))


async def test_a_film_whose_samples_are_all_of_one_size_is_read(tmp_path: Path) -> None:
    clean = await _clean(android(tmp_path, sound=False))
    at = clean.index(b"stsz") - 4
    end, many = at + int.from_bytes(clean[at:at + 4], "big"), int.from_bytes(
        clean[at + 16:at + 20], "big")
    sizes = [int.from_bytes(clean[n:n + 4], "big") for n in range(at + 20, end, 4)]
    media, most = clean.index(b"mdat") + 4, max(sizes) + 8
    units, start = [], media
    for size in sizes:  # Each is filled up with one more setup unit of nothing.
        unit = clean[start:start + size]
        units.append(unit + (most - size - 4).to_bytes(4, "big") + b"\x68" + bytes(
            most - size - 5))
        start += size
    saved = end - at - 20
    index = bytearray(clean[:at] + (20).to_bytes(4, "big") + b"stsz" + bytes(4)
                      + most.to_bytes(4, "big") + many.to_bytes(4, "big") + clean[end:media - 8])
    for kind in (b"stbl", b"minf", b"mdia", b"trak", b"moov"):
        box = index.index(kind) - 4
        index[box:box + 4] = (int.from_bytes(index[box:box + 4], "big") - saved).to_bytes(4, "big")
    chunks, runs = index.index(b"stco"), index.index(b"stsc")
    assert int.from_bytes(index[runs + 8:runs + 12], "big") == 1
    a_chunk = int.from_bytes(index[runs + 16:runs + 20], "big")
    for chunk in range(int.from_bytes(index[chunks + 8:chunks + 12], "big")):
        index[chunks + 12 + 4 * chunk:chunks + 16 + 4 * chunk] = (
            len(index) + 8 + chunk * a_chunk * most).to_bytes(4, "big")
    film = b"".join(units)
    assert read_back(bytes(index) + (len(film) + 8).to_bytes(4, "big") + b"mdat" + film)


#: Each puts one thing into a clean film that a camera, or another tool, may write there.
LEFT = {
    "a day of the film": lambda f: _changed(f, f.index(b"mvhd") + 8, DAY),
    "a day of a track": lambda f: _changed(f, f.index(b"tkhd") + 8, DAY),
    "a day of the pictures": lambda f: _changed(f, f.index(b"mdhd") + 8, DAY),
    "a language": lambda f: _changed(f, f.index(b"mdhd") + 24, b"\x15\xc7"),
    "a handler's name": lambda f: _changed(f, f.index(b"VideoHandler"), b"InventedMake"),
    "an encoder's name": lambda f: _changed(f, f.index(b"avc1", 40) + 46, b"\x08Invented"),
    "a maker's mark": lambda f: _changed(f, f.index(b"avc1", 40) + 16, b"appl"),
    "a sample too large for sound": lambda f: _run_together(f, 20),
    "a box in the index": lambda f: _in_index(f, b"\0\0\0\x10uuid" + b"Invented"),
    "words in the notes": lambda f: _changed(f, f.index(b"mdirappl") + 8, b"Inv"),
    "another track": lambda f: _in_index(f, f[f.index(b"trak") - 4:][:int.from_bytes(
        f[f.index(b"trak") - 4:f.index(b"trak")], "big")]),
    "a box behind the film": lambda f: f + b"\0\0\0\x10meta" + b"Invented",
    "bytes that are no box": lambda f: f + b"Inv",
    "a gap with words": lambda f: _moved(f, 16)[:f.index(b"mdat") - 4] + b"\0\0\0\x10free"
    + b"Invented" + f[f.index(b"mdat") - 4:],
    "bytes no sample has": lambda f: _changed(f, f.index(b"mdat") - 4, (int.from_bytes(
        f[f.index(b"mdat") - 4:f.index(b"mdat")], "big") + 8).to_bytes(4, "big")) + b"Invented",
    "a note among the pictures": lambda f: _changed(
        f, int.from_bytes(f[f.index(b"stco") + 12:f.index(b"stco") + 16], "big") + 4, b"\x06"),
    "a note in the setup": lambda f: _changed(f, f.index(b"avcC") + 4 + 8, b"\x06"),
}


@pytest.mark.parametrize("left", LEFT)
async def test_a_copy_with_anything_left_in_it_is_refused(tmp_path: Path, left: str) -> None:
    clean = await _clean(android(tmp_path))
    assert read_back(clean)
    dirty = LEFT[left](clean)
    assert dirty != clean
    with pytest.raises(UncleanError):
        read_back(dirty)


# -- who is given it --------------------------------------------------------------------------


async def test_a_shared_rooms_film_plays_from_its_clean_copy_alone(
    world: RoomsWorld, tmp_path: Path,
) -> None:
    film = iphone(tmp_path)
    await world.send(film, kind="video/quicktime")
    [before] = await world.items()
    detail = (await world.one(before["id"]))["payload"]
    assert (detail["full"], detail["withheld"]) == (None, "may_tell_where"), "not yet"
    await world.cleaned()
    [item] = await world.items()
    assert (item["width"], item["height"]) == (90, 160)
    assert item["seconds"] == pytest.approx(2, abs=0.15)
    detail = (await world.one(item["id"]))["payload"]
    [row] = (await world.films()).values()
    full = detail["full"]
    assert detail["withheld"] is None and full == {
        "key": full["key"], "hash": row.film_sha256, "media_type": "video/mp4", "size": row.size,
        "width": 90, "height": 160, "codecs": "hvc1.1.6.L30.90,mp4a.40.2"}
    status, sent, headers = await world.bytes(full["key"])
    assert (status, headers["Content-Type"], len(sent)) == (200, "video/mp4", full["size"])
    assert sent == world.blobs.blobs[row.film_sha256] != film
    assert not [said for said in (*SECRETS, DAY) if said in sent]
    asked = await world.http.get(f"/v1/files/blobs/{full['key']}", headers={
        **world._as("cy")["headers"], "Range": "bytes=10-19"})
    assert (asked.status, await asked.read()) == (206, sent[10:20])


async def test_a_film_that_gives_none_stays_a_still(world: RoomsWorld, tmp_path: Path) -> None:
    whole = android(tmp_path)
    await world.send(_of(tmp_path, "-c:v", "mjpeg"), kind="video/mp4", ago=1)
    await world.send(whole[:len(whole) // 2], kind="video/mp4", ago=2)
    await world.send(whole, kind="video/mp4", ago=3)
    for _ in range(limits.MOST_ATTEMPTS + 1):
        await world.cleaned()
        await world.hours_later()
    given = [(await world.one(item["id"]))["payload"] for item in await world.items()]
    assert [(one["full"] is None, one["withheld"]) for one in given] == [
        (True, "may_tell_where"), (True, "may_tell_where"), (False, None)]
    assert world.world.metrics.get("nora_clean_films_total", outcome="impossible") == 2
    assert world.world.metrics.get("nora_clean_films_total", outcome="failed") == 0
    assert sorted((row.state, row.attempts) for row in (await world.films()).values()) == [
        ("failed", limits.MOST_ATTEMPTS), ("failed", limits.MOST_ATTEMPTS), ("kept", 0)]
    assert world.world.metrics.get("nora_clean_films_total", outcome="made") == 1


async def test_a_film_over_the_bound_is_never_fetched(world: RoomsWorld, tmp_path: Path) -> None:
    message = await world.send(android(tmp_path), kind="video/mp4")
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == message).values(
            media_json=sa.func.regexp_replace(
                MESSAGES.c.media_json, '"size": *[0-9]+',
                f'"size": {limits.MOST_VIDEO_BYTES + 1}')))
    world.blobs.get = None
    await world.cleaned()
    [row] = (await world.films()).values()
    assert row.state == "failed"


async def test_whoever_views_one_of_two_rooms_gets_no_hint_of_the_other(
    world: RoomsWorld, tmp_path: Path,
) -> None:
    film = android(tmp_path)
    # Somebody in the unit who views only the other room: first nothing, then the same film there.
    world.scopes["dee"] = replace(
        scopes(FRIENDS), rooms=frozenset({DISCORD}), room_units={DISCORD: FRIENDS},
        direct_units=frozenset({FRIENDS}))
    empty = told(await world.list("dee"))
    await world.send(film, kind="video/mp4", ago=1)
    await world.copies()
    await world.cleaned()
    keys = await _keys(world)
    assert told(await world.list("dee")) == empty
    await _nowhere(world, keys, "dee")
    await world.send(film, kind="video/mp4", room=DISCORD, ago=2)
    [item] = await world.items("dee")
    alone = told(await world.one(item["id"], "dee"))
    assert ROOM[0] not in alone and keys["id"] not in alone
    await _nowhere(world, keys, "dee")
    full = (await world.one(item["id"], "dee"))["payload"]["full"]
    assert (await world.bytes(full["key"], "dee"))[0] == 200
    assert (await world.bytes(full["key"]))[0] == 404, "nor the first viewer of this one"


async def test_a_direct_rooms_film_is_left_as_it_is(world: RoomsWorld, tmp_path: Path) -> None:
    film = android(tmp_path)
    await world.send(film, by="cy", room=DIRECT["cy"], kind="video/mp4", ago=1)
    await world.cleaned()
    assert await world.films() == {}, "its holder has the original"
    # The same film in a shared room changes nothing here, and is the clean one there.
    await world.send(film, kind="video/mp4", ago=2)
    await world.cleaned()
    [direct, shared] = [(await world.one(item["id"]))["payload"] for item in await world.items()]
    assert direct["full"]["codecs"] is None
    assert (await world.bytes(direct["full"]["key"]))[1] == film
    clean = (await world.bytes(shared["full"]["key"]))[1]
    assert clean != film and read_back(clean)


# -- it goes with its original ----------------------------------------------------------------


@pytest.mark.parametrize("end", ENDS)
async def test_a_clean_film_goes_with_its_original_by_every_path(
    world: RoomsWorld, tmp_path: Path, end: str,
) -> None:
    message = await world.send(android(tmp_path), kind="video/mp4")
    await world.copies()
    await world.cleaned()
    keys = await _keys(world)
    [row] = (await world.films()).values()
    await getattr(world, end)(message)
    await _nowhere(world, keys)  # At once, before anything is deleted.
    await world.cleaned()
    await world.hours_later()
    await world.cleaned(making=False)
    assert await world.films() == {}
    assert row.film_sha256 not in world.blobs.blobs


async def test_a_clean_film_stays_while_another_room_shows_it(
    world: RoomsWorld, tmp_path: Path,
) -> None:
    _view(world, DISCORD)
    film = android(tmp_path)
    first = await world.send(film, kind="video/mp4", ago=1)
    second = await world.send(film, kind="video/mp4", room=DISCORD, ago=2)
    await world.send(film, by="cy", room=DIRECT["cy"], kind="video/mp4", ago=3)
    await world.cleaned()
    await world.expired(first)
    await world.cleaned()
    [row] = (await world.films()).values()
    assert row.state == "kept"
    # A direct room that still has the film keeps no clean one of it.
    await world.expired(second)
    await world.cleaned()
    await world.hours_later()
    await world.cleaned()
    assert await world.films() == {} and row.film_sha256 not in world.blobs.blobs


@pytest.mark.parametrize(("room", "raw"), [
    (ROOM, {"dataMessage": {"expiresInSeconds": 60}}), (ROOM, {"dataMessage": {"viewOnce": True}}),
    (WHATSAPP, {"id": "from before the bridge said so"}),
])
async def test_none_is_made_of_what_was_meant_to_vanish(
    world: RoomsWorld, tmp_path: Path, room: tuple[str, str], raw: dict[str, Any],
) -> None:
    _view(world, room)
    message = await world.send(android(tmp_path), kind="video/mp4", room=room, raw=raw)
    await world.cleaned()
    assert await world.films() == {} and await world.items() == []
    async with world.engine.connect() as conn:
        graph_id = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == message))
    built = encode_cursor({"v": 1, "a": graph_id, "n": 1, "s": "full"})
    assert (await world.bytes(built))[0] == 404


async def test_the_running_nora_makes_both_kinds_and_one_never_stops_the_other(
    world: RoomsWorld, tmp_path: Path,
) -> None:
    for n in range(FILMS_A_TICK + 1):  # Bytes behind the film make each another.
        await world.send(android(tmp_path) + _box(b"free", bytes([n])), kind="video/mp4", ago=n + 1)
    loop = media_wire.small_copies(
        world.engine, blobs=world.blobs, social_off=world.access.social_off_ids,
        metrics=world.world.metrics, making=True)
    ticks = 0

    async def _twice(_seconds: float) -> None:
        nonlocal ticks
        ticks += 1
        if ticks == 2:
            raise asyncio.CancelledError

    async def _down(*, limit: int) -> Any:
        raise ConnectionError

    loop._sleep, loop._store.without_copy = _twice, _down
    with pytest.raises(asyncio.CancelledError):
        await loop.run()
    assert await world.small() == {}
    # Few in one tick, because the small copies wait for them.
    assert [row.state for row in (await world.films()).values()] == ["kept"] * FILMS_A_TICK
    assert world.world.metrics.get("nora_clean_films_total", outcome="made") == FILMS_A_TICK
    assert world.world.metrics.get("nora_small_copies_total", outcome="made") == 0
    assert world.world.metrics.get("nora_errors_total", stage="media_copies") == 1


async def test_a_room_is_told_when_a_film_of_its_can_be_played(
    world: RoomsWorld, heard: _Heard, tmp_path: Path,
) -> None:
    film = android(tmp_path)
    await world.send(film, kind="video/mp4")
    await world.send(film, by="cy", room=DIRECT["cy"], kind="video/mp4")
    await _published(world, heard)
    await world.cleaned()
    # The holder of a direct room that has the same film is told too, and reads what they had.
    assert _told(FRIENDS, *ROOM) in await _published(world, heard)
    await world.cleaned()
    assert await _published(world, heard) == [], "once"
