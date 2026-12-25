"""Check exports in Nora because the sandbox VM is untrusted. Stop at the first failed group;
a refusal is repairable and a checker error is never ok. Bound nodes before recursion because schema
cannot count them, then check schema and cross-field rules. Derive title, search text, canonical
bytes and hash once. Normalize NFC and integral floats so each document has one hash. A card
(docs/design/web/cards.md) is judged by the same code against its own schema and a smaller size."""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from nora.documents.drawn import as_drawn

MAX_BYTES = 256 * 1024
CARD_MAX_BYTES = 16 * 1024  # a page of messages carries and screens every card on it
MAX_NODES = 500
MAX_DEPTH = 8
MAX_CHILDREN = 200
READ_CHARS = 40_000
MAX_FINDINGS = 10
_MESSAGE_CHARS = 320  # our own sentences; content echoed from a document is capped at _ECHO_CHARS
_ECHO_CHARS = 40  # how much of the document a finding may repeat back to the model

_DOCUMENT_SCHEMA = "document.schema.json"
_CARD_SCHEMA = "card.schema.json"


@dataclass(frozen=True, slots=True)
class Finding:
    """One thing wrong with a document. `path` is a JSON Pointer into it ("" for the
    whole document), `rule` names the rule, `message` says what to change."""

    path: str
    rule: str
    message: str


@dataclass(frozen=True, slots=True)
class Checked:
    status: Literal["ok", "refused", "error"]
    findings: tuple[Finding, ...] = ()
    document: dict[str, Any] | None = None
    title: str = ""
    text: str = ""
    canonical: str = ""
    sha256: str = ""
    nodes: int = 0

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def summary(self) -> str:
        """The findings as lines the model can act on, capped."""
        lines = [f"{f.path or '(document)'}  {f.rule}: {f.message}" for f in self.findings]
        return "\n".join(lines)


def _refused(*findings: Finding) -> Checked:
    return Checked(status="refused", findings=findings)


def _clip(value: object, limit: int = _ECHO_CHARS) -> str:
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "..."


@functools.cache
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON number")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"the key {_clip(key)!r} appears twice in one object")
        seen[key] = value
    return seen


def _to_bytes(raw: bytes | str | dict[str, Any]) -> tuple[bytes | None, Finding | None]:
    """Round-trip even dicts through JSON so all limits apply and subclass lookups cannot lie."""
    if isinstance(raw, bytes):
        return raw, None
    # Judge the serialized value because callers store only the checked canonical bytes.
    try:
        text = raw if isinstance(raw, str) else json.dumps(raw, allow_nan=False, ensure_ascii=False)
        return text.encode("utf-8"), None
    except UnicodeEncodeError:
        return None, Finding("", "encoding", "a string holds an unpaired surrogate")
    except Exception as exc:  # noqa: BLE001 - a hostile object can raise anything while being written
        return None, Finding("", "json", f"cannot be written as JSON ({type(exc).__name__})")


def _parse(data: bytes, limit: int) -> tuple[Any, Finding | None]:
    if len(data) > limit:
        return None, Finding("", "size", f"{len(data)} bytes; the limit is {limit}")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, Finding("", "encoding", "the file is not valid UTF-8")
    try:
        return json.loads(text, parse_constant=_no_constant, object_pairs_hook=_no_duplicates), None
    except json.JSONDecodeError as exc:
        return None, Finding("", "json", _where_it_broke(text, exc))
    except (ValueError, RecursionError) as exc:
        return None, Finding("", "json", _clip(str(exc), _MESSAGE_CHARS) or "not valid JSON")


_CONTEXT_CHARS = 28


def _where_it_broke(text: str, exc: json.JSONDecodeError) -> str:
    """Mark the break in context and hint at unescaped quotes, hard to locate by offset alone."""
    start = max(0, exc.pos - _CONTEXT_CHARS)
    before = text[start : exc.pos].replace("\n", "\\n")
    after = text[exc.pos : exc.pos + _CONTEXT_CHARS].replace("\n", "\\n")
    return _clip(
        f"{exc.msg} at character {exc.pos}: ...{before}<<HERE>>{after}... "
        "Usual causes: an unescaped straight double quote inside a string, or a missing or "
        "extra comma.",
        _MESSAGE_CHARS,
    )


