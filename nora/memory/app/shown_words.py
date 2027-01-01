"""The words the index finds a row by, as the page shows them: coordinates masked, and without what
the screen withholds or what stays in a direct room. A search that is given these tells of nothing
else (docs/design/cognition/retrieval.md «The walk»)."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import replace

from nora.memory.app.row_words import address
from nora.memory.domain.exchanges import MAX_EXCHANGE_TEXT_BYTES
from nora.memory.domain.query_engine import HeldWords

Safe = Callable[[str], str | None]
#: What Nora wrote herself is sent wherever it was said; of a direct room's rest no word is.
_HER_OWN = frozenset({"claim", "intention", "entity"})


def as_shown(safe: Safe, direct: Collection[str], held: HeldWords) -> HeldWords | None:
    """`held` as far as it is shown, and itself where all of it is. None of a talk may also mean
    that only its messages can tell, until they are given with it."""
    if held.room in direct and held.source not in _HER_OWN:
        return None
    if held.source == "graph_exchange":
        text = _talk(held, safe)
    else:
        text = safe(address(held.text) or "" if held.source == "fetched_pages" else held.text)
    if text is None:
        return None
    return replace(held, text=text, said=None, called=(safe(held.called) or "") if
                   held.called else "")


def _talk(held: HeldWords, safe: Safe) -> str | None:
    """A talk's lines, each as far as its message is shown, never one word more than is held."""
    lines = held.text.split("\n")
    if held.said is None:
        # A line that may have been cut does not show what its message holds past the cut.
        longest = MAX_EXCHANGE_TEXT_BYTES // len(lines) - 5
        return held.text if all(
            len(line.encode()) < longest and _is_shown(line, safe)
            and _is_shown(line.replace("\u201d", '"'), safe) for line in lines) else None
    if len(lines) != len(held.said):
        return None
    return "\n".join(_line(line, body, safe) for line, body in zip(lines, held.said, strict=True))


def _is_shown(text: str, safe: Safe) -> bool:
    return safe(text) == text


def _line(line: str, body: str | None, safe: Safe) -> str:
    shown = None if body is None else safe(body)
    if body is None or shown is None:
        return ""
    if shown == body and _is_shown(line, safe):
        return line
    # It names who spoke, or the message is masked: only what the message itself shows is left.
    flat = " ".join(body.splitlines())
    whole = flat in line or flat.replace('"', "\u201d") in line
    return " ".join(shown.splitlines()) if whole else ""
