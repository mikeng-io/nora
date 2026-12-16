"""Read held media through vision and reuse content-addressed descriptions before starting a new
model call.
"""

from .cache import VisionCache
from .client import (
    DESCRIBE_PROMPTS,
    VIDEO_READ_SECONDS,
    VISION_LOOP_SHARE,
    VISION_WINDOW_CONCURRENCY,
    VisionClient,
    VisionResult,
    derive_vision_timeout,
    vision_waves,
)
from .comprehend import (
    COMPREHEND_QUESTIONS,
    AskWindow,
    MediaComprehender,
    comprehension_provenance,
    describe_coverage,
    parse_comprehension,
    read_video_windows,
)
from .preprocess import VideoCut, VideoWindow, cut_video

__all__ = [
    "COMPREHEND_QUESTIONS",
    "DESCRIBE_PROMPTS",
    "VIDEO_READ_SECONDS",
    "VISION_LOOP_SHARE",
    "VISION_WINDOW_CONCURRENCY",
    "AskWindow",
    "MediaComprehender",
    "VideoCut",
    "VideoWindow",
    "VisionCache",
    "VisionClient",
    "VisionResult",
    "comprehension_provenance",
    "cut_video",
    "derive_vision_timeout",
    "describe_coverage",
    "parse_comprehension",
    "read_video_windows",
    "vision_waves",
]