def _walk(node: Any, path: str = "") -> Iterator[tuple[dict[str, Any], str, int]]:
    """Walk depth first from depth zero using a stack to avoid recursion."""
    stack: list[tuple[Any, str, int]] = [(node, path, 0)]
    while stack:
        current, where, depth = stack.pop()
        if not isinstance(current, dict):
            continue
        yield current, where, depth
        kids = current.get("children")
        if isinstance(kids, list):
            for index in range(len(kids) - 1, -1, -1):
                stack.append((kids[index], f"{where}/children/{index}", depth + 1))


def _shape(document: Any) -> Finding | None:
    root = document.get("root") if isinstance(document, dict) else None
    for count, (node, where, depth) in enumerate(_walk(root, "/root"), start=1):
        if count > MAX_NODES:
            return Finding("/root", "nodes", f"more than {MAX_NODES} nodes; split the document")
        if depth > MAX_DEPTH:
            return Finding(where, "depth", f"nested deeper than {MAX_DEPTH} levels")
        kids = node.get("children")
        if isinstance(kids, list) and len(kids) > MAX_CHILDREN:
            return Finding(where, "width", f"more than {MAX_CHILDREN} children in one node")
    return None


# Postgres rejects NUL and UTF-8 cannot encode lone surrogates. Bidi overrides and isolates could
# misrepresent titles or code.
_BAD_CHAR = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
# A terminal colour or cursor sequence, which a runbook's pasted output carries.
_ANSI = re.compile("\x1b\\[[0-9;?]*[ -/]*[@-~]")


def _pointer(path: str, key: object) -> str:
    return f"{path}/{str(key).replace('~', '~0').replace('/', '~1')}"


def _characters(document: Any) -> Finding | None:
    """Allow ESC only for terminal output in Code text, where stripping rejects stray escapes."""
    stack: list[tuple[Any, str, bool]] = [(document, "", False)]
    while stack:
        value, path, code_text = stack.pop()
        if isinstance(value, str):
            # Only the `text` string itself may carry ESC, never its siblings.
            match = _BAD_CHAR.search(
                value.replace("\x1b", "") if code_text and path.endswith("/text") else value
            )
            if match:
                bad = match.group()
                rule = "unpaired_surrogate" if "\ud800" <= bad <= "\udfff" else "control_character"
                return Finding(path, rule, f"contains U+{ord(bad):04X}, which is not allowed")
        elif isinstance(value, dict):
            is_code = value.get("type") == "Code"
            for key, item in value.items():
                if _BAD_CHAR.search(key):
                    return Finding(path, "control_character", "a key contains a control character")
                # `code_text` marks a Code node's props dict, then its `text` inside it.
                next_flag = (is_code and key == "props") or (code_text and key == "text")
                stack.append((item, _pointer(path, key), next_flag))
        elif isinstance(value, list):
            stack.extend((item, _pointer(path, index), False) for index, item in enumerate(value))
    return None


_PATTERNS = {
    "url": "must be an http(s) address of printable ASCII, with no spaces",
    "asOf": "must be a date written YYYY-MM-DD",
    "media": "must be a media code (6 to 64 lowercase hex characters), never a web address",
    "source": (
        "must start with a diagram keyword (flowchart, graph, sequenceDiagram, stateDiagram-v2, "
        "stateDiagram, classDiagram, erDiagram, gantt, timeline, mindmap) and hold plain drawing "
        "instructions: no frontmatter, %%{, @{, click/link/callback statement, backslash, url() "
        "or unusual whitespace"
    ),
}


_CARD_PATTERNS = {
    **_PATTERNS,
    "text": (
        "a card holds no link: leave out [words](address), [name]: address and <address>, and "
        "lead to a record with an Open block"
    ),
    "date": "must be a date written YYYY-MM-DD",
    "at": "must be a time with its offset, such as 2026-12-22T18:00:00+08:00",
}


