"""Share ambient decisions between loops. Distinguish intentional silence from failure because a
healthy tag turn may deliberately withhold a reply.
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
    "proactive_decide",   # retained for historical rows
    "proactive_act",      # a kind="proactive" row's act turn
    "tag",                # the tag path, somebody addressed her
]

#: Preserve distinct verdicts because later deciders need to distinguish failure from deliberate
#: restraint.
DecisionVerdict = Literal[
    "spoke", "silent",    # participation, proactive_act
    "remind", "decline",  # proactive_decide (no writer now; old rows)
    "replied", "failed",  # tag
]

WRITERS: tuple[str, ...] = get_args(DecisionWriter)
VERDICTS: tuple[str, ...] = get_args(DecisionVerdict)

#: Exclude a decider's own recurring verdicts because replaying them reinforces its bias.
PARTICIPATION_DECISION_WRITERS: tuple[DecisionWriter, ...] = (
    "proactive_decide", "proactive_act",
)
PROACTIVE_DECISION_WRITERS: tuple[DecisionWriter, ...] = (
    "participation", "tag",
)

#: Include proactive_act because separate ticks can raise different notes and the transcript
#: does not label unprompted speech. Exclude proactive_decide because the header already carries
#: the intention.
PROACTIVE_ACT_DECISION_WRITERS: tuple[DecisionWriter, ...] = (
    "participation", "proactive_act",
)

#: Use one reason limit for storage and rendering so the visible explanation matches the
#: recorded one.
REASON_MAX_CHARS = 80

#: How many rows a read may answer with, and how far back it may reach. Both
#: bounds are on the READ rather than on the render, so a store that answers
#: with a year of rows costs a bounded query rather than a bounded string.
RECENT_LIMIT = 20
RECENT_WINDOW_MS = 24 * 60 * 60 * 1000


@dataclass(frozen=True, slots=True)
class DecisionRow:
    """A decision with an optional note reference. Never infer a missing unit because that could
    expose one group's decisions to another.
    """

    id: str
    writer: DecisionWriter
    platform: str
    conversation_id: str
    unit: str
    note_id: str | None
    verdict: DecisionVerdict
    #: Use a code-derived label because free text can leak note titles into prompts that exclude
    #: notes.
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
    """Structural metric sink because the domain cannot import observability."""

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
    """Centralize best-effort decision reads and writes. Count failures without preventing a
    turn from proceeding.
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
        """Use a sequence because random ids can reverse decisions with equal timestamps."""
        # Zero-padded because this sorts as text; 14 digits hold an epoch-ms past year 5000.
        # The insertion order holds within one process: the counter resets on restart.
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
        """Append one row. Never raises, never blocks past `timeout_seconds`.

        Returns the row for a test to assert on; every caller on the reply
        path ignores it.
        """
        try:
            # Mint ids and read the clock inside the guard because either can fail before the
            # append.
            ts = int(self._clock().timestamp() * 1000)
            row = DecisionRow(
                id=self._next_id(ts),
                writer=writer,
                platform=platform,
                conversation_id=conversation_id,
                unit=self._unit(platform, conversation_id),
                note_id=note_id,
                verdict=verdict,
                # Clip before validation because losing a clause is preferable to dropping the
                # entire decision.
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
        """Read across rooms oldest first to prevent duplicate raises. An empty writers set
        selects all. Filter before limiting so busy writers cannot crowd out the requested ones.
        Return () on failure.
        """
        # Unmapped rooms share unit="", so reading it would mix unrelated rooms.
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
            # Count missing units because unit-keyed readers can never retrieve those rows.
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




def decision_line(
    row: DecisionRow, *, now: datetime, label: str = "",
) -> str:
    """Use policy labels for rooms. Note ids mark tracked matters for operators but cannot
    resolve notes by title. Omit note text because the prompt may exclude notes.
    """
    where = f"{escape(label)} " if label else ""
    parts = [f"({_age(row.ts, now)}) {where}{row.writer} {row.verdict}"]
    if row.note_id:
        parts.append(f"note {escape(row.note_id)}")
    reason = escape(row.reason.strip()[:REASON_MAX_CHARS])
    # Omit a reason identical to the verdict.
    if reason and reason != row.verdict:
        parts.append(reason)
    return " — ".join(parts)


def render_decisions(
    groups: Sequence[tuple[str, Sequence[DecisionRow]]],
    *,
    now: datetime,
    empty: str = "(nothing decided in this window)",
) -> ContextBlock:
    """Render ages so readers can judge recency. Use loop_decisions because decisions already
    names reminders. The block type explains why a missing writer need not be inactive.
    """
    lines: list[str] = []
    for label, rows in groups:
        lines.extend(decision_line(row, now=now, label=label) for row in rows)
    return ContextBlock(
        name="loop_decisions", body=compose_body("\n".join(lines) if lines else empty),
    )
