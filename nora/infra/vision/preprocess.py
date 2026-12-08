"""Preprocess media bytes before they reach a vision model (DEC-56 READ half).

"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

log = logging.getLogger("nora.vision.preprocess")

# Where media-request bytes are reduced to, before the model sees them.
IMAGE_MAX_DIMENSION = 1600          # longest edge, px
IMAGE_JPEG_QUALITY = 85             # q85 vs q100: ~4x smaller, no visible diff
VIDEO_MAX_DIMENSION = 720           # longest edge, px
VIDEO_FPS_CAP = 24                  # ~1.3x token cut vs 30fps, no motion lost
# NOT the video read policy; the single-view size for `preprocess_media`, which a non-chunking
# caller (and every image caller) uses.
VIDEO_MAX_SECONDS = 120             # one view's worth; see `cut_video`
VIDEO_CRF = 26                      # x264 CRF 26 ≈ visually lossless for sampling
# The audio track's own encode (DEC-197).
VIDEO_AUDIO_CODEC = "aac"
VIDEO_AUDIO_BITRATE = "64k"
# Stereo at most. Without it a 7.1 source encodes as eight channels sharing the
# same 64 kb/s — ~8 kb/s each, worse speech for the same bytes — and the
# channel count, like the codec above, would come from the container.
VIDEO_AUDIO_CHANNELS = "2"

# Chunk geometry. 30 seconds per chunk keeps each model request small, and
# the ceiling is what turns an unbounded clip into a bounded number of model
# calls. Both are overridable from `[media.describe.video]`; these are the
# defaults a config without the keys gets.
VIDEO_CHUNK_SECONDS = 30
VIDEO_MAX_CHUNKS = 30               # 30 x 30 s = 15 minutes of a clip read in full
FFPROBE_TIMEOUT_SECONDS = 10.0

# How long one ffmpeg run may take.
PREPROCESS_TIMEOUT_SECONDS = 30.0

Runner = Callable[[list[str], float, bytes], Awaitable[tuple[int | None, bytes, bytes]]]


async def _run(
    args: list[str], timeout_seconds: float, data: bytes
) -> tuple[int | None, bytes, bytes]:
    """One ffmpeg invocation as an argv vector.

    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        log.exception("could not spawn ffmpeg")
        return None, b"", b""
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(input=data), timeout=timeout_seconds
        )
    except TimeoutError:
        log.warning("ffmpeg timed out after %.0fs: %s", timeout_seconds, args[:2])
        return None, b"", b""
    finally:
        # A timeout AND a cancellation (the turn's `wait_for` fired, or an Instagram read was
        # stopped) both leave ffmpeg running: `wait_for` only abandons `communicate`.
        await _reap(proc)
    return proc.returncode, out, err


async def _reap(proc: asyncio.subprocess.Process) -> None:
    """Kill `proc` if it is still running, and wait for it.

    """
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await asyncio.shield(proc.wait())


async def _run_video(
    args: list[str], timeout_seconds: float, data: bytes
) -> tuple[int | None, bytes, bytes]:
    """Video variant of `_run`: the input bytes land in a scratch file because a video
        container is not seekable over a pipe.
    """
    import tempfile

    # ONE outer try owns the scratch file, so it is removed on every path out: a spawn that
    # fails, a cancellation WHILE spawning, a timeout, a cancellation during the read, and a
    # second cancellation during the (shielded) reap, which raises out of `_reap` before
    # anything after it in the inner `finally` would run.
    scratch: str | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".input", delete=False) as f:
            scratch = f.name
            f.write(data)
        try:
            proc = await asyncio.create_subprocess_exec(
                *[scratch if a == "pipe:0" else a for a in args],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError:
            log.exception("could not spawn ffmpeg (video)")
            return None, b"", b""
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
        except TimeoutError:
            log.warning("ffmpeg timed out after %.0fs: %s", timeout_seconds, args[:2])
            out, err = b"", b""
        finally:
            # Every path out, cancellation included: ffmpeg killed and reaped.
            await _reap(proc)
        return proc.returncode, out, err
    finally:
        # The scratch copy of the clip (up to the download ceiling, 64 MiB).
        if scratch is not None:
            with contextlib.suppress(OSError):
                os.unlink(scratch)


def _image_args(media_type: str) -> list[str]:
    """Scale + re-encode a still image to JPEG at IMAGE_MAX_DIMENSION."""
    # `-vf scale='min(1600,iw)':-2` shrinks only when wider than the cap; small sources pass
    # through at native size (no needless re-encode loss).
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", "pipe:0",
        "-vf", f"scale='min({IMAGE_MAX_DIMENSION},iw)':-2",
        "-q:v", str(IMAGE_JPEG_QUALITY),
        "-frames:v", "1",
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "pipe:1",
    ]