def _describe(error: ValidationError, patterns: Mapping[str, str]) -> str:
    """Describe failures without echoing long hostile values that could instruct the model."""
    # The stubs type these as `Any | Unset`; a ValidationError raised by iter_errors always
    # carries all three, so they are read as plain values.
    rule = str(error.validator)
    want = cast(Any, error.validator_value)
    got = cast(Any, error.instance)
    last = str(error.absolute_path[-1]) if error.absolute_path else ""
    if rule == "required":
        return "missing " + ", ".join(sorted(set(want) - set(got)))
    if rule == "additionalProperties":
        known = set(cast(Mapping[str, Any], error.schema).get("properties", {}))
        unknown = sorted(k for k in got if k not in known)
        shown = ", ".join(_clip(k) for k in unknown[:5])
        more = f" (and {len(unknown) - 5} more)" if len(unknown) > 5 else ""
        return f"unknown {'key' if len(unknown) == 1 else 'keys'}: {shown}{more}; remove"
    if rule == "enum":
        allowed = ", ".join(str(v) for v in want[:25])
        return f"{_clip(repr(got))} is not allowed; use one of: {allowed}"
    if rule == "const":
        return f"must be {want!r}"
    if rule == "type":
        return f"must be {want}"
    if rule == "not":
        kind = got.get("type", "this component") if isinstance(got, dict) else "this component"
        return f"a {_clip(kind)} cannot have children"
    if rule in ("minItems", "maxItems"):
        size = len(got) if hasattr(got, "__len__") else "?"
        return f"needs {'at least' if rule == 'minItems' else 'at most'} {want} items (has {size})"
    if rule in ("minLength", "maxLength"):
        size = len(got) if hasattr(got, "__len__") else "?"
        bound = "at least" if rule == "minLength" else "at most"
        return f"must be {bound} {want} characters (is {size})"
    if rule in ("minimum", "maximum"):
        return f"must be {'at least' if rule == 'minimum' else 'at most'} {want}"
    if rule == "pattern":
        return patterns.get(last, "does not have the required form")
    return _clip(f"breaks the schema rule {rule}", _MESSAGE_CHARS)


def _closest(error: ValidationError) -> Iterator[ValidationError]:
    """What is wrong with the form a block comes nearest to, where it may take several."""
    if error.validator != "anyOf" or not error.context:
        yield error
        return
    forms: dict[Any, list[ValidationError]] = {}
    for inner in error.context:
        forms.setdefault(inner.schema_path[0], []).append(inner)
    for inner in min(forms.values(), key=len):
        yield from _closest(inner)


def _schema_findings(document: Any, schema: str) -> list[Finding]:
    # Most useful first. A wrong `type` (a Markdown where a Section belongs) is the
    # finding that explains several below it, so it leads; then a missing or an
    # unknown key; then the detail. Within a rank, document order.
    def order(error: ValidationError) -> tuple[int, list[str]]:
        rule = str(error.validator)
        last = str(error.absolute_path[-1]) if error.absolute_path else ""
        if rule in {"const", "enum"} and last == "type":
            rank = 0
        elif rule in {"required", "additionalProperties", "not", "const", "enum"}:
            rank = 1
        else:
            rank = 2
        return rank, [str(p) for p in error.absolute_path]

    patterns = _CARD_PATTERNS if schema == _CARD_SCHEMA else _PATTERNS
    out: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    errors = (e for found in _validator(schema).iter_errors(document) for e in _closest(found))
    for error in sorted(errors, key=order):
        path = "".join(_pointer("", part) for part in error.absolute_path)
        key = (path, str(error.validator))
        if key in seen:
            continue
        seen.add(key)
        message = _clip(_describe(error, patterns), _MESSAGE_CHARS)
        out.append(Finding(path, str(error.validator), message))
        if len(out) == MAX_FINDINGS:
            break
    return out


def _minutes(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:])


