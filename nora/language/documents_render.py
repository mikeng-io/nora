"""Show each document's revision time to inform whether to revise or start anew. Bound, collapse,
strip quotes and escape member-influenced titles so they cannot forge fields, rows or tags."""

from __future__ import annotations

from nora.domain.composed import compose_body

from ..domain.blocks import ContextBlock, render_bullets
from ..domain.documents_context import TITLE_CHARS, DocumentLine, DocumentsView
from ..domain.prompt import evidence_time


def _title(text: str) -> str:
    # A straight quote would close the quote the line wraps the title in, and what
    # follows it could then pose as the id field (`x" · id <uuid>`).
    one = " ".join(text.replace('"', "'").split())
    return one if len(one) <= TITLE_CHARS else one[: TITLE_CHARS - 1].rstrip() + "…"


def _line(line: DocumentLine, view: DocumentsView) -> str:
    title = _title(line.title) or "(untitled)"
    return (
        f'"{title}" · id {line.document_id} · revision {line.revision} · '
        f"{evidence_time(line.revised_at, view.now)}"
    )


def render_documents(view: DocumentsView | None) -> ContextBlock | None:
    """The shared index: content, successful empty, or an unavailable read."""
    if view is None:
        return None
    rows = [_line(line, view) for line in view.lines] + [
        f"{line.state} · {_line(line, view)}" for line in view.put_away
    ]
    body = "" if view.unavailable else render_bullets(rows, mark="")
    return ContextBlock(
        name="documents",
        body=compose_body(body),
        when_empty="self_close",
        attrs=(
            *((("room", view.room),) if view.room else ()),
            *((("not_listed", str(view.not_listed)),) if view.not_listed else ()),
            *((("status", "unavailable"),) if view.unavailable else ()),
        ),
    )
