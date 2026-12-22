"""Songs from the track source, and their sound. Every outside address is the track source's: the
bytes are fetched from the stream address it resolved, its host checked on every redirect, and
ffmpeg reads only the file they were written to. Nothing a person typed reaches either as an
option, and no word, link, title or source id is logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import tempfile
from array import array
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urljoin

import aiohttp

from nora.domain.ports import ResolvedTrack
from nora.music.domain.model import BANDS, LONGEST_SECONDS, FoundTrack, heard, levels
from nora.music.domain.ports import Made, NotMade

log = logging.getLogger("nora.music.sound")

#: The most a fetched stream or a made sound may weigh: a song of the longest length is ~20 MB.
MOST_BYTES = 64 * 1024 * 1024
_REDIRECTS = 5
#: How many times a stream address the source refused is asked for again, each a fresh one.
_REFUSALS = 3
_FETCH = aiohttp.ClientTimeout(total=300, sock_connect=20, sock_read=60)
_ENCODE_SECONDS = 300.0
_PER_SECOND = 22_050
#: How many times a second each band's power reaches Python; ffmpeg averages it down.
POWER_RATE = 500
_INPUT_GUARD = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska")

Fetched = Literal["ok", "refused", "never", "failed"]


class Tracks(Protocol):
    """The track source's part this uses."""

    async def resolve(self, *, query_or_url: str) -> Sequence[ResolvedTrack]: ...

    async def search(self, *, words: str, limit: int) -> Sequence[ResolvedTrack]: ...

    async def related(self, *, locator: str) -> Sequence[ResolvedTrack]: ...

    async def refresh_session(self) -> None: ...

    def streams_from(self, url: str) -> bool: ...


def _found(track: ResolvedTrack) -> FoundTrack | None:
    seconds = track.duration_seconds
    if not seconds or seconds <= 0:
        return None
    return FoundTrack(locator=track.locator, title=track.title, by=track.by,
                      seconds=int(seconds))


#: One named channel per band and one for the whole sound: a layout of nine needs its names.
_LAYOUT = "FL+FR+FC+LFE+BL+BR+SL+SR+TC"
_WHOLE = len(BANDS)


def _filters() -> str:
    n = _WHOLE + 1
    names = "".join(f"[b{i}]" for i in range(n))
    passes = [f"bandpass=f={hz}:width_type=q:width=1.4," for hz in BANDS] + [""]
    powers = ";".join(f"[b{i}]{band}aeval=val(0)*val(0):c=same,aresample={POWER_RATE}[p{i}]"
                      for i, band in enumerate(passes))
    joined = "".join(f"[p{i}]" for i in range(n))
    return (f"[0:a:0]asplit=2[o][m];[m]aresample={_PER_SECOND},"
            f"aformat=sample_fmts=flt:channel_layouts=mono,asplit={n}{names};"
            f"{powers};{joined}join=inputs={n}:channel_layout={_LAYOUT}[p]")


def encode_command(ffmpeg: str, source: Path, target: Path) -> list[str]:
    """One ffmpeg run: the sound as AAC in MP4, which every phone plays, and each band's power."""
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *_INPUT_GUARD,
            "-t", str(LONGEST_SECONDS), "-i", str(source), "-filter_complex", _filters(),
            "-map", "[o]", "-vn", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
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


def _made(target: Path) -> bytes | None:
    return target.read_bytes() if target.exists() else None


class SourceSounds:
    """Satisfies `nora.music.domain.ports.SongSource` and `SoundMaker` over the track source."""

    def __init__(
        self, tracks: Tracks, session: aiohttp.ClientSession, *, ffmpeg: str = "ffmpeg",
    ) -> None:
        self._tracks = tracks
        self._session = session
        self._ffmpeg = ffmpeg

    async def find(self, words: str, limit: int) -> Sequence[FoundTrack]:
        if words.startswith(("http://", "https://")):
            found = await self._tracks.resolve(query_or_url=words)
        else:
            found = await self._tracks.search(words=words, limit=limit)
        return [f for f in map(_found, found) if f is not None][:limit]

    async def like(self, locator: str) -> Sequence[FoundTrack]:
        return [f for f in map(_found, await self._tracks.related(locator=locator)) if f]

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
        try:
            for _ in range(_REDIRECTS + 1):
                if not self._tracks.streams_from(url):
                    return "never"
                async with self._session.get(url, allow_redirects=False, timeout=_FETCH) as got:
                    if got.status in (301, 302, 303, 307, 308):
                        url = urljoin(url, got.headers.get("Location", ""))
                        continue
                    if got.status == 403:
                        return "refused"
                    if got.status not in (200, 206):
                        return "failed"
                    if (got.content_length or 0) > MOST_BYTES:
                        return "never"
                    return await self._write(got, into)
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.warning("music stream not fetched: %s", type(exc).__name__)
            return "failed"
        return "never"

    async def _write(self, got: aiohttp.ClientResponse, into: Path) -> Fetched:
        size = 0
        with into.open("wb") as out:
            async for part in got.content.iter_chunked(1 << 16):
                size += len(part)
                if size > MOST_BYTES:
                    return "never"
                out.write(part)
        return "ok" if size else "failed"

    async def _encode(self, source: Path, target: Path) -> Made | NotMade:
        run = await asyncio.create_subprocess_exec(
            *encode_command(self._ffmpeg, source, target),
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
            log.warning("music sound not made: ffmpeg exited %s", run.returncode)
            return NotMade(never=True)
        if not data or len(data) > MOST_BYTES:
            return NotMade(never=True)
        power = band_power(raw)
        loudness = await asyncio.to_thread(levels, power[:_WHOLE], POWER_RATE)
        sounds_from, sounds_to = await asyncio.to_thread(heard, power[_WHOLE], POWER_RATE)
        return Made(data=data, levels=loudness, sounds_from=sounds_from, sounds_to=sounds_to)
