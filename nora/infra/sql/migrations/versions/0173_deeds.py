"""Computed per-pass deeds, handoff notes, wake answers and job outcome stimuli."""

from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0173_deeds"
down_revision = "0172_access_statement"
branch_labels = None
depends_on = None

_STIMULUS_OLD = (
    "new_item", "strong_cue", "failed_act", "dependency", "aggregate_crossing",
    "intention_due", "review_time", "valid_to", "deadline", "watched_source_changed",
    "absence", "verdict", "presence_change", "leftovers",
)
_STIMULUS_NEW = (*_STIMULUS_OLD, "job_outcome")

_OUTPUT_OLD = ("expression", "silence", "tool_call", "failure")
_OUTPUT_NEW = (*_OUTPUT_OLD, "handoff_note", "deed_answer", "lost_tool", "started")

_OLD_SEARCH = "WHEN 'nora_pass_output' THEN ARRAY['graph_id', 'content']"
_NEW_SEARCH = "WHEN 'graph_deed' THEN ARRAY['graph_id', 'text']"


def _checks(*, widened: bool) -> None:
    for table, column, old, new in (
        ("graph_stimulus", "kind", _STIMULUS_OLD, _STIMULUS_NEW),
        ("nora_pass_output", "output_kind", _OUTPUT_OLD, _OUTPUT_NEW),
    ):
        name = f"ck_{table}_kind"
        op.drop_constraint(name, table, type_="check")
        allowed = new if widened else old
        op.create_check_constraint(name, table, f"{column} IN {allowed!s}")


def _search(*, upgrade: bool) -> None:
    definition = op.get_bind().exec_driver_sql(
        "SELECT pg_get_functiondef('nora_graph_search_refresh_before_exchange'::regproc)"
    ).scalar_one()
    old, new = (_OLD_SEARCH, _NEW_SEARCH) if upgrade else (_NEW_SEARCH, _OLD_SEARCH)
    if definition.count(old) != 1:
        raise RuntimeError("Unexpected graph search projection")
    definition = definition.replace(old, new)
    op.get_bind().exec_driver_sql(definition.replace("%", "%%"))


def upgrade() -> None:
    _checks(widened=True)
    _search(upgrade=True)
    op.get_bind().exec_driver_sql(Path(__file__).with_suffix(".sql").read_text())
    for column in (
        sa.Column("lost_tools", sa.Integer, nullable=False, server_default="0"),
        sa.Column("lost_room", sa.Text),
        sa.Column("lost_intention", sa.Text),
    ):
        op.add_column("pending_pass_stimulus", column)


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT FROM graph_deed)").scalar_one():
        raise RuntimeError("Restore the pre-deeds backup to preserve registered deeds")
    for column in ("lost_intention", "lost_room", "lost_tools"):
        op.drop_column("pending_pass_stimulus", column)
    op.execute("DROP FUNCTION nora_handoff_note_revoked(text, text, text)")
    op.execute("DROP FUNCTION nora_deed_revoked(text, text, text, jsonb)")
    op.drop_table("graph_deed")
    _search(upgrade=False)
    op.get_bind().exec_driver_sql(
        "CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON nora_pass_output"
        " FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id', 'content');"
    )
    _checks(widened=False)
