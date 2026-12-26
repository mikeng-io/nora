"""What a reader sees of a text once its Markdown or diagram is drawn. Every screen of a card or a
document reads by it, so that no way of writing hides a word from one."""

from __future__ import annotations

import html
import re

#: What Markdown and Mermaid take away or turn into another character when a text is drawn.
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~\n])")
_DIAGRAM_ENTITY = re.compile(r"(?<!&)#([0-9]+|[A-Za-z]+);")
#: Prose reads a reference only with its end, and none longer than a character needs.
_PROSE_REFERENCE = re.compile(
    r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
#: What no number of a character needs: `html.unescape` fails on thousands of digits.
_PADDED, _NO_CHARACTER = re.compile(r"&#0{8,}(?=[0-9])"), re.compile(r"&#0*[1-9][0-9]{7,};?")
#: A break parts two words, but no Chinese sentence, which has no space to lose.
_PARTING_BREAK = re.compile(r"(?<=[0-9A-Za-z])<br[ \t]*/?>(?=[0-9A-Za-z])", re.IGNORECASE)
_LABEL_TAG = re.compile(r"</?(?:br|b|i|em|strong|u|s|sub|sup|small|code)[ \t]*/?>", re.IGNORECASE)
_LINE_MARK = re.compile(r"(?m)^[ \t]*(?:>[ \t]?|[-+*][ \t]+|#{1,6}[ \t]+)+")
_MARKUP = re.compile(r"[*`]+|(?<![0-9A-Za-z])_+|_+(?![0-9A-Za-z])")


def as_drawn(text: str, *, diagram: bool = True) -> str:
    """`text` with its character references and escapes resolved and its markup gone. Without
    `diagram` it is prose, where a number between `#` and `;` stays one."""
    text = _ESCAPED.sub(r"\1", text)
    if not diagram:
        # Markdown takes its marks first: what a reference then gives is only text.
        return _PROSE_REFERENCE.sub(lambda m: html.unescape(m[0]), _unmarked(text))
    text = _DIAGRAM_ENTITY.sub(lambda m: f"&{'#' if m[1].isdigit() else ''}{m[1]};", text)
    return _unmarked(html.unescape(_NO_CHARACTER.sub("\ufffd", _PADDED.sub("&#", text))))


def _unmarked(text: str) -> str:
    return _MARKUP.sub("", _LINE_MARK.sub("", _LABEL_TAG.sub("", _PARTING_BREAK.sub(" ", text))))
