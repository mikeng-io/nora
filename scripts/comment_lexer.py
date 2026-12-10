"""Recognize comment spans without parsing the surrounding source grammar."""

from __future__ import annotations

import re
from collections.abc import Iterator

Span = tuple[int, int, bool]
_GO_TOKEN = re.compile(r"""['"`/]""")
_JS_WORD = re.compile(r"[\w$]+")
_WHITESPACE = re.compile(r"\s+")
_CONTROL = {"if", "while", "for", "with", "switch", "catch"}
_EXPECT_EXPRESSION = {
    "return",
    "case",
    "throw",
    "yield",
    "await",
    "new",
    "delete",
    "void",
    "typeof",
    "instanceof",
    "in",
    "of",
    "else",
    "do",
} | _CONTROL


def line_end(text: str, start: int) -> int:
    end = text.find("\n", start)
    return len(text) if end < 0 else end


def _comment(text: str, start: int) -> Span | None:
    if text.startswith("//", start):
        return start, line_end(text, start + 2), True
    if text.startswith("/*", start):
        end = text.find("*/", start + 2)
        return (start, len(text), False) if end < 0 else (start, end + 2, True)
    return None


def _quoted_end(text: str, start: int, quote: str) -> int:
    i = start + 1
    while i < len(text):
        ch = text[i]
        if ch == quote:
            return i + 1
        if ch == "\n":
            return i
        i += 2 if ch == "\\" and i + 1 < len(text) else 1
    return i


def go_comments(text: str) -> Iterator[Span]:
    i = 0
    while match := _GO_TOKEN.search(text, i):
        start = match.start()
        ch = match[0]
        if ch == "`":
            end = text.find("`", start + 1)
            i = len(text) if end < 0 else end + 1
        elif ch == "/":
            if comment := _comment(text, start):
                yield comment
                i = comment[1]
            else:
                i = start + 1
        else:
            i = _quoted_end(text, start, ch)


def _regex_end(text: str, start: int) -> int:
    i = start + 1
    in_class = False
    while i < len(text):
        ch = text[i]
        if ch == "\n":
            return i
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "/" and not in_class:
            return i + 1
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        i += 1
    return i


def _template_end(text: str, start: int) -> tuple[int, bool]:
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "`":
            return i + 1, False
        if ch == "$" and text.startswith("${", i):
            return i + 2, True
        i += 2 if ch == "\\" and i + 1 < len(text) else 1
    return i, False


def js_comments(text: str) -> Iterator[Span]:
    i, operand, template = 0, False, False
    previous = ""
    parens: list[bool] = []
    braces: list[bool | None] = []
    while i < len(text):
        if template:
            i, interpolation = _template_end(text, i)
            if interpolation:
                braces.append(None)
            template, operand = False, not interpolation
            continue
        if space := _WHITESPACE.match(text, i):
            i = space.end()
            continue
        start = i
        ch = text[i]
        i += 1
        if ch == "/":
            if comment := _comment(text, start):
                yield comment
                i = comment[1]
                continue
            jsx_close = start > 0 and text[start - 1] == "<"
            if not operand and not jsx_close:
                i = _regex_end(text, start)
                operand = True
            else:
                operand = False
        elif ch in {"'", '"'}:
            i = _quoted_end(text, start, ch)
            operand = True
        elif ch == "`":
            template = True
        elif word := _JS_WORD.match(text, start):
            ch = word[0]
            i = word.end()
            operand = previous == "." or ch not in _EXPECT_EXPRESSION
        elif ch == "(":
            parens.append(previous in _CONTROL and not operand)
            operand = False
        elif ch == ")":
            operand = not (parens and parens.pop())
            if not operand:
                ch = "control)"
        elif ch == "{":
            braces.append(
                previous in {"", ";", "}", "control)", ")", "else", "do", "try", "finally"}
            )
            operand = False
        elif ch == "}":
            block = braces.pop() if braces else True
            template = block is None
            operand = block is False
        elif ch in {"+", "-"} and text.startswith(ch, i):
            i += 1
        else:
            operand = ch == "]"
        previous = ch
