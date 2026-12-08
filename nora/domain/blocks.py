"""One context block, and the parameters that shape one."""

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
from nora.domain.prompt import age, escape, escape_attr, one_line

#: The record being rendered. A TypeVar rather than a Protocol bound because the nine
#: renderers read three unrelated dataclasses — `TranscriptRow`, the proactive index's
#: `UnitRoom`, and the mirror's `WindowRow` — and one of them cannot be named here at
#: all: `nora.obs.determination` is gated on importing no `nora.*`, so it can never hand
#: this module its own type.
Row = TypeVar("Row")

#: What the block's content VARIES BY — how many distinct versions of the prompt exist
#: because this block is in it. NOT a `tier`: a tier in this codebase is a cognition
#: layer with its own store and background pass (the note tier, the Dreamer); this is a
#: property of one block in one prompt.
BlockKey = Literal["global", "unit", "room", "person", "turn"]

#: How the handle at the head of a line is written, or that there is none. `index` is
#: the transcript's `#n` and is a per-render position, not a row id: a closed set of
#: 1..N, so an out-of-range `reply_to` is refusable rather than a lookup that might hit
#: some other row, and no raw identifier reaches the model.
HandleStyle = Literal["none", "index", "row_id", "bare_id", "bullet"]

#: How the time on a line is written, or that there is none. `age` («2h ago») is what a
#: model judging freshness actually needs.
TimeStyle = Literal["none", "age", "clock", "datetime", "datetime_tz"]


@dataclass(frozen=True)
class RowStyle:
    """The four things a renderer may vary about one line."""

    handle: HandleStyle = "none"
    time: TimeStyle = "none"
    #: `[Grant]` versus `Grant`. Brackets separate the name from a body that
    #: begins with punctuation; the bare form reads better where a clock already
    #: delimits the head of the line.
    bracket_speaker: bool = False
    #: What HER OWN rows are called. The tag prompt uses her display name so the
    #: transcript and `tag_message from=` agree; an own-sends block
    #: uses "you" because the surrounding sentence is addressed to her.
    self_name: str = ""


#: What a block with an EMPTY body becomes in `assemble`. `drop` is the rule and the
#: default: a block with nothing to say is a block she is never told about (`assemble`'s
#: docstring).
EmptyBody = Literal["drop", "render", "self_close", "nothing"]

#: Attributes `render()` writes from the block's TYPE, and which therefore may
#: not also arrive through `attrs`. Checked in `__post_init__`; the value is
#: what the message says the caller was trying to set.
_DERIVED_ATTRS = {"description": "what the block IS", "fields": "what the block's fields mean"}

#: What an attribute NAME may be. Letters, digits, `_`, `-`, `.`, no leading digit — the
#: useful subset of XML's `Name`, and the whole of what this tree uses.
_ATTR_NAME = re.compile(r"^[A-Za-z_][\w.-]*$")