def _schedule_findings(props: dict[str, Any], where: str) -> list[Finding]:
    """Compare times across fields because schema cannot detect invalid schedule placement."""
    out: list[Finding] = []
    start, end = _minutes(props["start"]), _minutes(props["end"])
    if end <= start:
        out.append(Finding(f"{where}/props/end", "schedule_axis", "end is not after start"))
        return out
    for lane_index, lane in enumerate(props["lanes"]):
        spans: list[tuple[int, int, int]] = []
        for index, block in enumerate(lane["blocks"]):
            at = f"{where}/props/lanes/{lane_index}/blocks/{index}"
            a, b = _minutes(block["from"]), _minutes(block["to"])
            if b <= a:
                out.append(Finding(at, "schedule_block", "to is not after from"))
            elif a < start or b > end:
                out.append(Finding(at, "schedule_block", "falls outside the start to end axis"))
            else:
                spans.append((a, b, index))
        spans.sort()
        for (_, prev_end, _), (next_start, _, index) in pairwise(spans):
            if next_start < prev_end:
                at = f"{where}/props/lanes/{lane_index}/blocks/{index}"
                out.append(
                    Finding(at, "schedule_overlap", "overlaps the block before it in the same row")
                )
    return out


def _rule_findings(document: dict[str, Any]) -> list[Finding]:
    out: list[Finding] = []

    def visit(node: dict[str, Any], where: str, in_card: bool) -> None:
        kind = node.get("type")
        props = node.get("props") or {}
        if kind == "Card" and in_card:
            out.append(
                Finding(
                    where,
                    "card_in_card",
                    "a Card inside a Card; use rows and dividers inside a panel",
                )
            )
        if kind == "Stat" and in_card:
            out.append(
                Finding(
                    where, "stat_in_card", "a Stat inside a Card; put Stats in a Grid beside it"
                )
            )
        if kind == "Table":
            width = len(props.get("columns", []))
            for index, row in enumerate(props.get("rows", [])):
                if len(row) != width:
                    out.append(
                        Finding(
                            f"{where}/props/rows/{index}",
                            "table_row_width",
                            f"{len(row)} cells but the table has {width} columns",
                        )
                    )
            footer = props.get("footer")
            if footer is not None and len(footer) != width:
                out.append(
                    Finding(
                        f"{where}/props/footer",
                        "table_footer_width",
                        f"{len(footer)} cells but the table has {width} columns",
                    )
                )
            align = props.get("align")
            if align is not None and len(align) != width:
                out.append(
                    Finding(
                        f"{where}/props/align",
                        "table_align_width",
                        f"{len(align)} alignments but the table has {width} columns",
                    )
                )
        if kind == "Progress" and props["value"] > props["max"]:
            out.append(
                Finding(f"{where}/props/value", "progress_over_max", "value is more than max")
            )
        if kind == "Chart" and props["kind"] == "donut":
            values = [d["value"] for d in props["data"]]
            if not 2 <= len(values) <= 8 or any(v <= 0 for v in values):
                out.append(
                    Finding(
                        f"{where}/props/data",
                        "donut_slices",
                        "a donut takes 2 to 8 slices, every value above zero",
                    )
                )
        if kind == "Compare" and sum(1 for o in props.get("options", ()) if o.get("best")) > 1:
            out.append(Finding(f"{where}/props/options", "one_best", "recommend one option only"))
        if kind == "Countdown" or (kind == "Figure" and "date" in props):
            try:
                date.fromisoformat(props["date"])
            except ValueError:
                out.append(Finding(f"{where}/props/date", "bad_date", "is not a real date"))
        if kind == "Schedule":
            out.extend(_schedule_findings(props, where))
        if kind == "Seating":
            capacity = props.get("capacity", 10)
            for index, table in enumerate(props["tables"]):
                seated = sum(seat.get("status") != "declined" for seat in table["seats"])
                if seated > capacity:
                    out.append(
                        Finding(
                            f"{where}/props/tables/{index}/seats",
                            "table_over_capacity",
                            f"{seated} guests at a table of {capacity}",
                        )
                    )
        if kind == "Sources":
            for index, item in enumerate(props.get("items", [])):
                as_of = item.get("asOf")
                if as_of is not None:
                    try:
                        date.fromisoformat(as_of)
                    except ValueError:
                        out.append(
                            Finding(
                                f"{where}/props/items/{index}/asOf",
                                "bad_date",
                                "is not a real date",
                            )
                        )
        for index, child in enumerate(node.get("children") or []):
            visit(child, f"{where}/children/{index}", in_card or kind == "Card")

    # Recursion here is bounded: the schema has already capped depth at MAX_DEPTH.
    visit(document["root"], "/root", False)
    return out


