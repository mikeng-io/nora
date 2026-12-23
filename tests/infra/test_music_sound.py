"""A song's sound, made from the real track source's stream by real ffmpeg: fetched only from hosts
it serves from, checked on every redirect, asked for afresh when refused, capped in length and
bytes, and measured for its loudness and where it is first and last heard."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from nora.infra.blocking import NoThreadFreeError
from nora.infra.music.ytdlp_source import YtDlpSource
from nora.music import wire
from nora.music.adapters.sound import MOST_BYTES, SourceSounds
from nora.music.app.fetching import Fetching
from nora.music.domain.model import BANDS, LONGEST_SECONDS
from nora.music.domain.ports import Made, NotMade

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
LOCATOR = "https://www.youtube.com/watch?v=aaaaaaaaaaa"


class _Extractor:
    """Answers every address with one track whose stream is `stream`, as yt-dlp would."""

    def __init__(self, stream: str, seconds: int = 7) -> None:
        self.stream, self.seconds, self.calls = stream, seconds, 0

    def extract_info(self, target: str, *, download: bool) -> dict[str, Any]:
        self.calls += 1
        return {"id": "aaaaaaaaaaa", "title": "Paper Boats", "duration": self.seconds,
                "url": self.stream}


class _Local(YtDlpSource):
    """The real track source, whose stream host is the local server, never its `/forbidden`."""

    def __init__(self, extractor: _Extractor, allowed: str) -> None:
        super().__init__(extractor=extractor, flat_extractor=extractor)
        self._allowed = allowed

    def streams_from(self, url: str) -> bool:
        return url.startswith(self._allowed) and "/forbidden" not in url


def _source(stream: str, allowed: str, seconds: int = 7) -> tuple[_Local, _Extractor]:
    extractor = _Extractor(stream, seconds)
    return _Local(extractor, allowed), extractor


def _tones(path: Path, *parts: str) -> None:
    """Writes `parts`, lavfi sources in turn: Opus in WebM or AAC in M4A, by the path."""
    codec = ["aac", "-b:a", "128k"] if path.suffix == ".m4a" else ["libopus"]
    inputs = [arg for part in parts for arg in ("-f", "lavfi", "-i", part)]
    joined = "".join(f"[{i}]" for i in range(len(parts)))
    subprocess.run(  # noqa: S603 — a fixed command over generated inputs
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex",
         f"{joined}concat=n={len(parts)}:v=0:a=1", "-c:a", *codec, str(path)], check=True)


def _packets(path: Path) -> str:
    """The sound's own packets, whatever they are wrapped in."""
    return subprocess.run(  # noqa: S603 — a fixed command over a generated file
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a", "-c", "copy", "-f", "md5", "-"],
        check=True, capture_output=True, text=True).stdout


def _codec(path: Path) -> str:
    return subprocess.run(  # noqa: S603 — a fixed command over a generated file
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,profile", "-of",
         "csv=p=0", str(path)], check=True, capture_output=True, text=True).stdout.strip()


async def _serve(aiohttp_server: Any, body: bytes = b"", *, refuse: bool = False,
                 length: int | None = None) -> tuple[Any, dict[str, int]]:
    asked: dict[str, int] = {}

    async def _handle(request: web.Request) -> web.StreamResponse:
        asked[request.path] = asked.get(request.path, 0) + 1
        if request.path == "/hop":
            raise web.HTTPFound("/song")
        if request.path == "/away":
            raise web.HTTPFound("/forbidden/song")
        if refuse:
            raise web.HTTPForbidden()
        headers = {"Content-Length": str(length)} if length is not None else {}
        return web.Response(body=body, headers=headers)

    app = web.Application()
    app.router.add_get("/{tail:.*}", _handle)
    return await aiohttp_server(app), asked


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["webm", "m4a"])
async def test_a_sound_is_made_playable_and_measured_where_it_is_heard(
    aiohttp_server: Any, tmp_path: Path, kind: str,
) -> None:
    source, sent = tmp_path / f"source.{kind}", tmp_path / "sent.m4a"
    _tones(source, "anullsrc=r=48000:cl=mono:d=1", "sine=frequency=60:duration=2",
           "anullsrc=r=48000:cl=mono:d=0.5", "sine=frequency=7000:duration=2",
           "anullsrc=r=48000:cl=mono:d=1.5")
    server, asked = await _serve(aiohttp_server, source.read_bytes())
    base = str(server.make_url("/"))
    async with aiohttp.ClientSession() as session:
        made = await SourceSounds(_source(f"{base}hop", base)[0], session).make(LOCATOR)
    assert isinstance(made, Made)
    assert asked == {"/hop": 1, "/song": 1}
    assert made.data[4:8] == b"ftyp"
    assert made.sounds_from == pytest.approx(1.0, abs=0.1)
    assert made.sounds_to == pytest.approx(5.5, abs=0.1)
    n = len(BANDS)
    low = [made.levels[f * n] for f in range(25 * 1 + 5, 25 * 3 - 5)]
    high = [made.levels[f * n + 7] for f in range(25 * 1 + 5, 25 * 3 - 5)]
    assert min(low) > 200 and max(high) < 30
    sent.write_bytes(made.data)
    assert _codec(sent) == "aac,LC"
    # What every phone plays already is sent as it came, and nothing else is.
    assert (_packets(sent) == _packets(source)) is (kind == "m4a")
    assert made.data.index(b"moov") < made.data.index(b"mdat")