def _video_args(
    *, start: float = 0.0, seconds: float = VIDEO_MAX_SECONDS, audio: bool = True,
) -> list[str]:
    """Scale + re-encode one window of a clip to ≤720p, ≤24fps, H.264 CRF 26.

    """
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", "pipe:0",
        "-vf", (
            f"scale='min({VIDEO_MAX_DIMENSION},iw)':-2,"
            f"fps={VIDEO_FPS_CAP}"
        ),
        "-t", f"{seconds:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(VIDEO_CRF),
        *(
            ["-c:a", VIDEO_AUDIO_CODEC, "-b:a", VIDEO_AUDIO_BITRATE,
             "-ac", VIDEO_AUDIO_CHANNELS]
            if audio else ["-an"]
        ),
        "-f", "mp4",
        "-movflags", "frag_keyframe+empty_moov",
        "pipe:1",
    ]


def video_encode_signature() -> str:
    """Every encode setting a video window is cut with, as one stable string.

    """
    return " ".join(_video_args(start=0.0, seconds=float(VIDEO_CHUNK_SECONDS)))


async def _encode_window(
    run: Runner, *, start: float, seconds: float, budget_seconds: float, data: bytes,
) -> tuple[int | None, bytes, bool]:
    """One window, WITH its audio — and silent if the audible encode fails.

    """
    returncode, out, _err = await run(
        _video_args(start=start, seconds=seconds), budget_seconds, data)
    if returncode == 0 and out:
        return returncode, out, True
    log.warning(
        "ffmpeg refused the audible encode (rc=%s); retrying the window silent",
        returncode,
    )
    returncode, out, _err = await run(
        _video_args(start=start, seconds=seconds, audio=False), budget_seconds, data)
    # The third value says whether the window kept its SOUND.
    return returncode, out, False


def _probe_args() -> list[str]:
    """ffprobe's duration, in seconds, as one bare number on stdout."""
    return [
        "ffprobe", "-hide_banner", "-loglevel", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        "pipe:0",
    ]


async def probe_duration(
    data: bytes, *, runner: Runner | None = None, timeout_seconds: float | None = None,
) -> float | None:
    """How long this clip is, in seconds, or `None` if that cannot be read.

    """
    if not data:
        return None
    run: Runner = runner if runner is not None else _run_video
    timeout = timeout_seconds if timeout_seconds is not None else FFPROBE_TIMEOUT_SECONDS
    returncode, out, _err = await run(_probe_args(), timeout, data)
    if returncode != 0 or not out:
        return None
    try:
        seconds = float(out.decode("ascii", "ignore").strip())
    except ValueError:
        return None
    return seconds if seconds > 0 else None


@dataclass(frozen=True)
class VideoWindow:
    """One transient chunk, WITH the instant it was cut from.

    """

    start_seconds: float
    seconds: float
    data: bytes


