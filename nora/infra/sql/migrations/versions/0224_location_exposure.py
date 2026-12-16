"""Allow location exposure and classify position-derived source rows."""

import sqlalchemy as sa
from alembic import op

revision = "0224_location_exposure"
down_revision = "0223_wake_claim_identities"
branch_labels = None
depends_on = None

_POSITION = (
    "presence_corridors", "presence_derived_places", "presence_event", "presence_occupancy",
    "presence_place_rhythm", "presence_places", "presence_stays", "presence_trips",
    "rollup_colocation", "rollup_outing",
)
_GRAPH = (
    *_POSITION,
    "claim_support", "computer_events", "dispute", "fetched_pages", "forget_request",
    "graph_exchange", "intention_verdict", "lesson_tally", "media_item", "message_delete",
    "message_edit", "message_reaction", "messages", "nora_act", "nora_act_outcome",
    "nora_pass_output", "platform_object_state", "platform_observation", "rollup_daybook",
    "rollup_response", "rollup_tie", "social_item", "social_item_count", "social_item_state",
    "social_poll", "source_health", "tool_call_log", "watch_result",
)
_AUTHORED = ("claim", "edge", "entity", "intention")


def _checks(*, include_location: bool) -> None:
    values = "'external', 'location', 'internal', 'operator'" if include_location else (
        "'external', 'internal', 'operator'"
    )
    for table in (*_GRAPH, *_AUTHORED):
        name = f"ck_{table}_{'graph_' if table in _GRAPH else ''}exposure"
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"exposure IN ({values})")


def _move(table: str, source: str, target: str) -> None:
    rows = sa.table(table, sa.column("exposure", sa.Text))
    moved = rows.c.exposure == op.inline_literal(source)
    if table in _GRAPH:
        # A stored row awaiting registration has a unit and no graph_id. Its NOT VALID graph-pair
        # check still applies to an UPDATE, so it is left for registration to classify.
        unit, graph_id = sa.column("unit", sa.Text), sa.column("graph_id", sa.Text)
        moved = moved & (unit.is_(None) == graph_id.is_(None))
    op.execute(rows.update().where(moved).values(exposure=op.inline_literal(target)))


def upgrade() -> None:
    _checks(include_location=True)
    for table in _POSITION:
        op.alter_column(table, "exposure", server_default="location")
        _move(table, "internal", "location")


def downgrade() -> None:
    for table in (*_GRAPH, *_AUTHORED):
        _move(table, "location", "internal")
    for table in _POSITION:
        op.alter_column(table, "exposure", server_default="internal")
    _checks(include_location=False)
