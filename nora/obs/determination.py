"""Log proactive outcomes at INFO and restrict drafts and transcript tails to DEBUG."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

#: How many transcript rows the window tail carries, and how much of each.
WINDOW_ROWS = 5
WINDOW_BODY_CHARS = 120

Verdict = Literal["spoke", "silent"]

Disposition = Literal["spoke", "declined"]


@dataclass(frozen=True, slots=True)
class WindowRow:
    """An unmapped sender has sender_name=None."""

    sender_name: str | None
    # One line already: `window_from`, the only constructor, collapses breaks so a body cannot
    # forge another window row.
    body: str | None


@dataclass(frozen=True, slots=True)
class Determination:
    """Retain sent text or decline prose."""

    occasion: str
    platform: str
    conversation_id: str
    verdict: Verdict
    texts: tuple[str, ...]
    stop_reason: str | None
    window: tuple[WindowRow, ...]

    @property
    def disposition(self) -> Disposition:
        return "spoke" if self.verdict == "spoke" else "declined"


def as_shape(d: Determination) -> dict[str, Any]:
    """Restrict the INFO event to labels and counts without speech."""
    return {
        "occasion": d.occasion,
        "platform": d.platform,
        "conversation_id": d.conversation_id,
        "verdict": d.verdict,
        "disposition": d.disposition,
        "text_count": len(d.texts),
        "text_chars": sum(len(t) for t in d.texts),
        "stop_reason": d.stop_reason,
        "window_rows": len(d.window),
    }


def as_content(d: Determination) -> dict[str, Any]:
    """Join DEBUG speech to the matching INFO shape by occasion and conversation."""
    return {
        "occasion": d.occasion,
        "conversation_id": d.conversation_id,
        "disposition": d.disposition,
        "texts": list(d.texts),
        "window": [
            {
                "sender_name": row.sender_name,
                "body": (row.body or "")[:WINDOW_BODY_CHARS],
            }
            for row in d.window
        ],
    }


def log_determination(log: logging.Logger, d: Determination) -> None:
    """Separate INFO shape and DEBUG content so log level controls speech visibility."""
    log.info("determination", extra=as_shape(d))
    if log.isEnabledFor(logging.DEBUG):
        log.debug("determination.content", extra=as_content(d))


def window_from(rows: Any) -> tuple[WindowRow, ...]:
    """Flatten only the most recent window for the debug log."""
    return tuple(
        WindowRow(
            # Prefer the mapped name over a self-set label and collapse it to prevent forged rows.
            sender_name=_one_line(
                getattr(row, "person_name", None) or row.sender_name or ""
            ) or None,
            body=None if row.body is None else _one_line(row.body),
        )
        for row in list(rows)[-WINDOW_ROWS:]
    )


def _one_line(body: str) -> str:
    """Use splitlines to collapse every recognized line boundary."""
    return " ".join(part.strip() for part in body.splitlines() if part.strip())
