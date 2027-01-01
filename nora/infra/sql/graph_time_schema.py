"""Keys that order a unit's holdings by room and by `coalesce(occurred_at, asserted_at)`: live
passes write no `occurred_at` on a claim or an intention; items and aggregates are written with
one, and messages keep their own key on it. The keys hold only what a member could ever be
sent, so a walk newest first never steps over a superseded, hidden or internal row.
"""

from __future__ import annotations

import sqlalchemy as sa

#: What the holdings range may send, and what its keys hold: a member is shown only these.
SHOWN_EXPOSURES = ("external", "location")
HOLDING_CLAIM_STATES = ("live", "awaiting_weighing", "retired")
HOLDING_CLAIM_PARTS = ("fact", "trait", "guess", "situation")
HOLDING_INTENTION_STATES = ("open", "ended")
#: The item and aggregate tables the range walks, each on its own holdings key; messages
#: come first, on the room and time key they already have.
HOLDING_ITEM_TABLES = (
    "messages", "media_item", "message_reaction", "message_edit", "message_delete",
    "fetched_pages", "social_item", "platform_observation",
    "graph_exchange", "rollup_response", "platform_object_state",
)


def _listed(column: sa.ColumnElement[str], values: tuple[str, ...]) -> sa.ColumnElement[bool]:
    # Inline values, so a generic plan can still prove a partial key holds the rows asked for.
    return column.in_([sa.literal(value, literal_execute=True) for value in values])


def shown_on_a_page(table: sa.Table, *, outside: bool = False) -> sa.ColumnElement[bool]:
    """What a page may show at all; `outside`, what may also leave Nora."""
    return table.c.exposure.in_(SHOWN_EXPOSURES[:1] if outside else SHOWN_EXPOSURES)


def holding_rows(table: sa.Table) -> sa.ColumnElement[bool]:
    """The rows of `table` the holdings keys hold: what a member could ever be sent."""
    if table.name == "claim":
        return sa.and_(_listed(table.c.state, HOLDING_CLAIM_STATES),
                       _listed(table.c.exposure, SHOWN_EXPOSURES),
                       _listed(table.c.part, HOLDING_CLAIM_PARTS))
    if table.name == "intention":
        return sa.and_(_listed(table.c.state, HOLDING_INTENTION_STATES),
                       _listed(table.c.exposure, SHOWN_EXPOSURES))
    return sa.and_(table.c.state == sa.literal("live", literal_execute=True),
                   _listed(table.c.exposure, SHOWN_EXPOSURES))


def row_time(table: sa.Table) -> sa.ColumnElement[object]:
    """When a row happened, as its keys order it."""
    if table.name == "messages":
        return table.c.occurred_at
    return sa.func.coalesce(table.c.occurred_at, table.c.asserted_at)


def row_key(table: sa.Table) -> sa.ColumnElement[str]:
    """A row's graph id."""
    return table.c.graph_id if "graph_id" in table.c else table.c.id


def attach_time_keys(claim: sa.Table, intention: sa.Table, metadata: sa.MetaData) -> None:
    items = (metadata.tables[name] for name in HOLDING_ITEM_TABLES if name != "messages")
    for table in (claim, intention, *items):
        sa.Index(f"idx_q_{table.name}_holdings", table.c.unit, table.c.origin_room,
                 row_time(table).desc(), row_key(table), postgresql_where=holding_rows(table))
    sa.Index("idx_intention_settled", intention.c.unit, intention.c.ended_at.desc(),
             intention.c.id, postgresql_where=intention.c.state == "ended")
