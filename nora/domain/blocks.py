"""Render typed context blocks with stable descriptions, explicit ordering and
shared escaping. A record's contents must never create another record boundary or
impersonate another speaker."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from typing import Literal, Protocol, TypeVar, overload

from nora.domain.block_types import BLOCK_TYPES

# Re-exported: the declared-occasion test matches the nora.domain.blocks import surface.
from nora.domain.blocks_declared import (
    BlockDeclaration as BlockDeclaration,
)
from nora.domain.blocks_declared import (
    assemble_declared as assemble_declared,
)
from nora.domain.composed import Composed, compose_body
from nora.domain.external_files import render_file_links
from nora.domain.prompt import age, escape, escape_attr, event_time, one_line

# Accessors let unrelated record types share rendering without requiring a common base.
Row = TypeVar("Row")

# Scope describes what can change the bytes. Even a rarely edited room block would
# fragment the shared prefix cache, so keep narrower scopes in the turn.
BlockKey = Literal["global", "unit", "room", "person", "turn"]

# Transcript indices limit replies to visible rows. Grounding uses persistent row IDs.
# Bare IDs avoid adjacent bracketed fields.
HandleStyle = Literal["none", "index", "row_id", "bare_id", "bullet"]

# Use age for freshness and local clock or date for calendar comparisons.
TimeStyle = Literal["none", "age", "clock", "datetime", "datetime_tz"]


@dataclass(frozen=True)
class RowStyle:
    """Presentation options only. No style can bypass escaping or one-line
    rendering."""

    handle: HandleStyle = "none"
    time: TimeStyle = "none"
    #: `[Grant]` versus `Grant`. Brackets separate the name from a body that
    #: begins with punctuation; the bare form reads better where a clock already
    #: delimits the head of the line.
    bracket_speaker: bool = False
    #: What HER OWN rows are called. The tag prompt uses her display name so the
    #: transcript and `message_to_consider sender=` agree; an own-sends block
    #: uses "you" because the surrounding sentence is addressed to her.
    self_name: str = ""


# Drop empty blocks unless the prompt requires an explicit empty element, a
# self-closing tag or an empty slot preserving separators.
EmptyBody = Literal["drop", "render", "self_close", "nothing"]

#: Attributes `render()` writes from the block's TYPE, and which therefore may
#: not also arrive through `attrs`. Checked in `__post_init__`; the value is
#: what the message says the caller was trying to set.
_DERIVED_ATTRS = {"description": "what the block IS", "fields": "what the block's fields mean"}

# Restrict names to a safe XML subset because only attribute values are escaped.
_ATTR_NAME = re.compile(r"^[A-Za-z_][\w.-]*$")


@dataclass(frozen=True)
class ContextBlock:
    """A rendered body with placement and scope. The block type owns its description
    and field meanings."""

    name: str
    #: What goes between the tags. Already escaped by whoever built it — a
    #: transcript through `render_messages`, a fact list through `escape`.
    body: Composed
    # Sort ascending so the prompt's reading order is independent of collection order.
    order: int = 0
    #: The block's OWN attributes, in order. `<peer_card person="…">`,
    #: `<intentions_and_situations written="…">`. Values are escaped and collapsed here, so a
    #: caller passes raw text.
    attrs: tuple[tuple[str, str], ...] = ()
    # Default to turn, the safe end: a wrong turn costs a cache line, a wrong global silently
    # fragments a cached prefix that measures 95-99% hit.
    key: BlockKey = "turn"
    #: What `assemble` does with this block when its body is empty — see
    #: `EmptyBody`. `drop` unless a caller says otherwise.
    when_empty: EmptyBody = "drop"

    def __post_init__(self) -> None:
        """Validate names and reserve derived attributes before assembly. Empty
        bodies could otherwise mask invalid names, and duplicate attributes could
        override the type's description."""
        if not isinstance(self.body, Composed):
            raise TypeError("ContextBlock.body requires a Composed value")
        for key, _ in self.attrs:
            if not _ATTR_NAME.match(key):
                raise ValueError(
                    f"<{self.name}> passes an attribute named {key!r}. A name "
                    "is written into the opening tag RAW — only values are "
                    "escaped — so anything outside `[A-Za-z_][\\w.-]*` can "
                    "put bytes in that tag that no reader will parse the way "
                    "the caller meant."
                )
            if key in _DERIVED_ATTRS:
                raise ValueError(
                    f"<{self.name}> passes {key}={_DERIVED_ATTRS[key]}, which "
                    "`render()` derives from the block's type. Two of them on "
                    "one element is not well-formed and the first one wins. "
                    "Change the type in `nora.domain.block_types` instead."
                )
        # Raises on an unknown name; see `description`.
        _ = self.description

    @property
    def annotation(self) -> str:
        """Describe this type's fields in the block itself so their meanings travel
        with the data."""
        return self._fields(shared=False)

    def _fields(self, *, shared: bool) -> str:
        pairs = BLOCK_TYPES[self.name].annotations
        if not pairs:
            return ""
        if legend := dict(self.attrs).get("legend"):
            declared = legend.split(", ")
            pairs = tuple((k, v) for k, v in pairs if f"{k} = {v}" not in declared)
        if shared:
            pairs = tuple(pair for pair in pairs if pair[0] not in ("cause", "limit"))
        elif any(k == "status" for k, _ in self.attrs) and "status" not in dict(pairs):
            pairs += (("status", "unavailable means the read failed; empty means a successful read "
                       "held none; partial means the read stopped at a limit and more may exist"),)
        if not pairs:
            return ""
        return "; ".join(f"`{field}` is {what}" for field, what in pairs)

    @property
    def description(self) -> str:
        """Derive the description from the block type so callers cannot supply
        conflicting definitions."""
        try:
            return BLOCK_TYPES[self.name].description
        except KeyError:
            raise KeyError(
                f"no block type declares {self.name!r}. Add it to "
                "`nora.domain.block_types.BLOCK_TYPES` with a description of "
                "what the block IS — a block the model cannot read the purpose "
                "of is the thing that registry exists to prevent."
            ) from None

    def render(self, *, shared: bool = False) -> str:
        """Render the block through a single boundary for escaping and type-owned
        metadata."""
        parts = [self.name]
        # Collapse attributes to one line so an author name cannot introduce a separate
        # prompt line.
        parts += [f'{k}="{escape_attr(one_line(v))}"' for k, v in self.attrs]
        # DERIVED, never passed. See `description` above: there is no `note=`
        # argument, so two renderers cannot describe the same block
        # differently.
        if self.description:
            parts.append(f'description="{escape_attr(self.description)}"')
            if fields := self._fields(shared=shared):
                parts.append(f'fields="{escape_attr(fields)}"')
        opening = f"<{' '.join(parts)}"
        if not self.body:
            # Only an opted-in empty block gets here through `assemble`; a
            # caller that renders one directly gets the same answer.
            if self.when_empty == "self_close":
                return f"{opening}/>"
            if self.when_empty == "nothing":
                return ""
        if self.name == "clock":
            return f"{opening}>{self.body}</clock>"
        return f"{opening}>\n{self.body}\n</{self.name}>"


