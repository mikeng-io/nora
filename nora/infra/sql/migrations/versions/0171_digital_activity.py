"""Per-account digital activity heads, bounded events and intervals."""
from pathlib import Path

from alembic import op

revision = "0171_digital_activity"
down_revision = "0170_wake_trigger_rules"
branch_labels = None
depends_on = None


_SEARCH = (
    ("parts := CASE p_source", """parts := CASE p_source
WHEN 'activity_session' THEN ARRAY['graph_id', 'activity', 'title']
WHEN 'activity_event' THEN ARRAY['graph_id', 'activity', 'title']"""),
    ("candidate := nora_graph_search_project",
     """IF p_source = 'activity_event' AND image->>'event' <> 'milestone' THEN
                    image := NULL;
                END IF;
                candidate := nora_graph_search_project"""),
)


def _search(*, upgrade: bool) -> None:
    definition = op.get_bind().exec_driver_sql(
        "SELECT pg_get_functiondef('nora_graph_search_refresh_before_exchange'::regproc)"
    ).scalar_one()
    for before, after in _SEARCH:
        old, new = (before, after) if upgrade else (after, before)
        if definition.count(old) != 1:
            raise RuntimeError("Unexpected graph search projection")
        definition = definition.replace(old, new)
    op.get_bind().exec_driver_sql(definition.replace("%", "%%"))


def upgrade() -> None:
    _search(upgrade=True)
    op.get_bind().exec_driver_sql(Path(__file__).with_suffix(".sql").read_text())


def downgrade() -> None:
    for name in ("rollup_coplay", "activity_session", "activity_event"):
        query = f"SELECT EXISTS (SELECT FROM {name})"  # noqa: S608 - fixed tables above
        if op.get_bind().exec_driver_sql(query).scalar_one():
            raise RuntimeError("Restore the pre-activity backup to preserve registered history")
        op.drop_table(name)
    op.drop_table("activity_head")
    op.drop_table("activity_admission")
    _search(upgrade=False)
