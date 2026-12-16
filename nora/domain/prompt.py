"""Share XML escaping across prompt builders. Attributes additionally escape quotes because
quotes can terminate the surrounding value.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape as _escape

#: The zone a prompt's stamps and clock line render in.
HKT = timezone(timedelta(hours=8), "HKT")

#: Strip forbidden XML controls because escaping alone cannot produce a valid element.
_XML_FORBIDDEN = {
    c: None for c in [*range(0x20), 0x7F]
    if c not in (0x09, 0x0A, 0x0D)
}


# U+2014 EM DASH and U+2015 HORIZONTAL BAR (the 「――」 some IMEs produce),
# with any spacing around them. NOT U+2013: the en dash marks a range (2 to 5 days)
# and carries meaning.
_DASH = re.compile(r"[ \t]*[\u2014\u2015]+[ \t]*")


def _is_cjk(ch: str) -> bool:
    return ch >= "\u2e80"


def undash(text: str) -> str:
    """Every em dash becomes a comma: full-width when either side of it is
    Chinese («link——冇人接» is a Cantonese line), «, » otherwise."""
    if "\u2014" not in text and "\u2015" not in text:
        return text

    def repl(m: re.Match[str]) -> str:
        before = text[m.start() - 1] if m.start() else ""
        after = text[m.end()] if m.end() < len(text) else ""
        cjk = any(ch and _is_cjk(ch) for ch in (before, after))
        return "\uff0c" if cjk else ", "

    return _DASH.sub(repl, text)


def contains_source_span(span: str, body: str) -> bool:
    """An exact span in the source or its existing model-visible punctuation.

    Keep source snapshots unchanged; the transport's comma spelling must not
    reject a quote the model copied. No additional normalization or fuzzy matching.
    """
    return span in body or span in undash(body)


def legal(text: object) -> str:
    """Normalize validation inputs exactly as rendered because stripped controls can change a
    name.
    """
    return str(text).translate(_XML_FORBIDDEN)


def escape(text: object) -> str:
    """XML-escape text that will sit BETWEEN tags."""
    return _escape(legal(text))


def escape_attr(text: object) -> str:
    """XML-escape text that will sit inside a double-quoted attribute value."""
    return _escape(legal(text), {'"': "&quot;"})


def age(ts_ms: int, now: datetime) -> str:
    """Render age so readers can distinguish fresh statements from older relative dates."""
    seconds = max(0, int(now.timestamp() - ts_ms / 1000))
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{seconds // 60}m ago"
    if seconds < 172800:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def ago(delta_ms: int) -> str:
    """Format conversational durations at the domain layer so session code can share them
    without importing language modules.
    """
    minutes = max(delta_ms, 0) // 60_000
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 24 * 60:
        hours, rest = divmod(minutes, 60)
        return f"{hours} h {rest} min ago" if rest else f"{hours} h ago"
    return f"{minutes // (24 * 60)} d ago"


def evidence_time(then: datetime, now: datetime) -> str:
    """Date the evidence in the reader's zone without dating the read itself."""
    return f"{then.astimezone(now.tzinfo):%Y-%m-%d %a %H:%M}"


def event_time(ts_ms: int, now: datetime) -> str:
    return evidence_time(datetime.fromtimestamp(ts_ms / 1000, tz=now.tzinfo), now)


def stamp(ts_ms: int, now: datetime) -> str:
    """Include calendar time alongside age because questions about yesterday depend on day
    boundaries. The caller passes `now` already in the reader's zone.
    """
    return f"{event_time(ts_ms, now)} ({age(ts_ms, now)})"


def one_line(body: object) -> str:
    """Use the same line boundaries as the transcript reader so a sender cannot introduce an
    apparent extra turn. Preserve word boundaries.
    """
    return " ".join(
        part.strip() for part in str(body).splitlines() if part.strip()
    )


def clip(text: object, limit: int) -> str:
    """Collapse lines before clipping so no newline survives. Keep at least one character even
    below a limit of two so a required row remains visible.
    """
    line = one_line(text)
    if len(line) <= limit:
        return line
    return line[: max(limit - 1, 1)].rstrip() + "…"