@dataclass(frozen=True)
class VideoCut:
    """What one chunked read of a clip actually covered.

    """

    windows: tuple[VideoWindow, ...]
    duration_seconds: float | None
    covered_seconds: float
    capped: bool
    reason: str = ""
    # True when this cut is not the one the same bytes would ALWAYS produce: the duration could
    # not be measured, a window was dropped, or a window fell back to a silent encode.
    degraded: bool = False

    @property
    def chunks(self) -> tuple[bytes, ...]:
        """The bytes alone, in order.

        """
        return tuple(w.data for w in self.windows)

    @property
    def complete(self) -> bool:
        """Whether the whole clip was read.

        """
        return (
            not self.capped
            and self.duration_seconds is not None
            and self.covered_seconds + 1.0 >= self.duration_seconds
        )

    def note(self) -> str:
        """One sentence for the description, or `""` when the read was whole.

        """
        if self.complete:
            return ""
        if self.duration_seconds is None:
            return (
                "(I could not tell how long this clip is, so I may not have "
                "watched all of it.)"
            )
        minutes = round(self.duration_seconds / 60)
        if self.capped:
            return (
                f"(This clip runs about {minutes} minutes and I only watched "
                f"the first {round(self.covered_seconds / 60)} of them — I have "
                f"not seen the rest.)"
            )
        missing = max(0.0, self.duration_seconds - self.covered_seconds)
        return (
            f"(About {max(1, round(missing / 60))} minutes of this "
            f"{minutes}-minute clip would not open at all, so there are parts "
            f"of it I have not seen.)"
        )


async def cut_video(
    data: bytes,
    *,
    chunk_seconds: int = VIDEO_CHUNK_SECONDS,
    max_chunks: int = VIDEO_MAX_CHUNKS,
    runner: Runner | None = None,
    timeout_seconds: float | None = None,
) -> VideoCut:
    """The clip as an ORDERED run of transient, model-ready chunks.

    """
    if not data:
        return VideoCut(windows=(), duration_seconds=None, covered_seconds=0.0,
                        capped=False, reason="empty")
    chunk_seconds = max(1, chunk_seconds)
    max_chunks = max(1, max_chunks)
    run: Runner = runner if runner is not None else _run_video
    timeout = timeout_seconds if timeout_seconds is not None else PREPROCESS_TIMEOUT_SECONDS
    # ffprobe gets its OWN, shorter budget: reading a container header is not a transcode, so it
    # must not borrow the transcode's 30 s.
    duration = await probe_duration(
        data, runner=runner,
        timeout_seconds=(
            FFPROBE_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        ),
    )

    if duration is None:
        # UNMEASURABLE, not short. One view, and `duration_seconds=None` is
        # what stops the caller claiming it read the whole thing.
        returncode, out, _audible = await _encode_window(
            run, start=0.0, seconds=float(chunk_seconds), budget_seconds=timeout, data=data)
        if returncode != 0 or not out:
            return VideoCut(windows=(), duration_seconds=None, covered_seconds=0.0,
                            capped=False, reason="ffmpeg", degraded=True)
        return VideoCut(
            windows=(VideoWindow(
                start_seconds=0.0, seconds=float(chunk_seconds), data=out),),
            duration_seconds=None, covered_seconds=float(chunk_seconds),
            capped=False, reason="unmeasured", degraded=True,
        )

    wanted = math.ceil(duration / chunk_seconds)
    taken = min(wanted, max_chunks)
    windows: list[VideoWindow] = []
    covered = 0.0
    degraded = False
    for index in range(taken):
        start = float(index * chunk_seconds)
        length = min(float(chunk_seconds), duration - start)
        if length <= 0:
            break
        returncode, out, audible = await _encode_window(
            run, start=start, seconds=length, budget_seconds=timeout, data=data)
        if returncode != 0 or not out:
            degraded = True
            # One refused window is not a refused read.
            log.warning("ffmpeg refused video chunk %d (rc=%s)", index, returncode)
            continue
        windows.append(VideoWindow(start_seconds=start, seconds=length, data=out))
        covered += length
        degraded = degraded or not audible
    return VideoCut(
        windows=tuple(windows),
        duration_seconds=duration,
        covered_seconds=covered,
        # The CEILING bound, and ONLY that.
        capped=wanted > max_chunks,
        reason="" if windows else "ffmpeg",
        degraded=degraded,
    )