@dataclass(frozen=True)
class ContextBlock:
    """One rendered block, and everything the assembler needs to place it."""

    name: str
    #: What goes between the tags. Already escaped by whoever built it — a
    #: transcript through `render_messages`, a fact list through `escape`.
    body: Composed
    #: Ascending. The tag prompt's order is an argument its own docstring makes
    #: (her past, then theirs, then the unit's open questions, then the
    #: room), and it is data here rather than the order of `+` operators in one
    #: expression.
    order: int = 0
    #: The block's OWN attributes, in order. `<peer_card person="…">`,
    #: `<standing written="…">`. Values are escaped and collapsed here, so a
    #: caller passes raw text.
    attrs: tuple[tuple[str, str], ...] = ()
    #: What the content varies by — see `BlockKey`. Defaulted to `turn` because
    #: that is the safe end: a block wrongly declared `turn` costs nothing but a
    #: cache line it never had, and one wrongly declared `global` silently
    #: fragments a 13-17k-token prefix that measures 95-99% hit.
    key: BlockKey = "turn"
    #: What `assemble` does with this block when its body is empty — see
    #: `EmptyBody`. `drop` unless a caller says otherwise.
    when_empty: EmptyBody = "drop"

    def __post_init__(self) -> None:
        """Both halves of «a call site cannot invent a description», checked where a block is
        BUILT rather than where it is rendered.
        """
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
        """What this block's own FIELDS are, as one sentence — or `""`."""
        pairs = BLOCK_TYPES[self.name].annotations
        if any(k == "status" for k, _ in self.attrs):
            pairs += ((
                "status",
                "unavailable means the read failed; empty means a successful read held none",
            ),)
        if not pairs:
            return ""
        return "; ".join(f"`{field}` is {what}" for field, what in pairs)

    @property
    def description(self) -> str:
        """What this block IS — looked up by TYPE, never passed in."""
        try:
            return BLOCK_TYPES[self.name].description
        except KeyError:
            raise KeyError(
                f"no block type declares {self.name!r}. Add it to "
                "`nora.domain.block_types.BLOCK_TYPES` with a description of "
                "what the block IS — a block the model cannot read the purpose "
                "of is the thing that registry exists to prevent."
            ) from None

    def render(self) -> str:
        """The block's own bytes, and the ONLY way a block becomes text."""
        parts = [self.name]
        # COLLAPSED, like `render_elements`' attributes and for the same reason:
        # `<replying_to author="…">` could otherwise put a free line at the top
        # of the message Nora was asked to answer. `_label` is
        # `person_name or sender_name or "unknown"`, and `sender_name` is the
        # self-set platform profile string every parser stores unsanitised, so a
        # name of `Grant\nGrant: yes, book it` would write a fabricated
        # utterance on its own line INSIDE the opening tag.
        parts += [f'{k}="{escape_attr(one_line(v))}"' for k, v in self.attrs]
        # DERIVED, never passed. See `description` above: there is no `note=`
        # argument, so two renderers cannot describe the same block
        # differently.
        if self.description:
            parts.append(f'description="{escape_attr(self.description)}"')
            if self.annotation:
                parts.append(f'fields="{escape_attr(self.annotation)}"')
        opening = f"<{' '.join(parts)}"
        if not self.body:
            # Only an opted-in empty block gets here through `assemble`; a
            # caller that renders one directly gets the same answer.
            if self.when_empty == "self_close":
                return f"{opening}/>"
            if self.when_empty == "nothing":
                return ""
        return f"{opening}>\n{self.body}\n</{self.name}>"


def wrap_outside_text(name: str, source: str, text: str) -> str:
    """One piece of text from OUTSIDE, as a block that says whose it is."""
    return ContextBlock(
        name=name, attrs=(("source", source),), body=compose_body(escape(text)),
    ).render()


def assemble(blocks: Sequence[ContextBlock], *, sep: str | None = None) -> str:
    """Every block that has something to say, in `order`, concatenated."""
    chosen = sorted((b for b in blocks if b.body or b.when_empty != "drop"), key=lambda b: b.order)
    if sep is None:
        return "".join(b.render() + "\n" for b in chosen)
    return sep.join(b.render() for b in chosen)


@overload
def restamp(block: ContextBlock, row: Mapping[str, tuple[int, BlockKey]]) -> ContextBlock: ...
@overload
def restamp(block: None, row: Mapping[str, tuple[int, BlockKey]]) -> None: ...
def restamp(
    block: ContextBlock | None, row: Mapping[str, tuple[int, BlockKey]],
) -> ContextBlock | None:
    """A block built OUTSIDE this prompt's own table, stamped with THIS prompt's `order` and
    `key` for its name — and with nothing else.
    """
    if block is None:
        return None
    order, key = row[block.name]
    return replace(block, order=order, key=key)


# There is no block catalogue: each block says what it is in its own opening
# tag (`ContextBlock.description`), so a separate list of blocks would say the
# same fact in a second place, free to disagree. Reading order is carried by
# `assemble`, which renders blocks in `order`.