def wrap_outside_text(name: str, source: str, text: str) -> str:
    """Wrap external content with its source so a quoted instruction remains
    attributable to its author."""
    return ContextBlock(
        name=name, attrs=(("source", source),), body=compose_body(escape(text)),
    ).render()


def assemble(blocks: Sequence[ContextBlock], *, sep: str | None = None) -> str:
    """Assemble in declared order, applying each block's empty-body policy before
    joining."""
    chosen = sorted((b for b in blocks if b.body or b.when_empty != "drop"), key=lambda b: b.order)
    legend = any(b.name == "lessons" for b in chosen)
    shared_types = {
        "profiles", "intentions_and_situations", "connected_records",
        "since_yesterday", "intention_due_now", "lessons",
    }
    rendered = (b.render(shared=legend and b.name in shared_types) for b in chosen)
    if sep is None:
        return "".join(text + "\n" for text in rendered)
    return sep.join(rendered)


def engagement_order(blocks: Sequence[ContextBlock]) -> tuple[ContextBlock, ...]:
    """Place graph evidence before the volatile floor, including when reads fail."""
    prefix = (
        "tool_catalogue", "rooms", "members", "lessons", "profiles",
        "intentions_and_situations", "connected_records", "since_yesterday",
    )
    return tuple(sorted(blocks, key=lambda b: (
        prefix.index(b.name) if b.name in prefix else len(prefix)
    )))


