"""What opens an engagement turn: the gate's decision, the request, and a look nobody asked for."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from nora.domain.models import NormalizedMessage


@dataclass(frozen=True)
class EngageDecision:
    """Keep rationale and threshold with confidence for prefill. Only engage admits
    explicit engagement. Ambient records the room grant."""

    engage: bool
    reason: str
    rationale: str | None = None
    confidence: float | None = None
    threshold: float | None = None
    allow_episode: bool = False
    ambient: bool = False


#: The occasion of a turn that nobody called: the room went quiet after people spoke.
QUIET_LOOK = "quiet_look"
#: Why such a turn ends in silence when somebody spoke while it ran.
WENT_ON = "went_on"


@dataclass(frozen=True)
class QuietLook:
    """What a turn that nobody called looks at: the `words` said since the room was last quiet,
    and whether it is `still` quiet, and hers to speak in, before each thing she sends."""

    words: str
    still: Callable[[], Awaitable[bool]]


@dataclass(frozen=True)
class EngagementRequest:
    message: NormalizedMessage
    decision: EngageDecision
    tag_id: str
    # Recovery is occasion-specific. An ordinary tag can recover its draft.
    occasion: str = "tag"
    message_row_id: int | None = None
    # Set for the occasion `QUIET_LOOK` alone, when it is due.
    look: QuietLook | None = None
