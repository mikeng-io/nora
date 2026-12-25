"""What a reader sees of a text once its Markdown or diagram is drawn. Every screen of a card or a
document reads by it, so that no way of writing hides a word from one."""

from __future__ import annotations

import html
import re

#: What Markdown and Mermaid take away or turn into another character when a text is drawn.
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~\n])")
_DIAGRAM_ENTITY = re.compile(r"(?<!&)#([0-9]+|[A-Za-z]+);")
#: Markdown reads a reference only with its end; HTML, which a diagram's labels are, without too.
_REFERENCE = r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31})"
_MARKDOWN_REFERENCE = re.compile(f"{_REFERENCE};")
_DIAGRAM_REFERENCE = re.compile(f"{_REFERENCE};?")
_LABEL_TAG = re.compile(r"</?(?:br|b|i|em|strong|u|s|sub|sup|small|code)[ \t]*/?>", re.IGNORECASE)
_LINE_MARK = re.compile(r"(?m)^[ \t]*(?:>[ \t]?|[-+*][ \t]+|#{1,6}[ \t]+)+")
_MARKUP = re.compile(r"[*`]+|(?<![0-9A-Za-z])_+|_+(?![0-9A-Za-z])")


def as_drawn(text: str, *, diagram: bool = True) -> str:
    """`text` with its character references and escapes resolved and its markup gone. Without
    `diagram` it is prose, where a number between `#` and `;` stays one."""
    text = _ESCAPED.sub(r"\1", text)
    if diagram:
        text = _DIAGRAM_ENTITY.sub(
            lambda m: f"&{'#' if m[1].isdigit() else ''}{m[1]};", text)
    text = (_DIAGRAM_REFERENCE if diagram else _MARKDOWN_REFERENCE).sub(
        lambda m: html.unescape(m[0]), text)
    return _MARKUP.sub("", _LINE_MARK.sub("", _LABEL_TAG.sub("", text)))
