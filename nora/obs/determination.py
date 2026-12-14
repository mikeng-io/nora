"""Share one determination between mirror and log. Keep only its shape at INFO because the draft and
transcript tail belong at DEBUG. Imports nothing from nora, so the caller supplies the rendered
window."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

#: How many transcript rows the window tail carries, and how much of each.
#: Both sinks render ONE value, so the log and the mirror truncate identically.
WINDOW_ROWS = 5
WINDOW_BODY_CHARS = 120

Verdict = Literal["spoke", "silent"]

# Derive the ledger disposition from the same four outcomes the mirror describes, never passed in,
# so a caller cannot label a determination against its own fields.
Disposition = Literal["spoke", "held_shadow", "held_cooldown", "declined"]


@dataclass(frozen=True, slots=True)
class WindowRow:
    """Keep only mirror fields. An unmapped sender has sender_name=None."""

    sender_name: str | None
    # One line already: `window_from`, the only constructor, collapses breaks so a body cannot
    # forge another window row.
    body: str | None


@dataclass(frozen=True, slots=True)
class Determination:
    """Retain sent text, held text or decline prose. Distinguish a decision to speak from shadow
    suppression and cooldown."""

    occasion: str
    platform: str
    conversation_id: str
    verdict: Verdict
    texts: tuple[str, ...]
    held: bool
    shadow_hold: bool
    stop_reason: str | None
    window: tuple[WindowRow, ...]

    @property
    def disposition(self) -> Disposition:
        """The four-way outcome, derived — never stored."""
        if self.verdict == "spoke":
            return "spoke"
        if self.held:
            return "held_shadow" if self.shadow_hold else "held_cooldown"
        return "declined"


def render_mirror(d: Determination, *, window: str) -> str:
    """Require an explicit window so an omitted argument cannot look like a genuinely empty window
    in the shadow mirror."""
    lines = [f"[shadow] {d.platform}/{d.conversation_id}"]
    if d.verdict == "spoke":
        lines.append("verdict: SPOKE — the room heard:")
    elif d.held:
        if d.shadow_hold:
            lines.append(
                "verdict: SILENT — she concluded speak; SHADOW MODE held it "
                "(the room hears nothing until the flip). She would have said:"
            )
        else:
            lines.append(
                "verdict: SILENT — she concluded speak; the send cooldown held "
                "it. She would have said:"
            )
    else:
        lines.append("verdict: SILENT — she declined the floor.")
        if d.texts:
            lines.append("her draft (never sent; doubles as her reasoning):")
    lines.extend(d.texts)
    if d.stop_reason:
        lines.append(f"(stop: {d.stop_reason})")
    if window:
        lines.append("window that closed:")
        lines.append(window)
    return "\n".join(lines)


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
    """Flatten only the most recent window for mirror output."""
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
