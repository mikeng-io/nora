"""Share the Markdown grammar with leak checks so they see the same text as recipients. Render
before composing mentions because edits shift ranges. On failure keep the plain draft because a
visible delimiter is safer than an incorrect style range."""

from __future__ import annotations

import logging
import re

from ..domain.ports import Style, Styled, TextStyle
from ..domain.utf16 import utf16_len

log = logging.getLogger("nora.agent.markdown")

# Require complete runs on one line so stray stars cannot pair across paragraphs or split a
# delimiter. Reject inner whitespace to preserve multiplication. No `\w` boundary guard: `\w`
# matches CJK, so `**投資**方面` would be half-stripped.
_MD_EMPHASIS = re.compile(r"(?<!\*)(\*{1,3})(?!\*)(?!\s)([^\n]+?)(?<!\s)\1(?!\*)")
# Require heading content so stripping a bare marker cannot empty the message.
_MD_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(?=\S)", re.MULTILINE)

# Map triple emphasis to bold because combined styles would require overlapping Signal ranges.
_STYLE_BY_RUN = {1: Style.ITALIC, 2: Style.BOLD, 3: Style.BOLD}

# Repeat for nested emphasis but cap passes at three to bound work.
_MAX_PASSES = 3

# Keep intermediate offsets in Python characters until the final wire text exists.
_Span = tuple[int, int, Style]


class _Rewrite:
    """Track surviving character positions so each rewrite can adjust earlier style ranges."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._kept: list[tuple[int, int, int]] = []
        self.length = 0

    def keep(self, text: str, start: int, end: int) -> None:
        """Copy `text[start:end]` through to the output, remembering where."""
        if end <= start:
            return
        self._parts.append(text[start:end])
        self._kept.append((start, end, self.length))
        self.length += end - start

    @property
    def text(self) -> str:
        return "".join(self._parts)

    def remap(self, span: _Span) -> _Span | None:
        """Shift spans around removed delimiters. Return None when all their characters disappear
        because nothing remains to style."""
        start, end, style = span
        new_start: int | None = None
        new_end: int | None = None
        for old_start, old_end, landed in self._kept:
            lo, hi = max(start, old_start), min(end, old_end)
            if lo >= hi:
                continue
            if new_start is None:
                new_start = landed + (lo - old_start)
            new_end = landed + (hi - old_start)
        if new_start is None or new_end is None or new_end <= new_start:
            return None
        return (new_start, new_end, style)


def render_markdown(text: str) -> Styled:
    """Convert Markdown to final text and Signal styling using a single grammar."""
    try:
        return _render(text)
    except Exception:                       # styling is decoration; text is not
        log.exception("markdown render failed; sending the draft unstyled")
        return Styled(text=text)


def strip_markdown(text: str) -> str:
    """Use the wire renderer for plain text so disclosure checks cannot drift."""
    return render_markdown(text).text


def _render(text: str) -> Styled:
    # Headings first, and they produce no span — Signal has no heading style,
    # so there is nothing to convert to and nothing to remap afterwards. Doing
    # them before any span exists is what keeps that true.
    text = _MD_HEADING.sub("", text)
    spans: tuple[_Span, ...] = ()
    for _ in range(_MAX_PASSES):
        text, spans, changed = _one_pass(text, spans)
        if not changed:
            break
    return Styled(text=text, styles=_as_text_styles(text, spans))


def _one_pass(text: str, spans: tuple[_Span, ...]) -> tuple[str, tuple[_Span, ...], bool]:
    """Carry spans across left-to-right matches. Any match removes delimiters and changes text."""
    matches = list(_MD_EMPHASIS.finditer(text))
    if not matches:
        return text, spans, False
    rewrite = _Rewrite()
    fresh: list[_Span] = []
    pos = 0
    for match in matches:
        rewrite.keep(text, pos, match.start())          # the text before it
        inner_start = rewrite.length
        rewrite.keep(text, match.start(2), match.end(2))  # the emphasised text
        if rewrite.length > inner_start:
            fresh.append((inner_start, rewrite.length, _STYLE_BY_RUN[len(match.group(1))]))
        pos = match.end()                               # the delimiters: dropped
    rewrite.keep(text, pos, len(text))
    carried = [moved for span in spans if (moved := rewrite.remap(span)) is not None]
    return rewrite.text, (*carried, *fresh), True


def _as_text_styles(text: str, spans: tuple[_Span, ...]) -> tuple[TextStyle, ...]:
    """Convert to UTF-16 only after all deletions so ranges match the wire text."""
    return tuple(
        TextStyle(
            start=utf16_len(text[:start]),
            length=utf16_len(text[start:end]),
            style=style,
        )
        # Sorted so two renders of one reply produce byte-identical parameters.
        for start, end, style in sorted(spans, key=lambda span: (span[0], span[1]))
    )
