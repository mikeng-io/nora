"""Bound how often an intention moves its dates without news (loop.md, «Following up»).

News is an item from a person, a source or a finished job, recorded after the
revision being replaced. Nora's own attempts, failures and deeds are not news.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from nora.memory.domain.admission_proposals import CreateIntention, RowFacts
from nora.memory.domain.time_trigger import aware_instant, decode_time_trigger

#: Moves without news an intention may make; the next one is refused.
DATE_MOVE_BOUND = 3

# Rows of Nora's own work. A delegated job's done outcome is the one exception.
_OWN_RECORDS = frozenset({
    "nora_act", "nora_act_outcome", "nora_pass_output", "tool_call_log", "computer_events",
    "graph_deed",
})


def is_news(row: RowFacts, since: datetime | None, ceiling: datetime | None = None) -> bool:
    if row.kind != "item" or row.author == "nora" or row.on_nora_message or since is None:
        return False
    if row.table in _OWN_RECORDS and not row.finished_job:
        return False
    recorded = row.asserted_at
    # A replay reads an item recorded after its clock at the time it happened.
    if ceiling is not None and recorded is not None and recorded > ceiling:
        recorded = row.evidence_at
    return recorded is not None and recorded > since


def _drop_deadline(form: str | None, value: object) -> datetime | None:
    if form != "deadline":
        return None
    return aware_instant(value.get("at") if isinstance(value, dict) else value)


def moves_after(
    base: RowFacts, data: CreateIntention, evidence: Iterable[RowFacts],
    ceiling: datetime | None = None,
) -> int:
    """The revision's count of date moves without news since the last news."""
    drop = data.drop_when
    # Times compare as instants, whatever offset a restatement writes them in.
    before = (decode_time_trigger(base.trigger) or base.trigger, base.deadline,
              _drop_deadline(base.drop_when_form, base.drop_when))
    after = (decode_time_trigger(data.trigger) or data.trigger, data.deadline,
             _drop_deadline(drop.form, drop.value) if drop else None)
    if before == after:
        return base.date_moves
    if any(is_news(row, base.asserted_at, ceiling) for row in evidence):
        return 0
    return base.date_moves + 1