@overload
def restamp(block: ContextBlock, row: Mapping[str, tuple[int, BlockKey]]) -> ContextBlock: ...
@overload
def restamp(block: None, row: Mapping[str, tuple[int, BlockKey]]) -> None: ...
def restamp(
    block: ContextBlock | None, row: Mapping[str, tuple[int, BlockKey]],
) -> ContextBlock | None:
    """Apply this prompt's order and scope to an existing block while preserving its
    content."""
    if block is None:
        return None
    order, key = row[block.name]
    return replace(block, order=order, key=key)


# Each opening tag identifies its block. A second catalogue could disagree.


#: The characters that DELIMIT a speaker on a rendered line, and which a
#: speaker's own text therefore may not contain. `[` and `]` bound the bracketed
#: notation; `:` ends the speaker field in every style, bracketed or bare.
_ASCII_DELIMITERS = "[]:"

# Include forms that normalize to delimiters and similar punctuation because
# full-width colons can imply a new speaker. Keep ordinary CJK brackets and
# script-specific letters and marks that legitimately occur in names.
_LOOKALIKE_DELIMITERS = (
    "\uff1a"  # FULLWIDTH COLON
    "\ufe55"  # SMALL COLON
    "\ufe13"  # PRESENTATION FORM FOR VERTICAL COLON
    "\uff3b"  # FULLWIDTH LEFT SQUARE BRACKET
    "\uff3d"  # FULLWIDTH RIGHT SQUARE BRACKET
    "\ufe47"  # PRESENTATION FORM FOR VERTICAL LEFT SQUARE BRACKET
    "\ufe48"  # PRESENTATION FORM FOR VERTICAL RIGHT SQUARE BRACKET
    "\u2a74"  # DOUBLE COLON EQUAL (NFKC: `::=`)
    "\ua789"  # MODIFIER LETTER COLON
    "\u2236"  # RATIO
    "\u2982"  # Z NOTATION TYPE COLON
    "\u205a"  # TWO DOT PUNCTUATION
    "\u0589"  # ARMENIAN FULL STOP
    "\u05c3"  # HEBREW PUNCTUATION SOF PASUQ
)
_SPEAKER_DELIMITERS = _ASCII_DELIMITERS + _LOOKALIKE_DELIMITERS


def speaker_label(name: object) -> str:
    """Neutralize speaker delimiters and look-alikes in untrusted profile names. XML
    escaping and newline removal alone still allow a name to impersonate another
    speaker."""
    return escape(plain_speaker_label(name))


def plain_speaker_label(name: object) -> str:
    """Normalize a stored speaker name before any presentation escaping."""
    return one_line(name).translate({ord(c): None for c in _SPEAKER_DELIMITERS})


