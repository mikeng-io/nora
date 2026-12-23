"""A card on a line of hers in a portal room (docs/design/web/cards.md): what the line keeps of
it, what it says and where it names records, and the key its pictures are read by."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor

RecordKind = Literal["thread", "person", "place", "document", "offer", "draft"]

_SHA256_CHARS = 64
_HEX = frozenset("0123456789abcdef")


@dataclass(frozen=True, slots=True)
class Card:
    """A checked card: its specification, every record in it named by the id the API gives that
    record, and the content hashes of the pictures it names."""

    spec: dict[str, Any]
    media: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NamedRecord:
    """A place in a card that names a record: `held[key]` is its handle or id."""

    kind: RecordKind
    path: str
    held: Any
    key: Any

    @property
    def name(self) -> str:
        return str(self.held[self.key])


def _blocks(spec: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any], str]]:
    """Each block's type, its props and their pointer, in reading order."""
    stack: list[tuple[Mapping[str, Any], str]] = [(spec["root"], "/root")]
    while stack:
        node, where = stack.pop()
        yield node["type"], node.get("props") or {}, f"{where}/props"
        children = node.get("children") or ()
        stack.extend((children[i], f"{where}/children/{i}")
                     for i in range(len(children) - 1, -1, -1))


def named_records(spec: Mapping[str, Any]) -> Iterator[NamedRecord]:
    """Every record a checked card names, in reading order."""
    for kind, props, at in _blocks(spec):
        if kind == "Open":
            yield NamedRecord(props["kind"], f"{at}/id", props, "id")
        elif kind == "Offer":
            yield NamedRecord("offer", f"{at}/id", props, "id")
        elif kind == "Draft":
            yield NamedRecord("draft", f"{at}/id", props, "id")
        elif kind == "Compare" and "offer" in props:
            yield NamedRecord("offer", f"{at}/offer", props, "offer")
        elif kind == "Map":
            for index in range(len(props.get("ids", ()))):
                yield NamedRecord("place", f"{at}/ids/{index}", props["ids"], index)
            for index in range(len(props.get("people", ()))):
                yield NamedRecord("person", f"{at}/people/{index}", props["people"], index)


def card_words(spec: Mapping[str, Any]) -> tuple[str, ...]:
    """Every string a card says, in reading order: all but its records' and pictures' names."""
    ids = {(id(record.held), record.key) for record in named_records(spec)}

    def _said(value: Any) -> Iterator[str]:
        if isinstance(value, str):
            yield value
        elif isinstance(value, (dict, list)):
            for key, item in value.items() if isinstance(value, dict) else enumerate(value):
                if (id(value), key) not in ids and key != "media":
                    yield from _said(item)

    return tuple(said for _, props, _ in _blocks(spec) for said in _said(props))


def _numbers(spec: Mapping[str, Any]) -> Iterator[str]:
    """The numbers a Chart or a Figure draws, each after its label."""
    for kind, props, _ in _blocks(spec):
        drawn = props["data"] if kind == "Chart" else [props] if kind == "Figure" else []
        for one in drawn:
            for number in (one.get("value"), one.get("target")):
                if isinstance(number, (int, float)):
                    yield f"{one['label']} {number}"


#: What Markdown and Mermaid take away or turn into another character when a text is drawn.
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~\n])")
_DIAGRAM_ENTITY = re.compile(r"(?<!&)#([0-9]+|[A-Za-z]+);")
_LABEL_TAG = re.compile(r"</?(?:br|b|i|em|strong|u|s|sub|sup|small|code)[ \t]*/?>", re.IGNORECASE)
_LINE_MARK = re.compile(r"(?m)^[ \t]*(?:>[ \t]?|[-+*][ \t]+|#{1,6}[ \t]+)+")
_MARKUP = re.compile(r"[*`]+|(?<![0-9A-Za-z])_+|_+(?![0-9A-Za-z])")


def _drawn(text: str) -> str:
    """`text` with its character references and escapes resolved and its markup gone."""
    text = _DIAGRAM_ENTITY.sub(
        lambda m: f"&{'#' if m[1].isdigit() else ''}{m[1]};", _ESCAPED.sub(r"\1", text))
    return _MARKUP.sub("", _LINE_MARK.sub("", _LABEL_TAG.sub("", html.unescape(text))))


def card_texts(spec: Mapping[str, Any]) -> tuple[str, str]:
    """All a card says, its drawn numbers included, for a screen to read: as it was written, and
    as its reader sees it."""
    said = "\n".join((*card_words(spec), *_numbers(spec)))
    return said, _drawn(said)


#: Between two lines of a card and between two cells of one row: no text of a position spans one.
LINE_END, CELL_END = "\n¶\n", "\n§\n"
_LABEL_END = 16


def card_lines(spec: Mapping[str, Any]) -> tuple[str, str]:
    """What a card says, line by line, to look for positions in: every text on its own, a value
    after its label or the end of its column's name, and the cells of a row beside each other. As
    written and as drawn."""
    lines = [*card_words(spec), *_numbers(spec)]
    for kind, props, _ in _blocks(spec):
        if kind in ("Facts", "Compare"):
            held = [props] if kind == "Facts" else props.get("options", ())
            facts = [fact for one in held for fact in one.get("items", one.get("facts", ()))]
            lines += [f"{fact.get('label', '')} {fact['value']}" for fact in facts]
        elif kind == "Table":
            names = [name[-_LABEL_END:] for name in props["columns"]]
            for row in (*props["rows"], props.get("footer", ())):
                lines.append(CELL_END.join(row))
                lines += [f"{name} {cell}" for name, cell in zip(names, row, strict=False) if name]
    said = LINE_END.join(lines)
    return said, _drawn(said)


def card_record(card: Card) -> dict[str, Any]:
    """What a line keeps of its card in `raw_json`."""
    return {"card": {"spec": card.spec, "media": list(card.media)}}


def read_card(raw_json: str | None) -> Card | None:
    """The card a line keeps, or None."""
    raw = json.loads(raw_json) if raw_json else {}
    held = raw.get("card") if isinstance(raw, dict) else None
    if not isinstance(held, dict) or not isinstance(held.get("spec"), dict):
        return None
    return Card(held["spec"], tuple(str(sha) for sha in held.get("media", ())))


def encode_card_key(row_id: int, sha256: str) -> str:
    """An opaque key naming a line and a picture of its card. It grants nothing."""
    return encode_cursor({"v": 1, "c": row_id, "h": sha256})


def decode_card_key(token: str) -> tuple[int, str] | None:
    """`(row_id, sha256)` for a well-formed key of a card's picture, else None."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    if set(data) != {"v", "c", "h"} or type(data["v"]) is not int or data["v"] != 1:
        return None
    row_id, sha256 = data["c"], data["h"]
    if type(row_id) is not int or not 0 < row_id < 2**31:
        return None
    if not isinstance(sha256, str) or len(sha256) != _SHA256_CHARS or not set(sha256) <= _HEX:
        return None
    return row_id, sha256


def is_card_key(token: str) -> bool:
    """Whether `token` is shaped as the key of a card's picture, so its owner answers for it."""
    return decode_card_key(token) is not None