@needs_ffmpeg
@pytest.mark.parametrize("says", [
    None, "echo aac,HE-AAC", "echo aac,LC; exit 1", "sleep 4; echo aac,LC"])
async def test_a_sound_not_known_to_be_what_every_phone_plays_is_converted(
    aiohttp_server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, says: str | None,
) -> None:
    source, sent, probe = (tmp_path / n for n in ("source.m4a", "sent.m4a", "ffprobe"))
    if says is not None:
        probe.write_text(f"#!/bin/sh\n{says}\n")
        probe.chmod(0o755)
    monkeypatch.setattr("nora.music.adapters.sound._PROBE_SECONDS", 1.0)
    _tones(source, "sine=frequency=440:duration=2")
    server, _ = await _serve(aiohttp_server, source.read_bytes())
    base = str(server.make_url("/"))
    async with aiohttp.ClientSession() as session:
        made = await SourceSounds(_source(f"{base}song", base)[0], session,
                                  ffprobe=str(probe)).make(LOCATOR)
    assert isinstance(made, Made)
    sent.write_bytes(made.data)
    assert _codec(sent) == "aac,LC" and _packets(sent) != _packets(source)


@needs_ffmpeg
async def test_what_was_fetched_cannot_name_another_file_to_look_at(tmp_path: Path) -> None:
    _tones(tmp_path / "other.m4a", "sine=frequency=440:duration=1")
    fetched = tmp_path / "source"
    fetched.write_text("ffconcat version 1.0\nfile other.m4a\n")
    sounds = SourceSounds(_source("", "")[0])
    assert await sounds._plays_as_is(tmp_path / "other.m4a")
    assert not await sounds._plays_as_is(fetched)


