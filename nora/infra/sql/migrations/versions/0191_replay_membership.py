"""Expand the replay receipt and uncovered-input indexes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0191_replay_membership"
down_revision = "0190_search_scope_ready"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.create_table(
        "graph_replay_receipt_input",
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("graph_id", sa.Text, nullable=False),
        sa.Column("pass_id", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("unit", "graph_id", "pass_id",
                                name="pk_graph_replay_receipt_input"),
        sa.ForeignKeyConstraint(
            ["unit", "pass_id"], ["graph_replay_receipt.unit", "graph_replay_receipt.pass_id"],
            ondelete="CASCADE", name="fk_graph_replay_receipt_input_parent",
        ),
    )
    op.create_index(
        "idx_graph_replay_receipt_input_parent", "graph_replay_receipt_input", ["unit", "pass_id"],
    )
    op.create_table(
        "graph_replay_ready_input",
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("graph_id", sa.Text, nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("unit", "graph_id", name="pk_graph_replay_ready_input"),
    )
    op.create_index(
        "idx_graph_replay_ready_input_order", "graph_replay_ready_input",
        ["unit", "event_time", "graph_id"],
    )
    op.create_table(
        "graph_replay_ready_state",
        sa.Column("unit", sa.Text, primary_key=True),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("unavailable_inputs", JSONB, nullable=False),
    )
    op.execute("""
        CREATE FUNCTION nora_graph_receipt_membership() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                DELETE FROM graph_replay_receipt_input
                 WHERE unit = NEW.unit AND pass_id = NEW.pass_id AND NOT (NEW.inputs ? graph_id);
            END IF;
            INSERT INTO graph_replay_receipt_input (unit, graph_id, pass_id)
                SELECT NEW.unit, key, NEW.pass_id FROM jsonb_object_keys(NEW.inputs) key
                ON CONFLICT DO NOTHING;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER graph_receipt_membership AFTER INSERT OR UPDATE OF inputs
            ON graph_replay_receipt FOR EACH ROW EXECUTE FUNCTION nora_graph_receipt_membership()
    """)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("DROP TRIGGER graph_receipt_membership ON graph_replay_receipt")
    op.execute("DROP FUNCTION nora_graph_receipt_membership()")
    op.drop_table("graph_replay_ready_state")
    op.drop_table("graph_replay_ready_input")
    op.drop_table("graph_replay_receipt_input")
