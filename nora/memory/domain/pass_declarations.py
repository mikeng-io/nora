"""Graph presentations and read policy for each cognition pass."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from nora.domain.values import ensure_utc
from nora.memory.domain.exchanges import MAX_EXCHANGE_TEXT_BYTES
from nora.memory.domain.pass_inputs import (
    CalledInput,
    PassInput,
    ProactiveInput,
    ReviewInput,
    WakeInput,
)
from nora.memory.domain.retrieval import RetrievalBounds

PassName = Literal["called", "proactive", "live", "wake", "review"]
Presentation = Literal[
    "profile", "intentions_and_situations", "lessons", "connected_records",
]


@dataclass(frozen=True, slots=True)
class PassDeclaration:
    input_type: type[PassInput]
    presentations: tuple[Presentation, ...]
    pull: tuple[Literal["read"], ...]
    window: tuple[int, int, int, timedelta]
    #: It begins without words to remember by, so its records are those since yesterday began.
    since_yesterday: bool = False
    #: What it finds leaves places for what links lead to.
    follows_links: bool = False

    def bounds(
        self, at: datetime, *, clock: datetime | None = None, data: PassInput | None = None,
    ) -> RetrievalBounds:
        depth, fan_out, rows, age = self.window
        at = ensure_utc(clock if clock is not None else at)  # so the age is that long
        since = at - age
        call_bytes = MAX_EXCHANGE_TEXT_BYTES
        if isinstance(data, WakeInput):  # A search in the same pass has no input, and stays short.
            call_bytes = _REFLECTED_CALL_BYTES
        if isinstance(data, WakeInput) and data.stimuli:
            rows += sum(1 + len(s.item_refs) for s in data.stimuli)
            if clock is not None:
                since = min(since, min(stimulus.eligible_at for stimulus in data.stimuli))
        return RetrievalBounds(depth, fan_out, rows, since, at, ceiling=clock,
                               call_bytes=call_bytes)


#: What reflection is handed of an earlier answer; the longest kept so far had 18.7 kB.
_REFLECTED_CALL_BYTES = 32 * 1024

# Provisional bounds.
_ENGAGEMENT = (2, 8, 40, timedelta(days=180))
#: All of it is paid for again at each answer of a call, and the rest is a look away.
_LIVE = (1, 6, 16, timedelta(days=60))
_WAKE = (3, 10, 80, timedelta(days=365))
_REVIEW = (1, 10, 60, timedelta(days=365))

_PRESENTATIONS: tuple[Presentation, ...] = (
    "profile", "intentions_and_situations", "lessons", "connected_records",
)
_DECLARATIONS: dict[PassName, PassDeclaration] = {
    "called": PassDeclaration(
        CalledInput, _PRESENTATIONS, ("read",), _ENGAGEMENT, follows_links=True),
    "proactive": PassDeclaration(ProactiveInput, _PRESENTATIONS, ("read",), _ENGAGEMENT),
    "live": PassDeclaration(
        CalledInput, ("profile", "intentions_and_situations", "connected_records"), ("read",),
        _LIVE, since_yesterday=True),
    "wake": PassDeclaration(WakeInput, _PRESENTATIONS, ("read",), _WAKE),
    "review": PassDeclaration(ReviewInput, (), ("read",), _REVIEW),
}


def declaration(pass_name: PassName) -> PassDeclaration:
    """Read the declaration of a supported pass."""
    return _DECLARATIONS[pass_name]