async def test_the_music_pages_fetching_asks_for_the_aac(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[Fetching] = []

    async def _once(self: Fetching, *, interval_seconds: float) -> None:
        built.append(self)

    monkeypatch.setattr(Fetching, "run", _once)
    await wire.fetching(object(), blobs=None).run()
    asked = built[0]._maker._tracks._extractor._build()  # type: ignore[attr-defined]
    assert "mp4a.40.2" in asked.params["format"]


@needs_ffmpeg
async def test_a_sound_silent_throughout_keeps_its_whole_length(
    aiohttp_server: Any, tmp_path: Path,
) -> None:
    source = tmp_path / "silence.webm"
    _tones(source, "anullsrc=r=48000:cl=mono:d=3")
    server, _ = await _serve(aiohttp_server, source.read_bytes())
    base = str(server.make_url("/"))
    async with aiohttp.ClientSession() as session:
        made = await SourceSounds(_source(f"{base}song", base)[0], session).make(LOCATOR)
    assert isinstance(made, Made)
    assert (made.sounds_from, made.sounds_to) == (0.0, pytest.approx(3.0, abs=0.1))


async def test_a_stream_is_fetched_in_ranges_and_put_together_again(
    aiohttp_server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    body, asked = bytes(range(250)), []

    async def _ranges(request: web.Request) -> web.Response:
        asked.append(request.headers.get("Range"))
        part = request.http_range
        first, last = part.start or 0, min(part.stop or 250, 250)
        if request.path == "/whole" and first:
            return web.Response(body=body)
        return web.Response(status=206, body=body[first:last], headers={
            "Content-Range": f"bytes {first}-{last - 1}/250"})

    app = web.Application()
    app.router.add_get("/{tail:.*}", _ranges)
    base = str((await aiohttp_server(app)).make_url("/"))
    monkeypatch.setattr("nora.music.adapters.sound._RANGE", 100)
    async with aiohttp.ClientSession() as session:
        sounds = SourceSounds(_source(f"{base}song", base)[0], session)
        assert await sounds._fetch(f"{base}song", tmp_path / "song") == "ok"
        assert (tmp_path / "song").read_bytes() == body
        assert asked == ["bytes=0-99", "bytes=100-199", "bytes=200-299"]
        # A source that forgets the range half way gives nothing usable.
        assert await sounds._fetch(f"{base}whole", tmp_path / "whole") == "failed"


async def test_an_ffmpeg_that_was_killed_says_nothing_about_the_song(
    aiohttp_server: Any, tmp_path: Path,
) -> None:
    killed = tmp_path / "ffmpeg"
    killed.write_text("#!/bin/sh\nkill -9 $$\n")
    killed.chmod(0o755)
    server, _ = await _serve(aiohttp_server, b"x" * 64)
    base = str(server.make_url("/"))
    async with aiohttp.ClientSession() as session:
        made = await SourceSounds(_source(f"{base}song", base)[0], session,
                                  ffmpeg=str(killed)).make(LOCATOR)
    assert made == NotMade(never=False)


async def test_a_redirect_to_a_host_the_source_does_not_serve_from_is_never_followed(
    aiohttp_server: Any,
) -> None:
    server, asked = await _serve(aiohttp_server, b"x" * 64)
    base = str(server.make_url("/"))
    async with aiohttp.ClientSession() as session:
        made = await SourceSounds(_source(f"{base}away", base)[0], session).make(LOCATOR)
    assert made == NotMade(never=True)
    assert asked == {"/away": 1}


async def test_a_refused_address_is_asked_for_afresh_three_times_and_then_later(
    aiohttp_server: Any,
) -> None:
    server, asked = await _serve(aiohttp_server, refuse=True)
    base = str(server.make_url("/"))
    tracks, extractor = _source(f"{base}song", base)
    async with aiohttp.ClientSession() as session:
        made = await SourceSounds(tracks, session).make(LOCATOR)
    assert (made, extractor.calls, asked) == (NotMade(never=False), 3, {"/song": 3})


async def test_a_song_too_long_or_a_stream_too_heavy_can_never_be_had(
    aiohttp_server: Any,
) -> None:
    server, asked = await _serve(aiohttp_server, b"x" * 16, length=MOST_BYTES + 1)
    base = str(server.make_url("/"))
    async with aiohttp.ClientSession() as session:
        too_long = await SourceSounds(_source(f"{base}long", base, LONGEST_SECONDS + 1)[0],
                                      session).make(LOCATOR)
        too_heavy = await SourceSounds(_source(f"{base}song", base)[0], session).make(LOCATOR)
    assert (too_long, too_heavy) == (NotMade(never=True), NotMade(never=True))
    assert "/long" not in asked


class _Results(_Extractor):
    """Answers a search for words with mixes of two hours, and one for short songs with songs."""

    def __init__(self, plain: list[int], short: list[int]) -> None:
        super().__init__("")
        self.plain, self.short = plain, short
        self.asked: list[str] = []

    def extract_info(self, target: str, *, download: bool) -> dict[str, Any]:
        self.asked.append(target)
        lengths = self.plain if target.startswith("ytsearch") else self.short
        kind = "p" if target.startswith("ytsearch") else "s"
        return {"entries": [{"id": f"{kind}{n:010d}", "title": f"{kind}{n}", "duration": seconds}
                            for n, seconds in enumerate(lengths)]}


@pytest.mark.parametrize(("plain", "short", "found", "asked"), [
    ([7200] * 6, [240, 7200, 300], ["s0", "s2"], 2),
    ([200, 7200, 210, 220, 230], [240], ["p0", "p2", "p3", "p4"], 1),
])
async def test_words_that_find_only_long_mixes_are_asked_again_for_what_is_as_long_as_a_song(
    plain: list[int], short: list[int], found: list[str], asked: int,
) -> None:
    results = _Results(plain, short)
    source = YtDlpSource(extractor=results, flat_extractor=results)
    async with aiohttp.ClientSession() as session:
        songs = await SourceSounds(source, session).find("bossa & nova", 16)
    assert [s.title for s in songs] == found
    assert len(results.asked) == asked
    # What was typed stays words, whatever it holds.
    assert all(t == "ytsearch16:bossa & nova" or t.endswith("search_query=bossa+%26+nova")
               for t in results.asked)


async def test_a_search_keeps_what_its_first_ask_found_when_no_thread_is_free_for_the_second(
) -> None:
    results = _Results([200, 7200], [240])

    async def once(work: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        if results.asked:
            raise NoThreadFreeError
        return work(*args, **kwargs)

    source = YtDlpSource(extractor=results, flat_extractor=results, run=once)
    async with aiohttp.ClientSession() as session:
        songs = await SourceSounds(source, session).find("bossa nova", 16)
        assert [s.title for s in songs] == ["p0"]
        with pytest.raises(NoThreadFreeError):
            await SourceSounds(source, session).find("bossa nova", 16)
