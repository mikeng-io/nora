"""Sample a video with the frame cutting the describer already uses."""

from __future__ import annotations

from nora.infra.vision.preprocess import FrameExtractionError, extract_frame, probe_duration

#: A story runs 15 s or more; one frame about every second or two, never more than these.
MAX_FRAMES = 12


class FfmpegFrames:
    async def sample(self, video: bytes) -> tuple[bytes, ...] | None:
        """Frames from the middle of equal parts of the video; None when any could not be cut."""
        duration = await probe_duration(video)
        if not duration:
            return None
        count = max(1, min(MAX_FRAMES, round(duration)))
        try:
            return tuple([
                await extract_frame(video, duration * (n + 0.5) / count) for n in range(count)])
        except FrameExtractionError:
            return None
