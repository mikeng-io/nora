"""Keep one row per source reading and retire the per-unit graph registrations.

Every unit's readings, before and after, are compared inside the transaction. Any
difference, and any graph row that still names a registration, stops the upgrade
with nothing changed, so an interrupted run can start again.
"""

from pathlib import Path

from alembic import op

revision = "0169_source_coverage"
down_revision = "0168_document_search"
branch_labels = None
depends_on = None

_SQL = Path(__file__).with_suffix(".sql")
_ROUTE = (
    " UNION ALL SELECT 'source_health' AS route WHERE NEW.kind = 'item' AND EXISTS "
    "(SELECT FROM source_health WHERE unit = NEW.unit AND graph_id = NEW.id)"
)
_AFTER_ROUTE = " UNION ALL SELECT 'watch_result' AS route"
_RESPONSES = """ELSIF source = 'source_health' THEN
                PERFORM nora_mark_message_rollups(
                    p_unit, NULL, p_at, p_restored, 'rollup_response');
            """
_AFTER_RESPONSES = "ELSIF source NOT IN ('presence_stays'"
#: (function, what it says about a registered reading, what follows that text).
_FUNCTIONS = (
    ("nora_graph_route_compatible_insert", _ROUTE, _AFTER_ROUTE),
    ("nora_mark_aggregate_target", ", 'source_health')", ")"),
    ("nora_mark_aggregate_target", _RESPONSES, _AFTER_RESPONSES),
)
_COVERAGE_TABLES = ("presence_event", "intention_verdict", "graph_stimulus")


def _execute(sql: str) -> None:
    # The driver treats percent signs in PL/pgSQL format strings as placeholders.
    op.get_bind().exec_driver_sql(sql.replace("%", "%%"))


def _replace_in(function: str, old: str, new: str) -> None:
    body = op.get_bind().exec_driver_sql(
        f"SELECT pg_get_functiondef('{function}'::regproc)",
    ).scalar_one()
    if old not in body:
        raise RuntimeError(f"unexpected definition of {function}")
    _execute(body.replace(old, new))


def upgrade() -> None:
    _execute(_SQL.read_text(encoding="utf-8"))
    for function, named, following in _FUNCTIONS:
        if following == ")":
            _replace_in(function, named, following)
        else:
            _replace_in(function, named + following, following)
    for table in _COVERAGE_TABLES:
        op.execute(f"ALTER TABLE {table} ADD COLUMN coverage JSONB")


def downgrade() -> None:
    held = op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT FROM source_health)").scalar_one()
    if held:
        raise RuntimeError(
            "A reading no longer carries the registrations it had. "
            "Restore the copy taken before this upgrade.")
    for table in _COVERAGE_TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN coverage")
    _execute(_SQL.with_name("0169_source_coverage_down.sql").read_text(encoding="utf-8"))
    route, _, responses = _FUNCTIONS
    _replace_in(route[0], route[2], route[1] + route[2])
    _replace_in(responses[0], responses[2], responses[1] + responses[2])
    _replace_in(responses[0], "'social_item', 'social_poll') THEN\n                    EXECUTE",
                "'social_item', 'social_poll', 'source_health') THEN\n                    EXECUTE")
    _replace_in(responses[0], "'presence_place_rhythm') OR source IS NULL THEN\n                "
                "PERFORM nora_mark_presence_rollups",
                "'presence_place_rhythm', 'source_health') OR source IS NULL THEN\n"
                "                PERFORM nora_mark_presence_rollups")