def _normalise(document: Any) -> tuple[Any, Finding | None]:
    """Normalize before checks so equivalent documents hash alike and NFC cannot bypass limits."""
    # Use NFC for strings and keys and canonicalize integral floats including -0.0 to integers. NFC
    # can expand text or change Mermaid tokens. Iterate because depth remains unbounded.
    box: dict[str, Any] = {}
    stack: list[tuple[Any, Any, Any, str]] = [(document, box, "root", "")]
    while stack:
        value, parent, key, path = stack.pop()
        if isinstance(value, str):
            parent[key] = unicodedata.normalize("NFC", value)
        elif (
            isinstance(value, float)
            and math.isfinite(value)
            and value == int(value)
            and abs(value) < 2**53
        ):
            parent[key] = int(value)
        elif isinstance(value, dict):
            made: dict[str, Any] = {}
            parent[key] = made
            for k, v in value.items():
                nk = unicodedata.normalize("NFC", k)
                if nk in made:
                    return None, Finding(
                        path,
                        "duplicate_key",
                        f"two keys are the same once normalised: {_clip(nk)!r}",
                    )
                made[nk] = None
                stack.append((v, made, nk, _pointer(path, nk)))
        elif isinstance(value, list):
            items: list[Any] = [None] * len(value)
            parent[key] = items
            stack.extend((v, items, i, _pointer(path, i)) for i, v in enumerate(value))
        else:
            parent[key] = value
    return box["root"], None


def _strip_ansi(document: Any) -> Finding | None:
    """Strip before NFC and validation so empty or newly adjacent text is checked as stored."""
    # Only Code text can still contain ESC. Reject stray escapes even before schema checks.
    root = document.get("root") if isinstance(document, dict) else None
    for node, where, _ in _walk(root, "/root"):
        props = node.get("props")
        if node.get("type") != "Code" or not isinstance(props, dict):
            continue
        text = props.get("text")
        if not isinstance(text, str):
            continue
        cleaned = _ANSI.sub("", text)
        if "\x1b" in cleaned:
            return Finding(
                f"{where}/props/text",
                "control_character",
                "contains U+001B outside a colour sequence",
            )
        props["text"] = cleaned
    return None


