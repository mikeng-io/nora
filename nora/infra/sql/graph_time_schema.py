"""Keys that order a unit's claims and intentions by when they happened.

A row's time is `coalesce(occurred_at, asserted_at)`: live passes write no `occurred_at` on a
claim or an intention, a history pass does. The holdings keys hold only what a member could
ever be sent, so a walk newest first never steps over a superseded, hidden or internal row.
"""

from __future__ import annotations

import sqlalchemy as sa

#: What the holdings range may send, and what its keys hold: a member is shown only these.
SHOWN_EXPOSURES = ("external", "location")
HOLDING_CLAIM_STATES = ("live", "awaiting_weighing", "retired")
HOLDING_CLAIM_PARTS = ("fact", "trait", "guess", "situation")
HOLDING_INTENTION_STATES = ("open", "ended")


def _listed(column: sa.ColumnElement[str], values: tuple[str, ...]) -> sa.ColumnElement[bool]:
    # Inline values, so a generic plan can still prove a partial key holds the rows asked for.
    return column.in_([sa.literal(value, literal_execute=True) for value in values])


def holding_rows(table: sa.Table) -> sa.ColumnElement[bool]:
    """The rows of `table` the holdings keys hold: what a member could ever be sent."""
    if table.name == "claim":
        return sa.and_(_listed(table.c.state, HOLDING_CLAIM_STATES),
                       _listed(table.c.exposure, SHOWN_EXPOSURES),
                       _listed(table.c.part, HOLDING_CLAIM_PARTS))
    return sa.and_(_listed(table.c.state, HOLDING_INTENTION_STATES),
                   _listed(table.c.exposure, SHOWN_EXPOSURES))


def row_time(table: sa.Table) -> sa.ColumnElement[object]:
    """When a row happened, as its keys order it."""
    return sa.func.coalesce(table.c.occurred_at, table.c.asserted_at)


def attach_time_keys(claim: sa.Table, intention: sa.Table) -> None:
    for table, name in ((claim, "idx_q_claim_holdings"), (intention, "idx_q_intention_holdings")):
        sa.Index(name, table.c.unit, table.c.origin_room, row_time(table).desc(), table.c.id,
                 postgresql_where=holding_rows(table))
    sa.Index("idx_intention_settled", intention.c.unit, intention.c.ended_at.desc(),
             intention.c.id, postgresql_where=intention.c.state == "ended")
