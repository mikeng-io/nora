"""Strands can silently discard reasoning on continuations. Count calls after the first in the
turn, including a draft invocation on the same agent. Rendered assistant history carries no
reasoning, so counting the first call would dilute the rate. Rows are written only when
continuation_calls > 0; reasoning_effort is read off the provider's config at call time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol, get_args, runtime_checkable
from uuid import UUID

from nora.domain.audience import SPEAKING_AUDIENCES

#: Share continuation outcomes with metrics so the denominator covers preserved and stripped
#: calls.
StripOutcome = Literal["stripped", "clean"]

STRIP_OUTCOMES: tuple[str, ...] = get_args(StripOutcome)

#: Separate impossible counts from failed writes because more strips than continuations
#: indicates invalid instrumentation.
WriteOutcome = Literal["ok", "failed", "impossible"]

WRITE_OUTCOMES: tuple[str, ...] = get_args(WriteOutcome)

#: Derive paths from speaking audiences so delivery and observation labels stay aligned.
DREAMER_PATH_PREFIX = "dreamer:"

PATHS_HELP = (
    " / ".join(SPEAKING_AUDIENCES) + f" / {DREAMER_PATH_PREFIX}<adaptor>"
)


def dreamer_path(adaptor: str) -> str:
    """Share the Dreamer path constructor with metric help to avoid divergent prefixes."""
    return f"{DREAMER_PATH_PREFIX}{adaptor}"


class NaiveReasoningStripDatetimeError(ValueError):
    """A `created_at` that carries no timezone. Same rule, and the same local
    spelling of it, as `nora.domain.tool_call_log` — the two ports are
    independent even though the rule is identical."""


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise NaiveReasoningStripDatetimeError(
            "created_at must be timezone-aware; got a naive datetime"
        )
    return value.astimezone(UTC)


@dataclass(frozen=True)
class ReasoningStripObservation:
    """Record one multi-turn invocation as seen by the transport, including every opportunity to
    strip reasoning.
    """

    id: UUID
    path: str
    # The OmniRoute alias: a combo repointed upstream reads the same on both sides.
    model: str
    # At "none" nothing can be stripped, so strip_calls 0 there means impossible, not fine.
    reasoning_effort: str
    tag_id: str | None
    model_calls: int
    continuation_calls: int
    strip_calls: int
    stripped_blocks: int
    created_at: datetime


def normalise_observation(
    observation: ReasoningStripObservation,
) -> ReasoningStripObservation:
    from dataclasses import replace

    return replace(observation, created_at=ensure_utc(observation.created_at))


@runtime_checkable
class ReasoningStripStore(Protocol):
    """Keep observations write-only because retries cannot fix deterministic transport
    incompatibility and would alter behavior.
    """

    async def record_observation(
        self, observation: ReasoningStripObservation
    ) -> None: ...
