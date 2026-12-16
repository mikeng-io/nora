"""Shared presentation for frozen eval reports."""

from __future__ import annotations

import html
import json
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

HKT = ZoneInfo("Asia/Hong_Kong")

CSS = """
html { color-scheme: light; }
html, body { background: #ffffff; color: #1a1a1a; }
body { font-family: system-ui, sans-serif; margin: 2em auto; max-width: 72em;
       line-height: 1.45; }
h1, h2, h3, h4 { margin: 1.2em 0 .3em; }
table { border-collapse: collapse; margin: .4em 0; }
td, th { border: 1px solid #ccc; padding: .25em .6em; text-align: left;
         vertical-align: top; font-size: .92em; }
pre { background: #f6f6f6; border: 1px solid #ddd; padding: .6em;
      overflow-x: auto; white-space: pre-wrap; word-break: break-word; }
details { margin: .3em 0; }
.status-PASS { color: #1a7a1a; } .status-FAIL { color: #a01010; }
.status-ERROR { color: #a01010; font-weight: bold; }
.status-REVIEW, .status-UNKNOWN, .status-cannot_tell { color: #a06000; }
.status-met { color: #1a7a1a; } .status-not_met { color: #a01010; }
.status-no_session { color: #7a6a2f; font-weight: bold; }
.summary { color: #333; }
.not-recorded { color: #777; font-style: italic; }
.tool-ok { color: #1a7a1a; } .tool-refused, .tool-unavailable { color: #a01010; }
.tool-nothing_found { color: #a06000; }
.wake { border-top: 2px solid #999; margin-top: 1.5em; padding-top: .5em; }
.case { border-top: 4px solid #333; margin-top: 2em; padding-top: .5em; }
"""


def esc(value: Any) -> str:
    return html.escape("not recorded" if value is None else str(value))


def value_size(value: Any) -> str:
    size = len(json.dumps(value, ensure_ascii=False,
                          default=str).encode())
    return f"{size:,} bytes"


def when(ms: Any) -> str:
    if not isinstance(ms, (int, float)):
        return esc(ms)
    utc = datetime.fromtimestamp(ms / 1000, UTC)
    hkt = utc.astimezone(HKT)
    return (f"{utc.strftime('%Y-%m-%d %H:%M:%S')} UTC "
            f"({hkt.strftime('%Y-%m-%d %H:%M:%S')} Asia/Hong_Kong)")


def block(name: str, value: Any) -> str:
    """One context block, collapsed with its size; absent is said."""
    if value is None:
        return f'<details><summary>{esc(name)} — ' \
               '<span class="not-recorded">not recorded</span></summary></details>'
    body = value if isinstance(value, str) else json.dumps(
        value, indent=2, ensure_ascii=False, default=str)
    return (f"<details><summary>{esc(name)} — {esc(value_size(value))}"
            f"</summary><pre>{html.escape(body)}</pre></details>")


def key_values(rows: list[tuple[str, Any]]) -> str:
    return ("<table>" + "".join(
        f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in rows)
        + "</table>")


def badge(status: object, *, prefix: str = "status") -> str:
    return f'<span class="{esc(prefix)}-{esc(status)}">{esc(status)}</span>'