def render_rows(
    rows: Sequence[Row],
    *,
    style: RowStyle,
    speaker: Callable[[Row], str],
    body: Callable[[Row], str | None],
    timestamp: Callable[[Row], int | None] = lambda _: None,
    row_id: Callable[[Row], object] = lambda _: "",
    is_self: Callable[[Row], bool] = lambda _: False,
    reply_mark: Callable[[Row], str] = lambda _: "",
    suffix: Callable[[Row], str] | None = None,
    trailing: Callable[[Row], str] | None = None,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> str:
    """Render one record per line. Collapse every accessor's output so no field can
    introduce an apparent second record."""
    out = []
    for i, row in enumerate(rows, 1):
        head = _handle(style.handle, index=i, row_id=row_id(row))
        when = _when(style.time, timestamp(row), now=now, tz=tz)
        who = style.self_name if (style.self_name and is_self(row)) else speaker(row)
        # Collapse even pre-escaped reply markers. Escaping alone leaves line breaks
        # intact.
        who = speaker_label(who)
        # The SEPARATOR is the renderer's, not the accessor's — `one_line`
        # strips, so a caller carrying its own leading space would silently lose
        # it. Same contract as `suffix` below, for the same reason.
        mark = one_line(reply_mark(row))
        if mark:
            who += f" {mark}"
        if suffix is not None:
            # The suffix sits inside the speaker field. A colon in a room label could
            # end it early.
            tail = speaker_label(suffix(row))
            if tail:
                who += f" {tail}"
        if style.bracket_speaker:
            who = f"[{who}]"
        # Render a shared file handle because the raw provider URL may contain a
        # key-shaped ID.
        text = render_file_links(body(row) or "")
        # Collapse before escaping: a collapse after it can land inside an entity and emit `&am`.
        line = f"{head}{when}{who}: {escape(one_line(text))}"
        if trailing is not None:
            # ESCAPED LIKE EVERY OTHER ACCESSOR: an accessor's output is
            # caller-supplied text by contract, whatever today's caller hands it.
            tail_text = escape(one_line(trailing(row)))
            if tail_text:
                line += f" {tail_text}"
        out.append(line.lstrip() if not head else line)
    return "\n".join(out)


def _handle(style: HandleStyle, *, index: int, row_id: object) -> str:
    if style == "index":
        return f"#{index} "
    if style == "row_id":
        return f"[{row_id}] "
    if style == "bare_id":
        return f"{row_id} "
    if style == "bullet":
        return "- "
    return ""


def _when(style: TimeStyle, ts: int | None, *, now: datetime | None, tz: tzinfo | None) -> str:
    """Omit missing time so no placeholder can be mistaken for evidence."""
    if style == "none" or ts is None:
        return ""
    if style == "age":
        return f"({age(ts, now or datetime.now().astimezone())}) "
    moment = datetime.fromtimestamp(ts / 1000, tz=tz)
    if style == "clock":
        return f"[{moment:%H:%M}] "
    if style == "datetime_tz":
        return f"[{moment:%Y-%m-%d %a %H:%M %Z}] "
    return f"[{moment:%Y-%m-%d %a %H:%M}] "


def speaker_name(*candidates: object, unknown: str = "unknown") -> str:
    """Choose the first nonempty name after collapsing whitespace, falling back to
    unknown."""
    for candidate in candidates:
        # `None` is SKIPPED rather than collapsed: `one_line` stringifies, so
        # `one_line(None)` is the four characters `None` — truthy, and would be
        # the rendered author of every unmapped sender.
        if candidate is None:
            continue
        collapsed = one_line(candidate)
        if collapsed:
            return collapsed
    return unknown


def render_bullets(items: Iterable[object], *, mark: str = "- ") -> str:
    """Render one bullet per record. Collapse every field to prevent embedded text
    from starting another bullet."""
    return "\n".join(
        f"{mark}{escape(text)}"
        # Model-authored conclusions and cards ride here and may hold raw file
        # links: render the handle.
        for text in (one_line(render_file_links(str(item))) for item in items)
        if text
    )


def render_messages(
    rows: Sequence[Row],
    *,
    speaker: Callable[[Row], str],
    body: Callable[[Row], str | None],
    timestamp: Callable[[Row], int | None],
    replying_to: Callable[[Row], int | None] = lambda _: None,
    tag: str = "m",
    now: datetime | None = None,
    edited: Callable[[Row], int | None] = lambda _: None,
    was: Callable[[Row], str | None] = lambda _: None,
    turn: Callable[[Row], str | None] = lambda _: None,
    reactions: Callable[[Row], str | None] = lambda _: None,
    reactions_observed: Callable[[Row], str | None] = lambda _: None,
    extra: Callable[[Row], Sequence[tuple[str, str | None]]] = lambda _: (),
    start: int = 1,
    stable: bool = False,
) -> str:
    """Delimit messages with escaped elements so embedded newlines cannot forge
    another message."""
    clock = now or datetime.now().astimezone()
    stamps = [timestamp(r) for r in rows]

    def _edited_after(i: int, changed: int) -> str | None:
        """Locate the last intervening message because minute-grained ages can hide edit order."""
        later = [j + start for j in range(i - start + 1, len(rows))
                 if stamps[j] is not None and stamps[j] <= changed]  # type: ignore[operator]
        return str(later[-1]) if later else None

    def _attrs(row: Row, i: int) -> tuple[tuple[str, str | None], ...]:
        ts = timestamp(row)
        parent = replying_to(row)
        changed = edited(row)
        return (
            ("n", str(i)),
            ("at", event_time(ts, clock) if ts is not None else None),
            ("s", one_line(speaker(row))),
            ("turn", turn(row)),
            ("to", None if parent is None else str(parent)),
            ("e", event_time(changed, clock) if changed is not None else None),
            ("after", _edited_after(i, changed) if changed is not None else None),
            ("was", was(row) if changed is not None else None),
            ("reactions", reactions(row)),
            ("reactions_observed", reactions_observed(row)),
            *extra(row),
        )

    return render_elements(rows, tag=tag, attrs=_attrs, body=body, start=start)


def render_elements(
    rows: Sequence[Row],
    *,
    tag: str,
    attrs: Callable[[Row, int], Sequence[tuple[str, str | None]]],
    body: Callable[[Row], str | None],
    start: int = 1,
) -> str:
    """Render each record as one element. Keep untrusted attributes and content
    separate from structural markup."""
    out = []
    for i, row in enumerate(rows, start):
        # Replace file URLs in attributes as well as bodies because edit history can
        # repeat the raw ID.
        rendered = " ".join(
            f'{key}="{escape_attr(collapsed)}"'
            for key, collapsed in (
                (key, one_line(render_file_links(value))) for key, value in attrs(row, i)
                if value is not None
            )
            # Omit values that become empty after collapsing, including whitespace-only
            # input.
            if collapsed
        )
        out.append(f"<{tag} {rendered}>{escape(render_file_links(body(row) or ''))}</{tag}>")
    return "\n".join(out)


def graph_result_status(name: str, text: str) -> str | None:
    """Read the outer status of a rendered graph tool result, never its record text."""
    if name not in ("graph_read", "graph_search") or not isinstance(text, str):
        return None
    match = re.fullmatch(rf'<{name} status="(\w+)"[^>]*(?:/>|>.*</{name}>)', text, re.S)
    return match[1] if match else None


def render_group(tag: str, attrs: Sequence[tuple[str, str | None]], inner: str) -> str:
    """Nest rendered elements under one group so the enclosing block can explain
    shared fields once."""
    for name in (tag, *(k for k, _ in attrs)):
        if not _ATTR_NAME.match(name):
            raise ValueError(
                f"{name!r} is not a legal element or attribute name: it is "
                "written into the tag RAW, so only `[A-Za-z_][\\w.-]*` may be."
            )
    keys = [k for k, _ in attrs]
    twice = sorted({k for k in keys if keys.count(k) > 1})
    if twice:
        raise ValueError(
            f"<{tag}> is given {twice} twice: two of one name on an element is not "
            "well-formed XML, and the first is the one most readers take."
        )
    for key in keys:
        if key in _DERIVED_ATTRS:
            raise ValueError(
                f"<{tag}> is given `{key}`, which a block's TYPE writes "
                f"({_DERIVED_ATTRS[key]}) and an element must not carry a second."
            )
    rendered = "".join(
        f' {key}="{escape_attr(collapsed)}"'
        for key, collapsed in ((k, one_line(v)) for k, v in attrs if v is not None)
        if collapsed
    )
    if not inner:
        return f"<{tag}{rendered}/>"
    return f"<{tag}{rendered}>\n{inner}\n</{tag}>"


class _Spoken(Protocol):
    """A row that carries who said it — `TranscriptRow`'s two name fields, read
    by attribute because this module cannot import the model that has them."""

    @property
    def person_name(self) -> str | None: ...
    @property
    def sender_name(self) -> str | None: ...


def row_speaker(row: _Spoken) -> str:
    """Prefer the canonical name, then the profile name, then unknown. Never expose
    account IDs as speaker names."""
    return speaker_name(row.person_name, row.sender_name)


def render_row_window(
    rows: Sequence[Row],
    *,
    row_id: Callable[[Row], int],
    attrs: Callable[[Row], Sequence[tuple[str, str | None]]],
    body: Callable[[Row], str | None],
    turn: Callable[[Row], str | None] = lambda _: None,
) -> str:
    """Render transcript windows with persistent row IDs so downstream citations
    identify the recorded message."""
    return render_elements(
        rows, tag="m",
        attrs=lambda row, _i: (("n", str(row_id(row))), *attrs(row), ("turn", turn(row))),
        body=body,
    )
