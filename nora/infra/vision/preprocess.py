"""Shrink a transient copy for inference so audit bytes remain intact. Fall back to the original
on failure, including empty output despite ffmpeg success. Apply byte caps afterwards so an
unshrinkable input still meets the same limit.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
from collections.abc import Awaitable, Callable, Generator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass

log = logging.getLogger("nora.vision.preprocess")

# Where media-request bytes are reduced to, before the model sees them.
# Deliberately modest: vision models are trained on ~1MP inputs; anything
# beyond that is pure token spend for no comprehension gain.
IMAGE_MAX_DIMENSION = 1600          # longest edge, px
# ffmpeg's mjpeg `-q:v` runs 2 (best) to 31 (worst); 3 matches high-quality JPEG well under 8 MiB.
IMAGE_JPEG_QUALITY = 3
VIDEO_MAX_DIMENSION = 720           # longest edge, px
VIDEO_FPS_CAP = 24                  # ~1.3x token cut vs 30fps, no motion lost
# Use the single-view cap only for preprocessing because a clipped preview cannot establish full
# video coverage.
VIDEO_MAX_SECONDS = 120             # one view's worth; see `cut_video`
VIDEO_CRF = 26                      # x264 CRF 26 ≈ visually lossless for sampling
# Fix the audio codec and bitrate because container defaults would make input costs depend on
# the source format.
VIDEO_AUDIO_CODEC = "aac"
VIDEO_AUDIO_BITRATE = "64k"
# Stereo at most. Without it a 7.1 source encodes as eight channels sharing the
# same 64 kb/s — ~8 kb/s each, worse speech for the same bytes — and the
# channel count, like the codec above, would come from the container.
VIDEO_AUDIO_CHANNELS = "2"

# Keep windows short to bound request size and cap their count to limit total calls.
VIDEO_CHUNK_SECONDS = 30
VIDEO_MAX_CHUNKS = 30               # 30 x 30 s = 15 minutes of a clip read in full
FFPROBE_TIMEOUT_SECONDS = 10.0

# How long one ffmpeg run may take. A 2K clip scaled to 720p is seconds;
# anything slower is a wedge, and `unavailable` honesty beats a hung turn.
PREPROCESS_TIMEOUT_SECONDS = 30.0

Runner = Callable[[list[str], float, bytes], Awaitable[tuple[int | None, bytes, bytes]]]


async def _run(
    args: list[str], timeout_seconds: float, data: bytes
) -> tuple[int | None, bytes, bytes]:
    """Pipe image data to ffmpeg without a shell or scratch file."""
    try:
        proc = await asyncio.create_subprocess_exec(
            (_PINNED.get() or {}).get(args[0], args[0]), *args[1:],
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
        # A timeout AND a cancellation (the turn's `wait_for` fired, or an
        # Instagram read was stopped) both leave ffmpeg running: `wait_for`
        # only abandons `communicate`. Killed and reaped on every path out.
        await _reap(proc)
    return proc.returncode, out, err


async def _reap(proc: asyncio.subprocess.Process) -> None:
    """Shield reaping because repeated cancellation must not leave a child running."""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await asyncio.shield(proc.wait())


async def _run_video(
    args: list[str], timeout_seconds: float, data: bytes
) -> tuple[int | None, bytes, bytes]:
    """Use a scratch file because video containers need seekable input. Always remove it."""
    import tempfile

    # Own scratch cleanup outside the reap because cancellation can interrupt the inner finally
    # even when waiting is shielded.
    scratch: str | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".input", delete=False) as f:
            scratch = f.name
            f.write(data)
        try:
            argv = [scratch if a == "pipe:0" else a for a in args]
            argv[0] = (_PINNED.get() or {}).get(argv[0], argv[0])
            proc = await asyncio.create_subprocess_exec(
                *argv,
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


def image_args() -> list[str]:
    """Scale + re-encode a still image to JPEG at IMAGE_MAX_DIMENSION."""
    # `-vf scale='min(1600,iw)':-2` shrinks only when wider than the cap;
    # small sources pass through at native size (no needless re-encode loss).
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
    """Put -ss before -i so ffmpeg seeks instead of decoding every preceding frame."""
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
    """Include every view-changing encode parameter in the cache signature because identical
    source bytes can yield different model inputs.
    """
    return " ".join(_video_args(start=0.0, seconds=float(VIDEO_CHUNK_SECONDS)))


async def _encode_window(
    run: Runner, *, start: float, seconds: float, budget_seconds: float, data: bytes,
) -> tuple[int | None, bytes, bool]:
    """Retry once without audio because a missing decoder need not cost the video."""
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
    # Flag silent fallback as degraded because caching it under an audible key would hide
    # missing speech.
    return returncode, out, False


#: Absolute decoder executables pinned for this context; unset, bare names resolve on PATH.
_PINNED: ContextVar[Mapping[str, str] | None] = ContextVar("nora_pinned_decoders", default=None)


@contextlib.contextmanager
def pinned_decoders(paths: Mapping[str, str]) -> Generator[None]:
    """Run `ffmpeg`/`ffprobe` from `paths` inside this context, never from PATH."""
    token = _PINNED.set(dict(paths))
    try:
        yield
    finally:
        _PINNED.reset(token)


def probe_args() -> list[str]:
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
    """Return duration in seconds or None because an unreadable duration cannot establish
    completeness.
    """
    if not data:
        return None
    run: Runner = runner if runner is not None else _run_video
    timeout = timeout_seconds if timeout_seconds is not None else FFPROBE_TIMEOUT_SECONDS
    returncode, out, _err = await run(probe_args(), timeout, data)
    if returncode != 0 or not out:
        return None
    try:
        seconds = float(out.decode("ascii", "ignore").strip())
    except ValueError:
        return None
    return seconds if seconds > 0 else None


#: ffmpeg diagnostics that name the input's own bytes, and those that name this host.
_INPUT_FAULTS = ("invalid data found when processing input", "moov atom not found",
                 "corrupt", "truncat", "partial file")
_HOST_GAPS = ("decoder", "codec", "unsupported", "not supported", "no such file",
              "permission denied")


class FrameExtractionError(RuntimeError):
    """No frame; `input_fault` only when ffmpeg's diagnostics positively name the input, `past_end`
    when it read the clip without complaint and no picture was left at that moment."""

    def __init__(
        self, message: str, *, input_fault: bool = False, past_end: bool = False,
    ) -> None:
        super().__init__(message)
        self.input_fault = input_fault
        self.past_end = past_end


def _input_fault(err: bytes) -> bool:
    text = err.decode("utf-8", "replace").lower()
    return (any(fault in text for fault in _INPUT_FAULTS)
            and not any(gap in text for gap in _HOST_GAPS))


async def extract_frame(
    data: bytes, at_seconds: float, *, runner: Runner | None = None,
    timeout_seconds: float | None = None,
) -> bytes:
    """One PNG frame from clip-like bytes, or `FrameExtractionError`."""
    if not data:
        raise FrameExtractionError("no bytes", input_fault=True)
    run: Runner = runner if runner is not None else _run_video
    returncode, out, err = await run(
        frame_args(at_seconds), timeout_seconds or PREPROCESS_TIMEOUT_SECONDS, data,
    )
    if returncode is None or returncode < 0:
        raise FrameExtractionError("ffmpeg did not finish")
    if returncode == 0 and out:
        return out
    # An unrecognised refusal is never the input's: a host gap must stay counted.
    raise FrameExtractionError(f"ffmpeg exited {returncode} without a frame",
                               input_fault=returncode > 0 and _input_fault(err),
                               past_end=returncode == 0 and not err.strip())


def frame_args(at_seconds: float) -> list[str]:
    """ffmpeg's one PNG frame at `at_seconds` of `pipe:0`, on stdout."""
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, at_seconds):.3f}", "-i", "pipe:0",
        "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1",
    ]