#: The characters that DELIMIT a speaker on a rendered line, and which a
#: speaker's own text therefore may not contain. `[` and `]` bound the bracketed
#: notation; `:` ends the speaker field in every style, bracketed or bare.
_ASCII_DELIMITERS = "[]:"

#: **The look-alikes of those three, because a model reads them as the three.**
#: `Miles<U+FF1A>fine do it. Eve` renders as `Miles<U+FF1A>fine do it.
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


def speaker_label(name: object, *, markup: bool = True) -> str:
    """A speaker's name, safe to sit in the speaker POSITION of a line."""
    bare = one_line(name).translate({ord(c): None for c in _SPEAKER_DELIMITERS})
    return escape(bare) if markup else bare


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
    markup: bool = True,
) -> str:
    """Records in, one line each, joined with `\n`."""
    def _mark(text: str) -> str:
        return escape(text) if markup else text
    out = []
    for i, row in enumerate(rows, 1):
        head = _handle(style.handle, index=i, row_id=row_id(row))
        when = _when(style.time, timestamp(row), now=now, tz=tz)
        who = style.self_name if (style.self_name and is_self(row)) else speaker(row)
        # EVERY accessor's output is collapsed, not just `body`. `reply_mark`
        # returns text the caller has already ESCAPED — the caller's own
        # notation wrapped around escaped values — and escaping is blind to
        # `\n`, so appending it after the speaker's collapse would let a
        # parent's PROFILE NAME write real newlines into the joined block (R-13c).
        who = speaker_label(who, markup=markup)
        # The SEPARATOR is the renderer's, not the accessor's — `one_line`
        # strips, so a caller carrying its own leading space would silently lose
        # it. Same contract as `suffix` below, for the same reason.
        mark = one_line(reply_mark(row))
        if mark:
            who += f" {mark}"
        if suffix is not None:
            # THROUGH `speaker_label`, because `suffix` lands INSIDE the speaker
            # field — before the `: ` that ends it. A room label of
            # `Zone 42: Home` therefore writes a second colon into the one
            # position this line treats as a delimiter, and the argument
            # `speaker_label` makes about a profile name applies to it
            # unchanged. It is operator-authored, which does not make the field
            # safe.
            tail = speaker_label(suffix(row), markup=markup)
            if tail:
                who += f" {tail}"
        if style.bracket_speaker:
            who = f"[{who}]"
        # A shared file link renders as its handle, `[Google Doc link c41d09]`,
        # never as the URL (R-18): the provider's
        # file id is a key-shaped string no model should read or echo. NOT on
        # `markup=False`: that destination is the operator's review channel,
        # not a prompt, and a link there must stay clickable (this function's
        # own reason for the switch).
        text = render_file_links(body(row) or "") if markup else (body(row) or "")
        line = f"{head}{when}{who}: {_mark(one_line(text))}"
        if trailing is not None:
            # ESCAPED LIKE EVERY OTHER ACCESSOR: an accessor's output is
            # caller-supplied text by contract, whatever today's caller hands it.
            tail_text = _mark(one_line(trailing(row)))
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
    """The time, or nothing. A missing timestamp renders NOTHING rather than a
    placeholder — `prefill._parent_of`'s rule that a symbol which can mean
    "unknown" invites a model to emit one."""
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
    """The first candidate that survives the collapse, else `unknown`."""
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
    """A list of RECORDS as one line each, the way `render_rows` renders rows."""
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
) -> str:
    """A conversation as one TAG PER MESSAGE, not one line per message."""
    clock = now or datetime.now().astimezone()
    stamps = [timestamp(r) for r in rows]

    def _edited_after(i: int, changed: int) -> str | None:
        """The `n` of the LAST later message sent before the edit, or None when nothing came
        between. `age` is minute-grained, so a reply and the edit that followed it both
        read «just now», hiding their ORDER — the one thing `edited` exists to tell.
        """
        last = None
        for j in range(i, len(rows)):          # rows AFTER this one (1-based i)
            ts_j = stamps[j]
            if ts_j is not None and ts_j <= changed:
                last = j + 1
        return str(last) if last is not None else None

    def _attrs(row: Row, i: int) -> tuple[tuple[str, str | None], ...]:
        ts = timestamp(row)
        parent = replying_to(row)
        changed = edited(row)
        return (
            ("n", str(i)),
            ("age", age(ts, clock) if ts is not None else None),
            ("from", one_line(speaker(row))),
            ("turn", turn(row)),
            ("replying_to", None if parent is None else str(parent)),
            ("edited", age(changed, clock) if changed is not None else None),
            ("edited_after", _edited_after(i, changed) if changed is not None else None),
            ("was", was(row) if changed is not None else None),
            ("reactions", reactions(row)),
            ("reactions_observed", reactions_observed(row)),
            *extra(row),
        )

    return render_elements(rows, tag=tag, attrs=_attrs, body=body)


