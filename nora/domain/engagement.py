"""A look at a room that went quiet: an engagement turn that nobody called for."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.ports import EngagementRequest

#: The kind of work a look waits as, and the occasion of its turn.
QUIET_LOOK = "quiet_look"


@dataclass(frozen=True)
class QuietLook(EngagementRequest):
    """Its message is the last one said. `words`: all that was said since the room was last quiet,
    which is what the graph is searched for."""

    words: str = ""
