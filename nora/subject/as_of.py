"""Compare restored tag blocks byte for byte at turn time, including the historical media join.
Exclude peer cards and history because older stores lack reversible history. Exclude the live
catalogue and presence because admission and transport health are determined at turn start. Use
the same comparison offline and against recorded traces."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from nora.agent.prefill import TAG_HEADER, engagement_floor
from nora.agent.room import Room, trigger_message_ids
from nora.app.audience import RecordedRosterAt
from nora.domain.models import NormalizedMessage
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.infra.sql import create_readonly_sql_engine
from nora.persons import sanitize_unmapped

from .obtain import Subject

__all__ = [
    "LIVE_BLOCKS",
    "MEMORY_BLOCKS",
    "BlockDiff",
    "blocks_of",
    "compare_blocks",
    "render_tag_blocks",
]

MEMORY_BLOCKS: frozenset[str] = frozenset({"peer_card", "peer_history"})
LIVE_BLOCKS: frozenset[str] = frozenset({"tool_catalogue", "presence"})

#: One top-level block: its opening tag starts a line, its body is escaped
#: (so it cannot carry its own closing tag), its closing tag ends a line.
_BLOCK = re.compile(
    r"^<([a-z_]+)([^\n>]*[^/\n>])?>(?:\n.*?\n|[^\n<]*)</\1>$", re.MULTILINE | re.DOTALL)
# Compare self-closing presentations too. Status distinguishes failed reads from successful empty
# results.
_PRESENTATION = re.compile(r"^<([a-z_]+)([^\n>]*?)\s*/>$", re.MULTILINE)
_UNAVAILABLE = re.compile(r'\bstatus="unavailable"')
_CAUSE = re.compile(r'\bcause="([^"]+)"')


def blocks_of(prefill_text: str) -> dict[str, str]:
    """Each block of a tag turn's block message, keyed by name, self-closed ones included.

    A name that appears twice fails closed rather than keeping one of them."""
    out: dict[str, str] = {}
    blocks = list(_BLOCK.finditer(prefill_text))
    spans = [m.span() for m in blocks]
    top_level = (m for m in _PRESENTATION.finditer(prefill_text)
                 if not any(start <= m.start() < end for start, end in spans))
    for match in (*blocks, *top_level):
        key = match.group(1)
        if key in out:
            raise ValueError(f"block {key!r} appears twice; this is not one prefill")
        out[key] = match.group(0)
    return out


def _opening_tag(block_text: str) -> str:
    """The block's own opening tag, where its status attribute lives."""
    end = block_text.find(">")
    return block_text if end == -1 else block_text[:end + 1]