# Exclude delimiters from each scan so long runs of opening brackets cannot trigger quadratic
# rescans. An address holds brackets two deep, a label one.
_TITLE = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\((?:[^()\\]|\\.)*\))"""
_IN_ADDRESS = r"(?:[^()\s\\]|\\.|\((?:[^()\s\\]|\\.|\([^()\s]*\))*\))"
_ADDRESS = rf"(?:<[^<>\n]*>|(?!<){_IN_ADDRESS}+)"
_LABEL = r"(?:[^\[\]\\]|\\.|\[[^\[\]]*\])*"
_LINK = re.compile(
    rf"!?(?<!\\)\[(?P<label>{_LABEL})\]"
    rf"(?:\(\s*(?P<address>(?:{_ADDRESS}(?:\s+{_TITLE})?)?\s*\))|\[(?P<name>[^\[\]]*)\])?")
_REFERENCE = re.compile(
    rf"(?m)^[ \t]*\[(?P<name>[^\[\]]+)\]:[ \t]*{_ADDRESS}(?:[ \t]+{_TITLE})?[ \t]*$")
_AUTOLINK = re.compile(r"<[a-zA-Z][a-zA-Z0-9+.-]*:[^<>\s]*>|\b(?:https?|ftp)://\S+")
_MARKDOWN_NOISE = re.compile(r"(?m)^[ \t]*\d+\.[ \t]+|[~|]+")
_MARKDOWN_MARKS = re.compile(r"(?m)^[ \t]*(?:[#>]+|[-*+]|\d+\.)[ \t]+|[*_`~|]+")
_DIAGRAM_STYLE = re.compile(r"(?m)^[ \t]*(?:style|classDef|linkStyle|class)\b.*$")
_DIAGRAM_HEAD = re.compile(
    r"^(?:flowchart|graph|sequenceDiagram|stateDiagram-v2|stateDiagram|classDiagram|erDiagram|gantt"
    r"|timeline|mindmap)(?:[ \t]+(?:TB|TD|BT|RL|LR)\b)?"
)
_DIAGRAM_NOISE = re.compile(r"[-=.<>|\[\](){}:;\"'#]+")
_SPACE = re.compile(r"\s+")


def _squash(text: str) -> str:
    return _SPACE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def _name(text: str) -> str:
    return _squash(text).casefold()


def _markdown(text: str, drawn: bool) -> str:
    named = {_name(found["name"]) for found in _REFERENCE.finditer(text)}
    text = _REFERENCE.sub(" ", text)

    def label(link: re.Match[str]) -> str:
        shown = link["address"] is not None or _name(link["name"] or link["label"]) in named
        return link["label"] if shown else link[0]

    # Twice, for a picture stands inside a link.
    text = _LINK.sub(label, _LINK.sub(label, text))
    text = _AUTOLINK.sub(" ", text)
    if not drawn:
        return _squash(_MARKDOWN_MARKS.sub(" ", text))
    return _squash(_MARKDOWN_NOISE.sub(" ", as_drawn(text, diagram=False)))


def _diagram(text: str, drawn: bool) -> str:
    text = _DIAGRAM_STYLE.sub(" ", text)
    text = _DIAGRAM_HEAD.sub(" ", text, count=1)
    return _squash(_DIAGRAM_NOISE.sub(" ", as_drawn(text) if drawn else text))


def _strings(kind: str, p: dict[str, Any], drawn: bool = True) -> list[str]:
    """Yield searchable text in reading order, excluding URLs, media codes, colours and enums."""
    items = p.get("items", [])
    match kind:
        case "Page":
            return [p["title"], p.get("subtitle", "")]
        case "Section" | "Card":
            return [p.get("title", ""), p.get("description", "")]
        case "Markdown":
            return [_markdown(p["text"], drawn)]
        case "Table":
            return [
                p.get("caption", ""),
                *p["columns"],
                *(cell for row in p["rows"] for cell in row),
                *p.get("footer", []),
            ]
        case "Badge":
            return [p["text"]]
        case "KeyValue":
            return [s for i in items for s in (i["key"], i["value"])]
        case "Callout":
            return [p["title"], p.get("text", "")]
        case "Timeline":
            return [
                s
                for i in items
                for s in (
                    i["label"],
                    i["title"],
                    _markdown(i.get("text", ""), drawn),
                    *i.get("people", []),
                )
            ]
        case "Sources":
            return [s for i in items for s in (i["title"], i.get("note", ""))]
        case "Checklist":
            return [
                p.get("title", ""),
                *(s for i in items for s in (i["text"], i.get("note", ""), i.get("owner", ""))),
            ]
        case "Stat":
            return [p["label"], p["value"], p.get("detail", "")]
        case "Accordion":
            return [s for i in items for s in (i["title"], _markdown(i["text"], drawn))]
        case "Code":
            return [p.get("language", ""), p["text"]]
        case "Chart":
            unit = p.get("unit", "")
            return [p.get("title", ""), unit, p["caption"], *(d["label"] for d in p["data"])]
        case "Mermaid":
            return [p["caption"], _diagram(p["source"], drawn)]
        case "Map":
            return [p["caption"], *(pl["name"] for pl in p["places"])]
        case "Image":
            return [p["alt"], p.get("caption", "")]
        case "Progress":
            return [p["label"], p.get("detail", "")]
        case "Countdown":
            return [p["label"], p["date"], p.get("time", ""), p.get("detail", "")]
        case "Contact":
            return [
                s
                for i in items
                for s in (i["name"], i.get("role", ""), i.get("phone", ""), i.get("note", ""))
            ]
        case "Seating":
            return [
                p["caption"],
                *(
                    s
                    for t in p["tables"]
                    for s in (
                        t["name"],
                        t.get("label", ""),
                        *(
                            x
                            for g in t["seats"]
                            for x in (g["name"], g.get("role", ""), g.get("note", ""))
                        ),
                    )
                ),
            ]
        case "Schedule":
            # The times are searchable like a Timeline's labels: "who is on at 11:00".
            return [
                p["caption"],
                p["start"],
                p["end"],
                *(
                    s
                    for lane in p["lanes"]
                    for s in (
                        lane["name"],
                        *(
                            x
                            for b in lane["blocks"]
                            for x in (b["from"], b["to"], b["title"], b.get("note", ""))
                        ),
                    )
                ),
            ]
        case _:
            return []


def _said(document: dict[str, Any], drawn: bool) -> str:
    return "\n".join(
        part for node, _, _ in _walk(document["root"])
        for raw in _strings(node["type"], node.get("props", {}), drawn)
        if (part := _squash(raw))
    )


def marks_apart(document: dict[str, Any]) -> str:
    """The words of a checked spec as written, with a space for each mark, for a screen to read
    beside its `text`: words joined by marks are words to a reader."""
    return _said(document, drawn=False)


def readable(document: dict[str, Any]) -> str:
    """Plain reading order for a checked spec. Only place names leave a map."""
    lines: list[str] = []
    for node, _, _ in _walk(document["root"]):
        kind, props = node["type"], node.get("props", {})
        parts = [part for part in _strings(kind, props) if part]
        if kind in ("Page", "Section", "Card") and props.get("title"):
            prefix = {"Page": "#", "Section": "##", "Card": "###"}[kind]
            parts[0] = f"{prefix} {parts[0]}"
        elif kind == "Markdown":
            parts = [_squash(props["text"])]
        elif kind == "Callout":
            parts = ["> " + " - ".join(parts)]
        elif kind == "Table":
            rows = [props["columns"], *props["rows"], props.get("footer", [])]
            parts = [props.get("caption", ""), *(" | ".join(row) for row in rows if row)]
        elif kind == "Chart":
            parts = [props.get("title", ""), props["caption"]]
            parts.extend(f"{d['label']} {d['value']}{props.get('unit', '')}" for d in props["data"])
        elif kind == "Progress":
            parts.insert(1, f"{props['value']}/{props['max']}")
        elif "items" in props:
            parts = [props.get("title", "")]
            for item in props["items"]:
                fields = _strings(kind, {"items": [item]})
                parts.append("- " + " - ".join(field for field in fields if field))
        lines.extend(part for part in parts if part)
    return "\n".join(lines)


def check_document(raw: bytes | str | dict[str, Any]) -> Checked:
    """Judge one document. Never raises: a failure of the checker itself is
    `status="error"`, which no caller may read as `ok`."""
    return _check(raw, _DOCUMENT_SCHEMA, MAX_BYTES)


def check_card(raw: bytes | str | dict[str, Any]) -> Checked:
    """Judge one card as a document is judged; it has no title or text of its own to find it by."""
    return _check(raw, _CARD_SCHEMA, CARD_MAX_BYTES)


def _check(raw: bytes | str | dict[str, Any], schema: str, limit: int) -> Checked:
    try:
        data, problem = _to_bytes(raw)
        if data is None or problem:
            return _refused(problem or Finding("", "json", "unreadable"))
        document, problem = _parse(data, limit)
        if problem:
            return _refused(problem)
        problem = _shape(document) or _characters(document) or _strip_ansi(document)
        if problem:
            return _refused(problem)
        document, problem = _normalise(document)
        if problem:
            return _refused(problem)
        findings = _schema_findings(document, schema) or _rule_findings(document)
        if findings:
            return Checked(status="refused", findings=tuple(findings[:MAX_FINDINGS]))
        title, text = "", ""
        if schema == _DOCUMENT_SCHEMA:
            size = len(readable(document))
            if size > READ_CHARS:
                return _refused(Finding(
                    "", "text", f"{size} readable characters, limit {READ_CHARS}. "
                    "Shorten it or split it into linked documents.",
                ))
            title = str(document["root"]["props"]["title"])
            text = _said(document, drawn=True)
        canonical = json.dumps(
            document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        return Checked(
            status="ok",
            document=document,
            title=title,
            text=text,
            canonical=canonical,
            sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            nodes=sum(1 for _ in _walk(document["root"])),
        )
    except Exception as exc:  # noqa: BLE001 - the contract is "never raises"
        return Checked(
            status="error", findings=(Finding("", "checker_error", f"{type(exc).__name__}"),)
        )
