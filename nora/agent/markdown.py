"""Markdown emphasis in, real Signal styling out (DEC-82)."""

from __future__ import annotations

import logging
import re

from ..domain.ports import Style, Styled, TextStyle
from ..domain.utf16 import utf16_len

log = logging.getLogger("nora.agent.markdown")

# Markdown emphasis/heading syntax, as it actually reaches a chat client. See
# the module docstring for what each guard is holding off.
#
#   (?<!\*)(\*{1,3})(?!\*)  a COMPLETE run of 1-3 asterisks — this is what stops
#                           the engine matching half of a `**` pair, and what
#                           leaves `****` and `**/*.py` alone.
#   (?!\s)  …  (?<!\s)      no whitespace just inside either delimiter, which is
#                           what keeps `3 * 4` and `a * b * c` intact.
#   [^\n]+?                 single line only. Emphasis never spans a blank line,
#                           else two unrelated stray asterisks in different
#                           paragraphs would pair up and eat the text between.
_MD_EMPHASIS = re.compile(r"(?<!\*)(\*{1,3})(?!\*)(?!\s)([^\n]+?)(?<!\s)\1(?!\*)")
# `(?=\S)` so a bare `###` is left as literal text instead of being emptied —
# the strip must never turn a reply that would have been SENT into an R-4
# empty_reply refusal.
_MD_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(?=\S)", re.MULTILINE)

# `*x*` is one asterisk, `**x**` two, `***x***` three. Three maps to BOLD and
# not to bold-and-italic: Signal expresses that as two overlapping ranges, and
# a second range reproducing a nuance the model did not mean is more surface
# than the emphasis is worth.
_STYLE_BY_RUN = {1: Style.ITALIC, 2: Style.BOLD, 3: Style.BOLD}

# The substitution repeats until stable, capped at 3, because one pass over
# `**a *b* c**` takes the outer pair and leaves the inner one. The cap stops a
# pathological input from looping; the nesting produces an inner ITALIC inside
# an outer BOLD.
_MAX_PASSES = 3

# `(start, end, style)` in PYTHON CHARACTER offsets over the current string.
# Deliberately not `TextStyle`: these are intermediate, they get remapped by
# every later pass, and converting to UTF-16 once at the end means the
# expensive unit conversion never runs on an offset that is about to move.
_Span = tuple[int, int, Style]


class _Rewrite:
    """One left-to-right pass over a string: what was KEPT, and where it landed."""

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
        """`span`, in the coordinates of the string this pass produced."""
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
    """`text` with its Markdown syntax replaced by real Signal styling."""
    try:
        return _render(text)
    except Exception:                       # styling is decoration; text is not
        log.exception("markdown render failed; sending the draft unstyled")
        return Styled(text=text)


def strip_markdown(text: str) -> str:
    """The text half of `render_markdown` — Markdown syntax removed, no styling."""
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
    """One emphasis substitution, carrying the existing spans across it."""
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
    """Character spans over the FINAL text, converted to Signal's UTF-16 ranges."""
    return tuple(
        TextStyle(
            start=utf16_len(text[:start]),
            length=utf16_len(text[start:end]),
            style=style,
        )
        for start, end, style in sorted(spans, key=lambda span: (span[0], span[1]))
    )
