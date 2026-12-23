"""Songs from the track source, their sound and their pictures. Every outside address is the
track source's: a sound is fetched from the stream address it resolved, its host checked on every
redirect, and ffmpeg reads only the file it was written to; a picture from its one picture host,
no redirect followed. Nothing a person typed reaches either as an
option, and no word, link, title or source id is logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import tempfile
from array import array
from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urljoin

import aiohttp

from nora.domain.ports import ResolvedTrack
from nora.infra.blocking import NoThreadFreeError
from nora.music.domain.model import BANDS, LONGEST_SECONDS, FoundTrack, heard, levels
from nora.music.domain.ports import Made, NotMade

log = logging.getLogger("nora.music.sound")

#: The most a fetched stream or a made sound may weigh: a song of the longest length is ~20 MB.
MOST_BYTES = 64 * 1024 * 1024
_REDIRECTS = 5
#: Fewer songs than this for some words, and the source is asked once more for short ones.
_ENOUGH = 4
#: How many times a stream address the source refused is asked for again, each a fresh one.
_REFUSALS = 3
_RANGE = 10 * 1024 * 1024
_FETCH = aiohttp.ClientTimeout(total=60, sock_connect=10, sock_read=20)
_ENCODE_SECONDS = 100.0
_PROBE_SECONDS = 10.0
_PER_SECOND = 22_050
#: How many times a second each band's power reaches Python; ffmpeg averages it down.
POWER_RATE = 500
_INPUT_GUARD = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska")

#: The most a picture may weigh, and how many are kept in memory; one is usually ~10 KB.
MOST_PICTURE_BYTES = 128 * 1024
PICTURES_KEPT = 200
#: How many are fetched at once: a host that hangs must not take the connections sign-in uses.
PICTURES_AT_ONCE = 16
_PICTURE_FETCH = aiohttp.ClientTimeout(total=8)
_JPEG = b"\xff\xd8\xff"

Fetched = Literal["ok", "refused", "never", "failed"]


class Tracks(Protocol):
    """The track source's part this uses."""

    async def resolve(self, *, query_or_url: str) -> Sequence[ResolvedTrack]: ...

    async def search(
        self, *, words: str, limit: int, short: bool = False,
    ) -> Sequence[ResolvedTrack]: ...

    async def related(self, *, locator: str) -> Sequence[ResolvedTrack]: ...

    async def refresh_session(self) -> None: ...

    def streams_from(self, url: str) -> bool: ...

    def picture_at(self, locator: str) -> str | None: ...


def _found(track: ResolvedTrack) -> FoundTrack | None:
    seconds = track.duration_seconds
    if not seconds or seconds <= 0:
        return None
    return FoundTrack(locator=track.locator, title=track.title, by=track.by,
                      seconds=int(seconds))


#: One named channel per band and one for the whole sound: a layout of nine needs its names.
_LAYOUT = "FL+FR+FC+LFE+BL+BR+SL+SR+TC"
_WHOLE = len(BANDS)


def _filters(*, encoded: bool) -> str:
    n = _WHOLE + 1
    names = "".join(f"[b{i}]" for i in range(n))
    passes = [f"bandpass=f={hz}:width_type=q:width=1.4," for hz in BANDS] + [""]
    powers = ";".join(f"[b{i}]{band}asplit=2[x{i}][y{i}];"
                      f"[x{i}][y{i}]amultiply,aresample={POWER_RATE}[p{i}]"
                      for i, band in enumerate(passes))
    joined = "".join(f"[p{i}]" for i in range(n))
    split = "[0:a:0]asplit=2[o][m];[m]" if encoded else "[0:a:0]"
    return (f"{split}aresample={_PER_SECOND},"
            f"aformat=sample_fmts=flt:channel_layouts=mono,asplit={n}{names};"
            f"{powers};{joined}join=inputs={n}:channel_layout={_LAYOUT}[p]")


def probe_command(ffprobe: str, source: Path) -> list[str]:
    """Says the codec and profile of the source's sound."""
    return [ffprobe, "-v", "error", *_INPUT_GUARD, "-select_streams", "a:0",
            "-show_entries", "stream=codec_name,profile", "-of", "csv=p=0", str(source)]


