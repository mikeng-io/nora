"""Share one renderer so views agree. Separate worker claims from outputs proved by tool results.
Blocks show only short Doing and Next lists. Reads include rounds, but anchors omit rounds to
hide spend. Escape tagged views here. Deliver plain Markdown because the room carrier escapes it
once."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Literal

from nora.domain.blocks import ContextBlock
from nora.domain.checkpoint import SECTIONS, Checkpoint, Outputs
from nora.domain.composed import compose_body
from nora.domain.prompt import ago, escape, evidence_time, one_line

Mode = Literal["block", "read", "anchor", "delivery"]

#: In the `<subagents>` block a running job carries at most this many items per list, each cut.
BLOCK_ITEMS = 3
BLOCK_ITEM_CHARS = 80

_HEADINGS = {"done": "Done", "doing": "Doing", "next": "Next", "decisions": "Decisions"}


def _cut(text: str, limit: int) -> str:
    one = " ".join(text.split())
    return one if len(one) <= limit else one[: limit - 1].rstrip() + "…"


def render_checkpoint(
    checkpoint: Checkpoint | None, outputs: Outputs | None, *, title: str, now: datetime,
    mode: Mode,
) -> str:
    """The checkpoint and outputs as markdown, or `""` when there is nothing to say (a job
    with no checkpoint that has made nothing)."""
    esc: Callable[[str], str] = (lambda s: s) if mode == "delivery" else (
        lambda s: escape(one_line(s))
    )
    lines: list[str] = []
    sections = ("doing", "next") if mode == "block" else SECTIONS
    if checkpoint is not None and not checkpoint.empty:
        for name in sections:
            items = checkpoint.section(name)
            if mode == "block":
                items = tuple(_cut(i, BLOCK_ITEM_CHARS) for i in items[:BLOCK_ITEMS])
            if items:
                lines.append(f"**{_HEADINGS[name]}**")
                lines += [f"- {esc(i)}" for i in items]
    if mode != "block" and outputs is not None and not outputs.empty:
        made: list[str] = []
        for doc_id, doc_title in outputs.documents:
            made.append(
                f"- document {esc(doc_title)} (id {esc(doc_id)})" if doc_title
                else f"- document id {esc(doc_id)}"
            )
        made += [f"- kept file {esc(f)}" for f in outputs.kept_files]
        if mode == "read" and outputs.rounds:
            made.append(f"- {outputs.rounds} model rounds so far")
        if made:
            lines.append("**Outputs** (recorded by code)")
            lines += made
    if not lines:
        return ""
    body = "\n".join(lines)
    if mode == "delivery":
        return body
    attrs: tuple[tuple[str, str], ...] = (("job", title),)
    if checkpoint is not None and not checkpoint.empty and checkpoint.at is not None:
        updated = (evidence_time(checkpoint.at, now) if mode == "block"
                   else ago(int((now - checkpoint.at).total_seconds() * 1000)))
        attrs += (("updated", updated),)
    return ContextBlock(name="subagent_checkpoint", body=compose_body(body), attrs=attrs).render()
