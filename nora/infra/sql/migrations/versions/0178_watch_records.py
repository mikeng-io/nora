"""Let a watch record typed records, and keep what it last read as its baseline."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0178_watch_records"
down_revision = "0177_learned_skills"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("watch_result", sa.Column("record_key", sa.Text))
    op.add_column("watch_result", sa.Column("record", pg.JSONB))
    op.add_column("watch_result", sa.Column("prior", pg.JSONB))
    op.create_check_constraint(
        "ck_watch_result_record", "watch_result",
        "(record_key IS NULL) = (record IS NULL)"
        " AND (record IS NULL OR (jsonb_typeof(record) = 'object' AND record ? 'kind'))",
    )
    op.create_table(
        "watch_read",
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("watch_edge", sa.Text, nullable=False),
        sa.Column("record_key", sa.Text, nullable=False),
        sa.Column("content_hash", sa.Text, nullable=False),
        sa.Column("record", pg.JSONB),
        sa.PrimaryKeyConstraint("unit", "watch_edge", "record_key", name="pk_watch_read"),
        sa.ForeignKeyConstraint(
            ["watch_edge", "unit"], ["edge.id", "edge.unit"], name="fk_watch_read_edge",
            ondelete="CASCADE",
        ),
    )
    for trigger, timing, rows, function in (
        ("nora_row_history", "AFTER INSERT OR UPDATE OR DELETE", "ROW",
         "nora_row_history('unit', 'watch_edge', 'record_key')"),
        ("nora_row_history_truncate", "BEFORE TRUNCATE", "STATEMENT",
         "nora_row_history_refuse_truncate()"),
    ):
        op.execute(f"CREATE TRIGGER {trigger} {timing} ON watch_read"
                   f" FOR EACH {rows} EXECUTE FUNCTION {function}")
    # A page watched before this keeps comparing with its newest result, not a fresh baseline.
    op.execute(
        "INSERT INTO watch_read (unit, watch_edge, record_key, content_hash)"
        " SELECT DISTINCT ON (unit, watch_edge) unit, watch_edge, '', content_hash"
        " FROM watch_result ORDER BY unit, watch_edge, id DESC"
    )


def downgrade() -> None:
    op.drop_table("watch_read")
    # Drops each record's fields; its item and content hash stay.
    op.drop_constraint("ck_watch_result_record", "watch_result", type_="check")
    op.drop_column("watch_result", "prior")
    op.drop_column("watch_result", "record")
    op.drop_column("watch_result", "record_key")