async def preprocess_media(
    data: bytes,
    media_type: str,
    *,
    runner: Runner | None = None,
    timeout_seconds: float | None = None,
) -> bytes:
    """Return a model-ready view of `data`, or `data` unchanged on any failure.

    """
    if not data:
        return data
    top = str(media_type).partition("/")[0].lower()
    if top != "image" and top != "video":
        return data
    timeout = timeout_seconds if timeout_seconds is not None else PREPROCESS_TIMEOUT_SECONDS
    run: Runner = runner if runner is not None else _run
    if top == "video":
        run = runner if runner is not None else _run_video
        returncode, out, _audible = await _encode_window(
            run, start=0.0, seconds=VIDEO_MAX_SECONDS, budget_seconds=timeout, data=data)
    else:
        run = runner if runner is not None else _run
        returncode, out, _err = await run(_image_args(media_type), timeout, data)
    if returncode != 0 or not out:
        # Same contract as the never-raises provider: a failed optimisation passes the ORIGINAL
        # through, so the outer byte gates still bind.
        log.warning("ffmpeg preprocess failed (rc=%s); passing original", returncode)
        return data
    return out


# The generic URL surface of `media_fetch` (DEC-56 extension): any tool that surfaces an
# image/video URL — x_read media rows, web_fetch page images — funnels into the same read path.
URL_DOWNLOAD_MAX_BYTES = 64 * 1024 * 1024      # 64 MiB — a real clip's worth
URL_DOWNLOAD_TIMEOUT_SECONDS = 25.0            # < loop budget; a hang is a wedge
URL_DOWNLOAD_MAX_REDIRECTS = 5

Downloader = Callable[[str, int, float], Awaitable[tuple[bytes, str]]]
SafeUrl = Callable[[str], Awaitable[bool]]


async def _download(
    url: str,
    max_bytes: int,
    timeout_seconds: float,
    *,
    safe: SafeUrl | None = None,
) -> tuple[bytes, str]:
    """GET `url` with a byte ceiling and timeout.

    """
    import aiohttp

    from ..preview import _safe as _preview_safe
    from ..preview import next_hop as _preview_next_hop
    from ..public_http import PublicTCPConnector

    check = safe if safe is not None else _preview_safe
    current = url
    try:
        async with aiohttp.ClientSession(connector=PublicTCPConnector()) as session:
            for _ in range(URL_DOWNLOAD_MAX_REDIRECTS + 1):
                if not await check(current):
                    return b"", ""
                async with session.get(
                    current, allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=timeout_seconds),
                ) as response:
                    hop = _preview_next_hop(
                        response.status, response.headers.get("Location"), current,
                    )
                    if hop is not None:
                        # Back round the loop, which re-runs `check` on the NEW url.
                        current = hop
                        continue
                    if response.status in (301, 302, 303, 307, 308):
                        return b"", ""      # a redirect with no Location goes nowhere
                    if response.status != 200:
                        return b"", ""
                    content_type = response.headers.get("Content-Type", "")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        total += len(chunk)
                        if total > max_bytes:
                            return b"", ""
                        chunks.append(chunk)
                    return b"".join(chunks), content_type
            return b"", ""
    except Exception:            # noqa: BLE001 — never raise from a download; any failure is `(b"", "")`
        return b"", ""


async def download_media(
    url: str,
    *,
    max_bytes: int = URL_DOWNLOAD_MAX_BYTES,
    timeout_seconds: float = URL_DOWNLOAD_TIMEOUT_SECONDS,
    downloader: Downloader | None = None,
    safe: SafeUrl | None = None,
) -> tuple[bytes, str]:
    """Fetch `url` under the byte/time ceilings.

    """
    run: Downloader = downloader if downloader is not None else _download
    # `safe` is a concern of the DEFAULT hop-validating downloader only; an injected
    # `downloader` owns its own screen (or is a test fake).
    if downloader is None:
        return await _download(url, max_bytes, timeout_seconds, safe=safe)
    return await run(url, max_bytes, timeout_seconds)
