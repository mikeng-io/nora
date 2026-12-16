"""Deliver through the deferred outbox because rendering takes minutes. Only creation needs
reference bytes. Persist the prompt, reference kinds and hashes, and first-frame hash for
custody.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

#: The kind a video job's row carries (`compute_jobs.kind`); the poller resolves the backend by it.
VIDEO_KIND = "video"

#: What `nora_video_jobs_total{outcome}` counts: a create that `started`, was `refused` or was
#: `unavailable`, and how a started clip ended (`succeeded`, or a FAILED poll's
#: `failure_reason`).
VIDEO_OUTCOMES: tuple[str, ...] = (
    "started", "refused", "unavailable", "succeeded", "failed", "cancelled", "timeout",
    "expired", "no_url",
)

#: Distinguish a successful provider fetch from durable custody because blob storage or indexing
#: can still fail.
CLIP_KEEP_OUTCOMES: tuple[str, ...] = (
    "downloaded", "retry", "too_large", "not_mp4", "gave_up", "stored", "unstored",
)


#: What a reference is: a photo keeps a subject or a place, a clip its motion or camera, a voice
#: note or other audio its voice or sound.
ReferenceKind = Literal["image", "video", "audio"]


@dataclass(frozen=True)
class VideoReference:
    """A retained media reference. Gate audio separately because a clip may contribute someone's
    voice as well as their image.
    """

    sha256: str
    data: bytes = field(repr=False)
    kind: ReferenceKind = "image"
    sound: bool = False
    # Empty until the backend fits the bytes (prepare); once set, data is sent as it is.
    mime: str = ""
    seconds: float = 0.0


@dataclass(frozen=True)
class VideoRequest:
    """Use one provider input mode per request. Deployment owns model, dimensions and duration."""

    prompt: str
    references: tuple[VideoReference, ...] = ()
    first_frame: VideoReference | None = None

    def __post_init__(self) -> None:
        if self.first_frame is not None and self.references:
            raise ValueError("a video request has a first frame or references, never both")
        if self.first_frame is not None and self.first_frame.kind != "image":
            raise ValueError("a first frame is a photo")

    def as_payload(self) -> dict[str, Any]:
        """JSON-shaped, for `compute_jobs.payload`: the prompt, each reference's sha256 and kind
        (in the same order), and the first frame's sha256 (None in reference or words-only
        mode)."""
        return {
            "prompt": self.prompt,
            "reference_sha256": [r.sha256 for r in self.references],
            "reference_kinds": [r.kind for r in self.references],
            "first_frame_sha256": self.first_frame.sha256 if self.first_frame else None,
        }


@dataclass(frozen=True)
class VideoStart:
    """A started task has a traceable provider handle. Distinguish explicit refusal from an
    uncertain launch without a handle.
    """

    status: Literal["started", "refused", "unavailable"]
    job_id: str = ""
    reason: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    # The request may have reached the provider and be rendering, billed: it counts against the
    # cap rather than let a retry spend again.
    uncertain: bool = False


#: The one `failure_reason` that is known to have cost nothing: the provider's own `failed`
#: task, which carries an empty `usage`.
FREE_FAILURE = "failed"


def clip_counts(*, failure_reason: str | None, result_url: str | None) -> bool:
    """Exempt only confirmed provider failures by reason because terminal state tracks
    notification and cannot prove whether a clip rendered.
    """
    return bool(result_url) or failure_reason != FREE_FAILURE
