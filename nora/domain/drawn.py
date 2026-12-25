"""What a reader sees of a text once its Markdown or diagram is drawn. Every screen of a card or a
document reads by it, so that no way of writing hides a word from one."""

from __future__ import annotations

import html
import re

#: What Markdown and Mermaid take away or turn into another character when a text is drawn.
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~\n])")
_DIAGRAM_ENTITY = re.compile(r"(?<!&)#([0-9]+|[A-Za-z]+);")
_LABEL_TAG = re.compile(r"</?(?:br|b|i|em|strong|u|s|sub|sup|small|code)[ \t]*/?>", re.IGNORECASE)
_LINE_MARK = re.compile(r"(?m)^[ \t]*(?:>[ \t]?|[-+*][ \t]+|#{1,6}[ \t]+)+")
_MARKUP = re.compile(r"[*`]+|(?<![0-9A-Za-z])_+|_+(?![0-9A-Za-z])")


def as_drawn(text: str) -> str:
    """`text` with its character references and escapes resolved and its markup gone."""
    text = _DIAGRAM_ENTITY.sub(
        lambda m: f"&{'#' if m[1].isdigit() else ''}{m[1]};", _ESCAPED.sub(r"\1", text))
    return _MARKUP.sub("", _LINE_MARK.sub("", _LABEL_TAG.sub("", html.unescape(text))))