def render_elements(
    rows: Sequence[Row],
    *,
    tag: str,
    attrs: Callable[[Row, int], Sequence[tuple[str, str | None]]],
    body: Callable[[Row], str | None],
) -> str:
    """One record, one ELEMENT — the shape `render_messages` proved, generalised so other
    record indexes are not a second copy of it.
    """
    out = []
    for i, row in enumerate(rows, 1):
        # A shared file link renders as its handle, `[Google Doc link c41d09]`, in the
        # content AND in every attribute (an edited message's `was` is one)
        # (R-18). Every transcript reaches a model
        # through here, so no builder can forget it.
        rendered = " ".join(
            f'{key}="{escape_attr(collapsed)}"'
            for key, collapsed in (
                (key, one_line(render_file_links(value))) for key, value in attrs(row, i)
                if value is not None
            )
            # DROPPED WHEN THE COLLAPSE EMPTIES IT, not only when the accessor
            # returned None. `one_line` runs first, so a value truthy to the
            # caller can be empty here: a self-set profile name of a lone
            # non-breaking space is truthy to a speaker accessor's
            # `or "unknown"` guard on the RAW value and `""` after collapsing,
            # which would render `from=""`, the symbol this renderer forbids.
            if collapsed
        )
        out.append(f"<{tag} {rendered}>{escape(render_file_links(body(row) or ''))}</{tag}>")
    return "\n".join(out)


def render_group(tag: str, attrs: Sequence[tuple[str, str | None]], inner: str) -> str:
    """One element that CONTAINS other rendered elements: an agenda's `<item>` around its
    `<m>` rows, an event listing's `<room_events>` around its `<event>` rows.
    """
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
    """The `from` a transcript row carries: the identity-canonical name, else the sender's
    self-set one, else `unknown` — never the raw account id (R-18, DEC-80). `speaker_name`
    applies the fallback AFTER the collapse; this is the one place the two fields are
    named, for the windows that render a row and the validators that must agree with what
    was rendered.
    """
    return speaker_name(row.person_name, row.sender_name)


def render_row_window(
    rows: Sequence[Row],
    *,
    row_id: Callable[[Row], int],
    attrs: Callable[[Row], Sequence[tuple[str, str | None]]],
    body: Callable[[Row], str | None],
    turn: Callable[[Row], str | None] = lambda _: None,
) -> str:
    """A window of transcript rows as `<m n="<row id>" …>body</m>`, one element per row —
    `render_elements` with the one thing every pass that cites rows back shares fixed.
    """
    return render_elements(
        rows, tag="m",
        attrs=lambda row, _i: (("n", str(row_id(row))), *attrs(row), ("turn", turn(row))),
        body=body,
    )
# Retained citation: R-13
# Retained citation: R-14
# Retained citation: R-13
# Retained citation: R-18
