"""Build the graph query access indexes before the reader cutover."""

from typing import cast

import sqlalchemy as sa
from alembic import op

revision = "0186_query_access"
down_revision = "0185_registry_route"
branch_labels = None
depends_on = None

_GRAPH_SOURCES = (
    "messages", "message_edit", "message_reaction", "message_delete", "fetched_pages",
    "social_item", "social_item_count", "social_item_state", "social_poll",
    "platform_observation", "source_health", "watch_result", "nora_act", "nora_act_outcome",
    "nora_pass_output", "computer_events", "tool_call_log", "forget_request", "dispute",
    "presence_stays", "presence_trips", "presence_derived_places", "presence_occupancy",
    "presence_place_rhythm", "presence_corridors", "rollup_colocation", "rollup_outing",
    "rollup_response", "rollup_tie", "rollup_daybook", "presence_places",
    "platform_object_state", "claim_support", "intention_verdict", "lesson_tally",
)
_ACCESS = (
    *((f"idx_q_{name}_graph", name, ("unit", "graph_id"), None) for name in _GRAPH_SOURCES),
    *((f"idx_q_edge_{end}_time", "edge", ("unit", end, "type", "occurred_at", "id"), None)
      for end in ("src_id", "dst_id")),
    *((f"idx_q_{name}_room_time", name, ("unit", "origin_room", "occurred_at", key), None)
      for name, key in (("messages", "graph_id"), ("nora_pass_output", "graph_id"),
                        ("intention", "id"), ("claim", "id"), ("watch_result", "graph_id"))),
    ("idx_q_messages_subjects", "messages", ("identities",), "gin"),
    ("idx_q_source_health_time", "source_health", ("unit", "source", "scope", "occurred_at"), None),
    ("idx_q_claim_review", "claim", ("unit", "state", "valid_to", "id"), None),
    ("idx_q_intention_review", "intention", ("unit", "state", "review_time", "id"), None),
    ("idx_q_entity_pointer", "entity", ("unit", "pointer_kind", "pointer_ref"), None),
)
_HISTORY_INDEX = "idx_q_history_graph_at"
INDEX_NAMES = (*tuple(name for name, _, _, _ in _ACCESS), _HISTORY_INDEX)


def _valid(name: str) -> bool | None:
    return cast(bool | None, op.get_bind().scalar(sa.text("""
        SELECT i.indisvalid FROM pg_index i
        JOIN pg_class c ON c.oid = i.indexrelid
        WHERE c.oid = to_regclass(:name)
    """), {"name": name}))


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            for name, table, columns, method in _ACCESS:
                status = _valid(name)
                if status is False:
                    op.drop_index(name, postgresql_concurrently=True)
                if status is not True:
                    op.create_index(
                        name, table, list(columns), postgresql_using=method,
                        postgresql_concurrently=True,
                    )
                if _valid(name) is not True:
                    raise RuntimeError(f"graph access index is invalid: {name}")
            status = _valid(_HISTORY_INDEX)
            if status is False:
                op.drop_index(_HISTORY_INDEX, postgresql_concurrently=True)
            if status is not True:
                op.create_index(
                    _HISTORY_INDEX, "row_history",
                    ["table_name", sa.text("(image ->> 'unit')"),
                     sa.text("(coalesce(image ->> 'graph_id', image ->> 'id'))"), "recorded_at"],
                    postgresql_concurrently=True,
                )
            if _valid(_HISTORY_INDEX) is not True:
                raise RuntimeError(f"graph access index is invalid: {_HISTORY_INDEX}")
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '750ms'")
        try:
            for name in reversed(INDEX_NAMES):
                op.drop_index(name, postgresql_concurrently=True, if_exists=True)
        finally:
            op.execute("RESET lock_timeout")
