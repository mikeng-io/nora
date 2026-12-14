"""Index every standing note across its unit. The originating room routes promoted events only.
Omissions look like absence, so bound title and description at construction and retire stale
notes instead of ranking them. Omit unbounded closing conditions. Unwired callers supply an empty
sequence."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

from nora.domain.composed import compose_body

from ..domain.blocks import ContextBlock, render_elements
from ..domain.notes import Note, NoteRevision
from ..domain.prompt import age, escape


def render_note_rows(notes: Sequence[Note], *, today: int | None = None) -> str:
    """Escape titles as attributes and descriptions as content so separators and newlines cannot
    forge handles or entries. Number the caller's filtered sequence from one so writes resolve
    only displayed positions. The caller owns the envelope."""

    # Reading first protects writes. For speech, the transcript overrides private summaries. Hide
    # the apparatus but explicitly allow raising the subject so prohibitions do not silence useful
    # replies or conflict with direct questions.
    return render_elements(
        notes,
        tag="note",
        attrs=lambda n, i: (
            ("n", str(i)), ("title", n.title), ("about", _about(n.anchor_date, today)),
        ),
        body=lambda n: n.description,
    )


def standing_only(notes: Sequence[Note]) -> tuple[Note, ...]:
    """Share the ordered standing set with position lookup so retired notes never appear live beside
    replacements or shift write targets."""
    return tuple(n for n in notes if n.is_standing)


def render_notes(notes: Sequence[Note], *, today: int | None = None) -> ContextBlock:
    """The note index: every standing note, positionally numbered."""
    standing = standing_only(notes)
    return ContextBlock(
        name="notes",
        body=compose_body(render_note_rows(standing, today=today)),
        attrs=(("id_kind", "positional"),),
        when_empty="self_close",
    )


def today_block(when: date | str) -> ContextBlock:
    """Render the process-owned day without time or zone. Preserve invalid dates verbatim because
    anchors need a reference. Assembly requires even trusted bodies escaped. Callers control
    order and key."""
    text = f"{when:%Y-%m-%d %a}" if isinstance(when, date) else when
    return ContextBlock(name="today", body=compose_body(escape(text)))


def _about(anchor_date: int | None, today: int | None) -> str | None:
    """Omit absent anchors. Show the date without a clock and relative days otherwise."""
    if anchor_date is None:
        return None
    if today is None:
        return str(anchor_date)
    return _days_from(today, anchor_date)


def _as_date(yyyymmdd: int) -> date | None:
    try:
        return date(yyyymmdd // 10000, (yyyymmdd // 100) % 100, yyyymmdd % 100)
    except ValueError:
        return None


def _days_from(today: int, anchor: int) -> str:
    a, t = _as_date(anchor), _as_date(today)
    if a is None or t is None:
        return str(anchor)
    delta = (a - t).days
    stamp = f"{a:%a %-d %b}"
    return (
        f"{stamp}, today" if delta == 0
        else f"{stamp}, tomorrow" if delta == 1
        else f"{stamp}, yesterday" if delta == -1
        else f"{stamp}, in {delta} days" if delta > 0
        else f"{stamp}, {-delta} days ago"
    )



def anchor_attrs(anchor_date: int | None, today: date) -> tuple[tuple[str, str], ...]:
    """`anchor` and `anchor_is` for an open note: the day, and that day read
    against `today`. A value that is not a real day renders as written."""
    if anchor_date is None:
        return ()
    day = _as_date(anchor_date)
    if day is None:
        return (("anchor", str(anchor_date)),)
    delta = (day - today).days
    reading = (
        "today" if delta == 0
        else "tomorrow" if delta == 1
        else "yesterday" if delta == -1
        else f"in {delta} days" if delta > 0
        else f"{-delta} days ago"
    )
    return (("anchor", f"{day:%Y-%m-%d %a}"), ("anchor_is", reading))


#: `form` on an `<open_note>` whose body is not in the notebook's sections:
#: the input says what it is showing, so a legacy body is labelled as legacy
#: rather than offered as the format.
FORM_LEGACY = (
    "not in the notebook's sections: written before they existed, or added to "
    "without them"
)
#: `form` on an `<open_note>` rendered without its body, because the pass's
#: budget bound or its head could not be read.
FORM_NOT_SHOWN = "body not shown in this pass"


def open_note_parts(
    note: Note, head: NoteRevision | None, *, room: str, now: datetime, today: date,
    handle: str | None = None, changed: str | None = None,
    excerpt: int | None = None, form: str | None = None, body: bool = True,
) -> tuple[tuple[tuple[str, str], ...], str]:
    """Escape member-derived note fields. Callers supply block types because their field
    descriptions apply to every instance. Without an excerpt show the full body unless form marks
    omission for size."""
    attrs: tuple[tuple[str, str], ...] = (
        *((("id", handle),) if handle is not None else ()),
        ("title", note.title),
        ("room", room),
        ("written", age(note.created_at, now)),
        *((("revised", age(head.written_at, now)),) if head is not None else ()),
        *anchor_attrs(note.anchor_date, today),
    )
    if changed is not None:
        attrs += (("changed", changed),)
    if form is not None:
        attrs += (("form", form),)
    text = head.body.strip() if head is not None else ""
    if not body or head is None:
        shown_body = ""
    elif excerpt is not None and len(text) > excerpt:
        shown_body = (
            f"\nbody (its first {excerpt} characters; it runs longer):\n"
            f"{escape(text[:excerpt])}"
        )
    else:
        shown_body = f"\nbody:\n{escape(text)}"
    return attrs, (
        f"about: {escape(note.description)}\n"
        f"undecided: {escape(note.uncertainty)}\n"
        f"settled when: {escape(note.closing_condition)}"
        f"{shown_body}"
    )
