"""Show each document's revision time to inform whether to revise or start anew. Bound, collapse,
strip quotes and escape member-influenced titles so they cannot forge fields, rows or tags."""

from __future__ import annotations

from nora.domain.composed import compose_body
from nora.domain.identity import room_handle

from ..domain.blocks import ContextBlock, render_elements, render_group
from ..domain.documents_context import TITLE_CHARS, DocumentsView
from ..domain.prompt import evidence_time


def _title(text: str) -> str:
    # A straight quote would close the quote the line wraps the title in, and what
    # follows it could then pose as the id field (`x" · id <uuid>`).
    one = " ".join(text.replace('"', "'").split())
    return one if len(one) <= TITLE_CHARS else one[: TITLE_CHARS - 1].rstrip() + "…"


DOCUMENT_LEGEND = "rm = room, d = document, v = revision, at = revised at, text = title"


def render_documents(view: DocumentsView | None) -> ContextBlock | None:
    """The shared index: content, successful empty, or an unavailable read."""
    if view is None:
        return None
    body = render_elements(
        () if view.unavailable else (*view.lines, *view.put_away), tag="d",
        attrs=lambda line, _: (
            ("id", line.document_id), ("v", str(line.revision)),
            ("at", evidence_time(line.revised_at, view.now)),
            ("state", line.state if line.state != "active" else None),
        ),
        body=lambda line: _title(line.title) or "(untitled)",
    )
    attrs = (
        ("id", room_handle(view.room) if view.room else None),
        ("not_listed", str(view.not_listed) if view.not_listed else None),
        ("status", "unavailable" if view.unavailable else None),
    )
    return ContextBlock(
        name="documents", body=compose_body(render_group("rm", attrs, body)),
        attrs=(("legend", DOCUMENT_LEGEND),), when_empty="self_close",
    )