def encode_command(ffmpeg: str, source: Path, target: Path, *, as_is: bool) -> list[str]:
    """One ffmpeg run: the sound as AAC in MP4, which every phone plays, and each band's power.
    `as_is` for a sound that is such AAC already: made again it would be larger and no better."""
    sound = (["-map", "0:a:0", "-c:a", "copy"] if as_is else
             ["-map", "[o]", "-c:a", "aac", "-aac_coder", "fast", "-b:a", "160k"])
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *_INPUT_GUARD,
            "-t", str(LONGEST_SECONDS), "-i", str(source),
            "-filter_complex", _filters(encoded=not as_is),
            *sound, "-vn", "-movflags", "+faststart",
            "-f", "mp4", str(target), "-map", "[p]", "-f", "f32le", "pipe:1"]


def band_power(raw: bytes) -> list[array[float]]:
    """Each band's power and the whole sound's, from the interleaved 32-bit floats ffmpeg
    wrote."""
    samples = array("f")
    samples.frombytes(raw[: len(raw) - len(raw) % 4])
    if sys.byteorder != "little":
        samples.byteswap()
    n = _WHOLE + 1
    return [samples[b::n] for b in range(n)]


def _whole(got: aiohttp.ClientResponse) -> int | None:
    """How long the whole stream is, from an answer with all of it or one range."""
    if got.status == 200:
        return got.content_length
    whole = got.headers.get("Content-Range", "").rpartition("/")[2]
    return int(whole) if whole.isdecimal() else None


def _made(target: Path) -> bytes | None:
    return target.read_bytes() if target.exists() else None


