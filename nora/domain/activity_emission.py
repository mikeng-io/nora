"""Structural admission for activity, independent of wake scheduling."""

from typing import Literal

from nora.domain.activity import Event


def disposition(
    event: Event | Literal["availability"],
    *,
    novel: bool = False,
    together: bool = False,
    watched: bool = False,
    sustained: bool = False,
) -> Literal["ignore", "record_only", "ordinary"]:
    if event == "availability":
        return "ignore"
    if event == "session_ended" and not sustained:
        return "record_only"
    if event == "session_began" and not (novel or together or watched):
        return "record_only"
    return "ordinary"
