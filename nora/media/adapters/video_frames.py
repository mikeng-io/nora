"""Sample a video with the frame cutting the describer already uses."""

from __future__ import annotations

from nora.infra.vision.preprocess import FrameExtractionError, extract_frame, probe_duration

#: A story runs 15 s or more; one frame about every second or two, never more than these.
MAX_FRAMES = 12


class FfmpegFrames:
    async def sample(self, video: bytes) -> tuple[bytes, ...] | None:
        """Frames from the middle of equal parts of the video; None when any could not be cut.
        A photo with music ends in sound, so its last moment alone may lie past the picture."""
        duration = await probe_duration(video)
        if not duration:
            return None
        count = max(1, min(MAX_FRAMES, round(duration)))
        frames: list[bytes] = []
        try:
            for n in range(count):
                frames.append(await extract_frame(video, duration * (n + 0.5) / count))
        except FrameExtractionError as exc:
            if not (exc.past_end and len(frames) == count - 1):
                return None
        return tuple(frames) or None