@dataclass(frozen=True)
class VideoWindow:
    """Keep each chunk's actual start because numbering survivors after a failed cut would shift
    later timecodes.
    """

    start_seconds: float
    seconds: float
    data: bytes


@dataclass(frozen=True)
class VideoCut:
    """Record actual coverage because a partial read cannot describe the whole clip. With
    duration_seconds=None, capped stays False because an unknown duration proves neither
    completeness nor truncation.
    """

    windows: tuple[VideoWindow, ...]
    duration_seconds: float | None
    covered_seconds: float
    capped: bool
    reason: str = ""
    # Serve degraded cuts without caching because an unknown duration, dropped window or silent
    # fallback can reflect a transient failure.
    degraded: bool = False

    @property
    def chunks(self) -> tuple[bytes, ...]:
        """The bytes alone, in order. For a caller that genuinely does not need
        the timecodes — nothing that RENDERS a segment may use this."""
        return tuple(w.data for w in self.windows)

    @property
    def complete(self) -> bool:
        """Whether the whole clip was read. `False` for an unmeasurable clip —
        unknown is not the same as covered, and this property is what a caller
        branches on, so it must fail closed."""
        return (
            not self.capped
            and self.duration_seconds is not None
            and self.covered_seconds + 1.0 >= self.duration_seconds
        )

    def note(self) -> str:
        """Return an empty string only for a whole read. Describe missing coverage in plain
        language so readers can qualify partial results.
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
    """Cut ordered temporary views without rewriting the original. A failed duration probe gives
    one view of unknown completeness. Skipped chunks reduce the reported coverage.
    """
    if not data:
        return VideoCut(windows=(), duration_seconds=None, covered_seconds=0.0,
                        capped=False, reason="empty")
    chunk_seconds = max(1, chunk_seconds)
    max_chunks = max(1, max_chunks)
    run: Runner = runner if runner is not None else _run_video
    timeout = timeout_seconds if timeout_seconds is not None else PREPROCESS_TIMEOUT_SECONDS
    # ffprobe gets its OWN, shorter budget: reading a container header is not
    # a transcode, so it must not borrow the transcode's 30 s.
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
            # Skip failed windows individually because other segments remain useful. Actual
            # start times preserve the gap.
            log.warning("ffmpeg refused video chunk %d (rc=%s)", index, returncode)
            continue
        windows.append(VideoWindow(start_seconds=start, seconds=length, data=out))
        covered += length
        degraded = degraded or not audible
    return VideoCut(
        windows=tuple(windows),
        duration_seconds=duration,
        covered_seconds=covered,
        # The CEILING bound, and ONLY that. A refused window also shortens the
        # read, but it is a different fact — `covered_seconds` carries it and
        # `complete` reads both, which is why `note()` keys on `complete`.
        capped=wanted > max_chunks,
        reason="" if windows else "ffmpeg",
        degraded=degraded,
    )


def preprocessed_media_type(
    original_type: str, *, original: bytes, output: bytes,
) -> str:
    """Return the true MIME type of `preprocess_media`'s output, preserving the original on
    passthrough or fallback."""
    if output is original:
        return original_type
    top = str(original_type).partition("/")[0].lower()
    if top == "image":
        return "image/jpeg"
    if top == "video":
        return "video/mp4"
    return original_type


async def preprocess_media(
    data: bytes,
    media_type: str,
    *,
    runner: Runner | None = None,
    timeout_seconds: float | None = None,
) -> bytes:
    """Fall back to the original bytes for unsupported media or failed conversion so
    preprocessing alone cannot prevent a read.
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
        returncode, out, _err = await run(image_args(), timeout, data)
    if returncode != 0 or not out:
        # Same contract as the never-raises provider: a failed optimisation
        # passes the ORIGINAL through, so the outer byte gates still bind.
        log.warning("ffmpeg preprocess failed (rc=%s); passing original", returncode)
        return data
    return out


# Bound bytes and elapsed time at download because remote media can exhaust the turn before
# decoding starts.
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
    """Revalidate every redirect because a public URL can point to a private destination."""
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
                        # Back round the loop, which re-runs `check` on the
                        # NEW url. `allow_redirects=True` would check
                        # the first url and connect to the last.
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
    except Exception as exc:            # noqa: BLE001 — never raise from a download; any failure is `(b"", "")`
        log.warning("media download failed: %s", type(exc).__name__)
        return b"", ""


async def download_media(
    url: str,
    *,
    max_bytes: int = URL_DOWNLOAD_MAX_BYTES,
    timeout_seconds: float = URL_DOWNLOAD_TIMEOUT_SECONDS,
    downloader: Downloader | None = None,
    safe: SafeUrl | None = None,
) -> tuple[bytes, str]:
    """Fetch within byte and time limits. Empty bytes and content type signal a failed or
    over-budget download.
    """
    run: Downloader = downloader if downloader is not None else _download
    # `safe` is a concern of the DEFAULT hop-validating downloader only;
    # an injected `downloader` owns its own screen (or is a test fake).
    if downloader is None:
        return await _download(url, max_bytes, timeout_seconds, safe=safe)
    return await run(url, max_bytes, timeout_seconds)
