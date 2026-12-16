"""Drop excluded persons from the graph's scope: Nora keeps nothing from the members of a unit."""

from pathlib import Path

from alembic import op

revision = "0167_drop_excluded_identities"
down_revision = "0166_pass_leftovers"
branch_labels = None
depends_on = None

_TABLES = (
    "claim",
    "claim_support",
    "computer_events",
    "dispute",
    "edge",
    "entity",
    "fetched_pages",
    "forget_request",
    "graph_exchange",
    "intention",
    "intention_verdict",
    "lesson_tally",
    "media_item",
    "message_delete",
    "message_edit",
    "message_reaction",
    "messages",
    "nora_act",
    "nora_act_outcome",
    "nora_pass_output",
    "platform_object_state",
    "platform_observation",
    "presence_corridors",
    "presence_derived_places",
    "presence_event",
    "presence_occupancy",
    "presence_place_rhythm",
    "presence_places",
    "presence_stays",
    "presence_trips",
    "rollup_colocation",
    "rollup_daybook",
    "rollup_outing",
    "rollup_response",
    "rollup_tie",
    "social_item",
    "social_item_count",
    "social_item_state",
    "social_poll",
    "source_health",
    "tool_call_log",
    "watch_result",
)

# The companion's functions without the column, and with it as 0165 defined them.
_PLANES = (
    ("candidate.identities, candidate.lineage",
     "candidate.identities, candidate.excluded_identities, candidate.lineage"),
    ("identities = excluded.identities, lineage",
     "identities = excluded.identities, excluded_identities = excluded.excluded_identities, "
     "lineage"),
    ("graph_search.identities, graph_search.lineage",
     "graph_search.identities, graph_search.excluded_identities, graph_search.lineage"),
    ("excluded.identities, excluded.lineage",
     "excluded.identities, excluded.excluded_identities, excluded.lineage"),
    ("                          AND place.lineage = s.lineage",
     "                          AND place.excluded_identities <@ s.excluded_identities\n"
     "                          AND place.lineage = s.lineage"),
    ("origin_room, identities, lineage", "origin_room, identities, excluded_identities, lineage"),
)

_SQL = Path(__file__).with_suffix(".sql")


def _execute(sql: str) -> None:
    # The driver treats percent signs in PL/pgSQL format strings as placeholders.
    op.get_bind().exec_driver_sql(sql.replace("%", "%%"))


def upgrade() -> None:
    _execute(_SQL.read_text(encoding="utf-8"))
    op.execute("ALTER TABLE graph_search DROP COLUMN excluded_identities")
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN excluded_identities")


def downgrade() -> None:
    # Existing projections must match the restored audience predicates, so they fill
    # empty; 0165 declared the column without a default.
    op.execute("ALTER TABLE graph_search ADD COLUMN excluded_identities TEXT[] DEFAULT '{}'")
    op.execute("ALTER TABLE graph_search ALTER COLUMN excluded_identities DROP DEFAULT")
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} "
                   "ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL")
    functions = _SQL.read_text(encoding="utf-8")
    for current, restored in _PLANES:
        functions = functions.replace(current, restored)
    _execute(functions)