async def render_tag_blocks(
    subject: Subject, *, message: NormalizedMessage, now: datetime,
    row_id: int | None = None, prepare_lexical_index: bool = False,
) -> dict[str, str]:
    """Render through production at the given time with the roster recorded by then. Anchor
    the window on the already-stored tagging row as live turns do. Omit the live catalogue."""
    if prepare_lexical_index:
        import sqlalchemy as sa

        from nora import memory as memory_area
        from nora.infra.sql import create_sql_engine

        engine = create_sql_engine(subject.database_url)
        try:
            async with engine.begin() as conn:
                # One visibility hold for the whole rebuild, not a lock per searchable row.
                await conn.execute(sa.text("SELECT nora_graph_visibility_hold()"))
                await memory_area.wire.rebuild_graph_search(conn, subject.unit)
        finally:
            await engine.dispose()
    ctx = await subject.deps.assembler.assemble(request=EngagementRequest(
        message=message, decision=EngageDecision(engage=True, reason="tag"),
        tag_id=f"as-of-{uuid.uuid4().hex[:12]}",
    ))
    display_name = subject.cfg.doctrine.display_name
    now = now.astimezone(ZoneInfo(subject.cfg.cognition.timezone))
    tagger_name = (ctx.tagger.name if ctx.tagger is not None
                   else message.sender_name or sanitize_unmapped(message.sender_id))
    floor = engagement_floor(
        ctx, display_name=display_name, tagger_name=tagger_name,
        context_window=subject.cfg.store.context_window, now=now, catalogue="",
    )
    rosters = create_readonly_sql_engine(subject.database_url)
    try:
        room = Room(
            platform=message.platform, conversation_id=message.conversation_id,
            roster_source=RecordedRosterAt(rosters, message.platform, lambda: now),
            access=subject.deps.access,
            tagger=ctx.tagger,
            self_ids=frozenset(getattr(
                subject.deps.registry.identity_for(message.platform), "aliases", ())),
            trigger_message_ids=trigger_message_ids(
                ctx.transcript, sender_id=message.sender_id,
                timestamp=message.timestamp),
        )
        acts = getattr(subject.deps.record_store, "delivery_acts", None)
        scope = nullcontext() if acts is None else acts.pass_scope(
            ctx, "called", "", subject.deps.doctrine_store.get(applies_to="tag").sha256,
        )
        with scope:  # the live turn's scope, so graph handles stay unique across the prompt
            pre, tag_message, _shown = await subject.deps.engagement.called_pass_prompt(
                ctx, floor=floor, display_name=display_name, now=now,
                header=TAG_HEADER, row_id=row_id, room=room,
            )
    finally:
        await rosters.dispose()
    return blocks_of(pre[0]["content"][0]["text"] + "\n" + tag_message)


@dataclass(frozen=True, slots=True)
class BlockDiff:
    """Require actual comparisons and no differences, missing, extra or unavailable blocks. An
    unavailable read cannot prove equality or absence."""

    compared: tuple[str, ...]
    excepted: tuple[str, ...]
    differs: tuple[str, ...]
    #: recorded at the turn, absent from the restore
    missing: tuple[str, ...]
    #: rendered from the restore, absent from the turn
    extra: tuple[str, ...]
    #: blocks that report `status="unavailable"` on either side, with the
    #: side and the read's stated cause
    unavailable: tuple[str, ...]

    @property
    def equal(self) -> bool:
        return (bool(self.compared)
                and not (self.differs or self.missing or self.extra or self.unavailable))


def _unavailable_cause(block_text: str) -> str | None:
    opening = _opening_tag(block_text)
    if not _UNAVAILABLE.search(opening):
        return None
    cause = _CAUSE.search(opening)
    return cause.group(1) if cause else "cause_unstated"


def _unavailable_labels(
    names: set[str], recorded: Mapping[str, str], restored: Mapping[str, str],
) -> tuple[str, ...]:
    labels = []
    for name in sorted(names):
        sides = []
        for side, blocks in (("recorded", recorded), ("restore", restored)):
            if name in blocks and (cause := _unavailable_cause(blocks[name])) is not None:
                sides.append(f"{side}: {cause}")
        if sides:
            labels.append(f"{name}({', '.join(sides)})")
    return tuple(labels)


def compare_blocks(recorded: Mapping[str, str], restored: Mapping[str, str]) -> BlockDiff:
    """`recorded` (the turn) against `restored` (a render from the snapshot),
    memory and Live blocks excepted."""
    excepted = MEMORY_BLOCKS | LIVE_BLOCKS
    names = (set(recorded) | set(restored)) - excepted
    return BlockDiff(
        compared=tuple(sorted(n for n in names if n in recorded and n in restored)),
        excepted=tuple(sorted((set(recorded) | set(restored)) & excepted)),
        differs=tuple(sorted(
            n for n in names if n in recorded and n in restored and recorded[n] != restored[n]
        )),
        missing=tuple(sorted(n for n in names if n in recorded and n not in restored)),
        extra=tuple(sorted(n for n in names if n in restored and n not in recorded)),
        unavailable=_unavailable_labels(names, recorded, restored),
    )
