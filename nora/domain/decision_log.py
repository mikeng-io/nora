"""The shared decision log — one row per ambient decision, and the block that renders it back
into the NEXT decider's prompt.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, get_args

from nora.domain.blocks import ContextBlock
from nora.domain.composed import compose_body
from nora.domain.prompt import age as _age
from nora.domain.prompt import escape

log = logging.getLogger("nora.domain.decision_log")

#: Which decider wrote the row. A CLOSED vocabulary, and the literal is the
#: source both the CHECK constraint and the renders read — a hand-copied
#: vocabulary is what drifts (`nora_ingest_outcomes_total`'s precedent).
DecisionWriter = Literal[
    "participation",      # the participation turn's determination
    "proactive_decide",   # no writer (DEC-277); old rows remain
    "proactive_act",      # a kind="proactive" row's act turn
    "tag",                # the tag path, somebody addressed her
]

#: What the writer decided. Also closed, and deliberately NOT one vocabulary per writer
#: collapsed into a `bool`: «the tag path failed» and «she looked again and held back»
#: are different facts about a room and the next decider has to be able to tell them
#: apart.
DecisionVerdict = Literal[
    "spoke", "silent",    # participation, proactive_act
    "remind", "decline",  # proactive_decide (no writer now; old rows)
    "replied", "failed",  # tag
]

WRITERS: tuple[str, ...] = get_args(DecisionWriter)
VERDICTS: tuple[str, ...] = get_args(DecisionVerdict)

#: What each reader asks the store for — ONE constant per reader, read by the query AND
#: by the block's own note, so the two cannot disagree. They are here rather than at the
#: call sites because they are the same value twice: the `writers=` that bounds the
#: read, and the list `_note_for` glosses.
PARTICIPATION_DECISION_WRITERS: tuple[DecisionWriter, ...] = (
    "proactive_decide", "proactive_act",
)
PROACTIVE_DECISION_WRITERS: tuple[DecisionWriter, ...] = (
    "participation", "tag",
)

#: The ACT turn's set, and the one place `proactive_act` is read by a `proactive_act`
#: reader. **That is the exception, and it is the whole point of the constant.**
#: `heartbeat._by_turn` coalesces only rows due in the SAME tick, so two proactive rows
#: about two different notes that come due apart are two turns.
PROACTIVE_ACT_DECISION_WRITERS: tuple[DecisionWriter, ...] = (
    "participation", "proactive_act",
)

#: How much of a `reason` is kept. ONE number, not a store cap and a render cap: two
#: would be a number somebody has to look up.
REASON_MAX_CHARS = 80

#: How many rows a read may answer with, and how far back it may reach. Both
#: bounds are on the READ rather than on the render, so a store that answers
#: with a year of rows costs a bounded query rather than a bounded string.
RECENT_LIMIT = 20
RECENT_WINDOW_MS = 24 * 60 * 60 * 1000


@dataclass(frozen=True, slots=True)
class DecisionRow:
    """One decision, as the next decider needs to read it."""

    id: str
    writer: DecisionWriter
    platform: str
    conversation_id: str
    unit: str
    note_id: str | None
    verdict: DecisionVerdict
    #: A CODE-DERIVED label and never model text: a determination's
    #: `disposition`, a tag turn's disposition. Empty is ordinary.
    #:
    #: The proactive decide turn's own `why` is NOT stored here: it is the one
    #: model-authored string that could land on this table, it is written ABOUT
    #: a note, and it would carry note titles into a prompt whose whole claim is
    #: that it holds no notes. `note_id` is what a reader needs from that row,
    #: and a reader that cannot resolve an id has no business being handed a
    #: title.
    reason: str
    ts: int

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("a DecisionRow needs an id")
        if self.writer not in WRITERS:
            raise ValueError(
                f"{self.writer!r} is not a decision writer; one of {WRITERS}"
            )
        if self.verdict not in VERDICTS:
            raise ValueError(
                f"{self.verdict!r} is not a decision verdict; one of {VERDICTS}"
            )
        if not self.platform.strip():
            raise ValueError("a DecisionRow needs a platform")
        if not self.conversation_id.strip():
            raise ValueError("a DecisionRow needs a conversation_id")
        if len(self.reason) > REASON_MAX_CHARS:
            raise ValueError(
                f"a reason is {len(self.reason)} characters, over the "
                f"{REASON_MAX_CHARS}-character cap; truncate at the recorder"
            )


class DecisionLogMetrics(Protocol):
    """`nora.obs.metrics.Metrics.inc`, structurally."""

    def inc(self, name: str, value: float = 1.0, **labels: object) -> None: ...


class _Store(Protocol):
    """The two verbs the recorder uses. Structural rather than
    `nora.domain.ports.DecisionLogStore` so this module does not import the
    port file it is a neighbour of."""

    async def append(self, *, row: DecisionRow) -> None: ...

    async def recent(
        self, *, conversation_id: str, since_ms: int, limit: int = ...,
    ) -> Sequence[DecisionRow]: ...

    async def recent_for_unit(
        self, *, unit: str, since_ms: int,
        writers: Sequence[str] = ..., limit: int = ...,
    ) -> Sequence[DecisionRow]: ...


class DecisionLogRecorder:
    """The ONE place a decision row is written or read, and the one place the fail-soft rule
    lives.
    """

    def __init__(
        self,
        *,
        store: _Store,
        metrics: DecisionLogMetrics,
        clock: Callable[[], datetime],
        unit_of: Callable[[str, str], str | None] | None = None,
        timeout_seconds: float = 2.0,
        limit: int = RECENT_LIMIT,
        window_ms: int = RECENT_WINDOW_MS,
    ) -> None:
        self._store = store
        self._metrics = metrics
        self._clock = clock
        self._unit_of = unit_of
        self._timeout_seconds = timeout_seconds
        self._limit = limit
        self._window_ms = window_ms
        # See `_next_id`. One counter per recorder, and the composition root
        # builds exactly one recorder for the whole process.
        self._seq = itertools.count()

    def _next_id(self, ts: int) -> str:
        """`<ts>-<seq>-<random>`, and the middle field is load-bearing."""
        return f"{ts:014d}-{next(self._seq):09d}-{uuid.uuid4().hex[:12]}"

    async def record(
        self,
        *,
        writer: DecisionWriter,
        platform: str,
        conversation_id: str,
        verdict: DecisionVerdict,
        reason: str = "",
        note_id: str | None = None,
    ) -> DecisionRow | None:
        """Append one row. Never raises, never blocks past `timeout_seconds`."""
        try:
            # INSIDE the try, both of them. `record`'s contract is that it never
            # raises; a clock read or an id mint left outside would make that a
            # promise about the CALLER's clock rather than about this method,
            # and the four «a decision log that is down never fails a turn»
            # tests would be asserting something the code does not hold.
            ts = int(self._clock().timestamp() * 1000)
            row = DecisionRow(
                id=self._next_id(ts),
                writer=writer,
                platform=platform,
                conversation_id=conversation_id,
                unit=self._unit(platform, conversation_id),
                note_id=note_id,
                verdict=verdict,
                # Truncated HERE, so `DecisionRow` can refuse an over-long one
                # and the CHECK can refuse whatever bypasses the type. The cap
                # is a render budget, so silently trimming is the right
                # direction: a decision that happened, recorded short, beats a
                # decision that was not recorded because its clause was long.
                reason=reason.strip()[:REASON_MAX_CHARS],
                ts=ts,
            )
        except Exception:
            log.exception("decision log: refusing a malformed row (%s)", writer)
            self._count("decision_log_row", platform)
            return None
        try:
            await asyncio.wait_for(
                self._store.append(row=row), timeout=self._timeout_seconds,
            )
        except Exception:
            log.exception(
                "decision log write failed (%s/%s); the turn is unaffected",
                writer, verdict,
            )
            self._count("decision_log_write", platform)
            return None
        return row

    async def read_unit(
        self, *, platform: str, unit: str,
        writers: Sequence[DecisionWriter] = (),
    ) -> tuple[DecisionRow, ...]:
        """**The primary read**: every room of one unit, over the window, newest-LAST. `()`
        on any failure.
        """
        if not unit:
            return ()
        return await self._read(
            lambda since: self._store.recent_for_unit(
                unit=unit, since_ms=since,
                writers=tuple(writers), limit=self._limit,
            ),
            platform=platform,
        )

    async def _read(
        self,
        query: Callable[[int], Awaitable[Sequence[DecisionRow]]],
        *,
        platform: str,
    ) -> tuple[DecisionRow, ...]:
        try:
            # INSIDE the try, for `record`'s reason: a read that never raises
            # must not depend on the caller's clock not raising.
            since = int(self._clock().timestamp() * 1000) - self._window_ms
            rows = await asyncio.wait_for(
                query(since), timeout=self._timeout_seconds,
            )
        except Exception:
            log.exception("decision log read failed (%s); rendering no block", platform)
            self._count("decision_log_read", platform)
            return ()
        return tuple(rows)

    def _unit(self, platform: str, conversation_id: str) -> str:
        if self._unit_of is None:
            return ""
        try:
            unit = self._unit_of(platform, conversation_id) or ""
        except Exception:
            log.exception(
                "decision log: policy read failed for %s; leaving the "
                "unit empty rather than guessing", platform,
            )
            self._count("decision_log_unit", platform)
            return ""
        if not unit:
            # COUNTED, not just left empty. Every read is unit-keyed and
            # `read_unit("")` answers nothing by design, so a row written
            # with no unit is a row NOTHING WILL EVER READ — the wiring
            # gap degrades to a feature that is silently, permanently dark in
            # that room. `FirePath._unit_for` counts the same gap for the
            # same reason: «a block missing for the life of a deployment with
            # nothing saying so» is a silent failure.
            log.warning(
                "decision log: no policy unit for %s/%s — the row is "
                "written but no reader will ever see it",
                platform, conversation_id,
            )
            self._count("decision_log_unit", platform)
        return unit

    def _count(self, stage: str, platform: str) -> None:
        try:
            self._metrics.inc("nora_errors_total", stage=stage, platform=platform)
        except Exception:      # pragma: no cover — a metric must not fail a turn either
            log.exception("decision log: counting the failure failed")


#: There is no per-render writer gloss here: the block's description belongs to its
#: TYPE, in `nora.domain.block_types` (the `writer` annotation lists all four writers
#: whatever the render holds, beside a description saying that a decider absent from the
#: rows is one this block does not carry). Second person throughout, and that is not
#: style: Nora IS the model reading it, and a third-person «Nora's own loop» invites the
#: model to read the block as somebody else's record.


def decision_line(
    row: DecisionRow, *, now: datetime, label: str = "",
) -> str:
    """One row: how long ago, which room, which decider, what it decided, and whether it was
    about a note.
    """
    where = f"{escape(label)} " if label else ""
    parts = [f"({_age(row.ts, now)}) {where}{row.writer} {row.verdict}"]
    if row.note_id:
        parts.append(f"note {escape(row.note_id)}")
    reason = escape(row.reason.strip()[:REASON_MAX_CHARS])
    # Suppressed when it merely repeats the verdict. A determination that SPOKE
    # has `disposition == "spoke"`, so the unsuppressed line reads «spoke —
    # spoke»: a field that says nothing, in a block whose whole claim is that
    # every field on a row is worth reading. The dispositions that differ from
    # their verdict — `held_shadow`, `held_cooldown`, `declined` — are exactly
    # the ones that carry information, and they survive.
    if reason and reason != row.verdict:
        parts.append(reason)
    return " — ".join(parts)


def render_decisions(
    groups: Sequence[tuple[str, Sequence[DecisionRow]]],
    *,
    now: datetime,
    empty: str = "(nothing decided in this window)",
) -> ContextBlock:
    """`<loop_decisions>` — the rows, with an age on every one of them."""
    lines: list[str] = []
    for label, rows in groups:
        lines.extend(decision_line(row, now=now, label=label) for row in rows)
    return ContextBlock(
        name="loop_decisions", body=compose_body("\n".join(lines) if lines else empty),
    )
# Retained citation: DEC-277
# Retained citation: DEC-277
# Retained citation: R-5
# Retained citation: DEC-179
# Retained citation: R-23
# Retained citation: DEC-277
# Retained citation: R-18
# Retained citation: DEC-277
# Retained citation: DEC-179
# Retained citation: DEC-277
# Retained citation: DEC-277
# Retained citation: R-27
# Retained citation: R-18