class SourceSounds:
    """Satisfies `nora.music.domain.ports.SongSource` and `SoundMaker` over the track source.
    Without a session it only finds songs."""

    def __init__(
        self, tracks: Tracks, session: aiohttp.ClientSession | None = None, *,
        ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
    ) -> None:
        self._tracks = tracks
        self._session = session
        self._ffmpeg, self._ffprobe = ffmpeg, ffprobe
        self._pictures: OrderedDict[str, bytes] = OrderedDict()
        self._fetching_pictures = asyncio.Semaphore(PICTURES_AT_ONCE)

    async def find(self, words: str, limit: int) -> Sequence[FoundTrack]:
        if words.startswith(("http://", "https://")):
            found = await self._tracks.resolve(query_or_url=words)
        else:
            found = await self._tracks.search(words=words, limit=limit)
            songs = {t.locator for t in found if 0 < (t.duration_seconds or 0) <= LONGEST_SECONDS}
            if len(songs) < _ENOUGH:
                # Broad words find mixes of hours, so what is as long as a song is asked for.
                more: Sequence[ResolvedTrack] = ()
                with contextlib.suppress(NoThreadFreeError):  # the first answer still stands
                    more = await self._tracks.search(words=words, limit=limit, short=True)
                found = [*found, *(t for t in more if t.locator not in songs)]
        kept = [f for f in map(_found, found) if f is not None and f.seconds <= LONGEST_SECONDS]
        return kept[:limit]

    async def like(self, locator: str) -> Sequence[FoundTrack]:
        return [f for f in map(_found, await self._tracks.related(locator=locator)) if f]

    async def picture(self, locator: str) -> bytes | None:
        """Kept in memory once fetched, so a list opened again asks the source for nothing."""
        kept = self._pictures.get(locator)
        if kept is not None:
            self._pictures.move_to_end(locator)
            return kept
        url = self._tracks.picture_at(locator)
        data = await self._fetch_picture(url) if url else None
        if data is not None:
            self._pictures[locator] = data
            if len(self._pictures) > PICTURES_KEPT:
                self._pictures.popitem(last=False)
        return data

    async def _fetch_picture(self, url: str) -> bytes | None:
        if self._session is None:
            return None
        try:
            async with self._fetching_pictures, self._session.get(
                url, allow_redirects=False, timeout=_PICTURE_FETCH,
            ) as got:
                # For a song without one, the source answers 404 with a grey picture.
                if got.status != 200:
                    return None
                data = bytearray()
                async for part in got.content.iter_chunked(1 << 14):
                    data += part
                    if len(data) > MOST_PICTURE_BYTES:
                        return None
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.warning("music picture not fetched: %s", type(exc).__name__)
            return None
        return bytes(data) if data.startswith(_JPEG) else None

    async def make(self, locator: str) -> Made | NotMade:
        for _ in range(_REFUSALS):
            resolved = await self._tracks.resolve(query_or_url=locator)
            track = resolved[0] if resolved else None
            if track is None or not track.stream_url:
                return NotMade(never=False)
            if not track.duration_seconds or track.duration_seconds > LONGEST_SECONDS:
                return NotMade(never=True)
            with tempfile.TemporaryDirectory(prefix="nora-music-") as scratch:
                source = Path(scratch) / "source"
                fetched = await self._fetch(track.stream_url, source)
                if fetched == "refused":
                    # The source now and then refuses an address it just gave; a fresh one works.
                    await self._tracks.refresh_session()
                    continue
                if fetched != "ok":
                    return NotMade(never=fetched == "never")
                return await self._encode(source, Path(scratch) / "sound.m4a")
        return NotMade(never=False)

    async def _fetch(self, url: str, into: Path) -> Fetched:
        """The stream in ranges: asked for whole, the source gives it only as fast as it plays."""
        if self._session is None:
            return "failed"
        size = hops = 0
        try:
            with into.open("wb") as out:
                while self._tracks.streams_from(url):
                    asked = {"Range": f"bytes={size}-{size + _RANGE - 1}"}
                    async with self._session.get(
                        url, headers=asked, allow_redirects=False, timeout=_FETCH,
                    ) as got:
                        if got.status in (301, 302, 303, 307, 308):
                            hops += 1
                            if hops > _REDIRECTS:
                                return "never"
                            url = urljoin(url, got.headers.get("Location", ""))
                            continue
                        if got.status == 403:
                            return "refused"
                        # A whole answer to a later range would be written after what is there.
                        if got.status != 206 and (got.status != 200 or size):
                            return "failed"
                        whole, before = _whole(got), size
                        if (whole or 0) > MOST_BYTES:
                            return "never"
                        async for part in got.content.iter_chunked(1 << 16):
                            size += len(part)
                            if size > MOST_BYTES:
                                return "never"
                            out.write(part)
                    if size == before:
                        return "failed"
                    if got.status == 200 or whole is None or size >= whole:
                        return "ok"
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.warning("music stream not fetched: %s", type(exc).__name__)
            return "failed"
        return "never"

    async def _plays_as_is(self, source: Path) -> bool:
        """Whether the sound is AAC-LC. Not known, it is not, and is made so."""
        try:
            run = await asyncio.create_subprocess_exec(
                *probe_command(self._ffprobe, source), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            return False
        try:
            said, _ = await asyncio.wait_for(run.communicate(), _PROBE_SECONDS)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                run.kill()
            await run.wait()
            return False
        return run.returncode == 0 and said.strip() == b"aac,LC"

    async def _encode(self, source: Path, target: Path) -> Made | NotMade:
        as_is = await self._plays_as_is(source)
        run = await asyncio.create_subprocess_exec(
            *encode_command(self._ffmpeg, source, target, as_is=as_is),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            raw, _ = await asyncio.wait_for(run.communicate(), _ENCODE_SECONDS)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                run.kill()
            await run.wait()
            log.warning("music sound not made: ffmpeg ran past %ss", _ENCODE_SECONDS)
            return NotMade(never=False)
        data = await asyncio.to_thread(_made, target) if run.returncode == 0 else None
        if data is None:
            # It may have been killed or the disk full, which says nothing about the song.
            log.warning("music sound not made: ffmpeg exited %s", run.returncode)
            return NotMade(never=False)
        if not data or len(data) > MOST_BYTES:
            return NotMade(never=True)
        power = band_power(raw)
        loudness = await asyncio.to_thread(levels, power[:_WHOLE], POWER_RATE)
        sounds_from, sounds_to = await asyncio.to_thread(heard, power[_WHOLE], POWER_RATE)
        return Made(data=data, levels=loudness, sounds_from=sounds_from, sounds_to=sounds_to)
