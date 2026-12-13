from __future__ import annotations

from datetime import UTC, datetime

from nora.domain.prompt import HKT as _HKT  # noqa: F401  (the tool layer's zone, re-exported)


def utc_now() -> datetime:
    """The default clock for anything in this module that needs one.

    A NAMED function, not an inline `lambda: datetime.now(UTC)` in a signature
    and never `= datetime.now(UTC)`: ruff's `B008` rejects a call in an argument
    default, and it is right to — that form freezes the clock at import time, so
    every reminder set after the process booted would be measured against the
    moment it started. `nora.agent.registry` imports this as its own default, so
    the tool layer has ONE clock rather than two that can disagree.
    """
    return datetime.now(UTC)
