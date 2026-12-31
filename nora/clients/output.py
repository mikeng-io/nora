"""Answers of the API as plain text for a person at a terminal."""

from __future__ import annotations

import json
from typing import Any


def printable(text: str) -> str:
    """`text` with every control character escaped: it may be anybody's words, and a terminal
    would obey them."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)


def _format_cell(value: Any) -> str:
    """Format one field value for plain-text output."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return printable(json.dumps(value, separators=(",", ":"), ensure_ascii=False))
    return printable(str(value))


def format_table(payload: Any) -> str:
    """Render a page payload or single item mapping as a plain column-aligned table."""
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        rows = payload["items"]
    elif isinstance(payload, dict):
        rows = [payload]
    elif payload is None:
        return ""
    else:
        return f"{_format_cell(payload)}\n"

    if not rows:
        return "(no items)\n"
    if not all(isinstance(row, dict) for row in rows):
        return "\n".join(_format_cell(row) for row in rows) + "\n"

    columns = list(dict.fromkeys(str(key) for row in rows for key in row))
    if not columns:
        return "(no fields)\n"
    table = [[printable(col) for col in columns],
             *([_format_cell(row.get(col)) for col in columns] for row in rows)]
    widths = [max(len(line[idx]) for line in table) for idx in range(len(columns))]
    return "".join(
        "  ".join(cell.ljust(widths[idx]) for idx, cell in enumerate(line)).rstrip() + "\n"
        for line in table)


def format_fields(payload: Any) -> str:
    """Render what an operation's record says, one field on a line; what is null is left out."""
    if not isinstance(payload, dict):
        return format_table(payload)
    said = {printable(str(name)): _format_cell(value) for name, value in payload.items()
            if value is not None and name not in ("kind", "outcome")}
    width = max(map(len, said), default=0)
    return "".join(f"{name.ljust(width)}  {value}\n" for name, value in said.items())
