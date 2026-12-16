"""Carry every unfinished pass to reflection before retiring inline debriefs."""

import sqlalchemy as sa
from alembic import op

revision = "0166_pass_leftovers"
down_revision = "0165_cognitive_graph_cutover"
branch_labels = None
depends_on = None

_KINDS = (
    "new_item", "strong_cue", "failed_act", "dependency", "aggregate_crossing",
    "intention_due", "review_time", "valid_to", "deadline", "watched_source_changed",
    "absence", "verdict", "presence_change",
)


def _checks(*, widened: bool) -> None:
    for table, column, kinds, extra in (
        ("graph_stimulus", "kind", _KINDS, "leftovers"),
        ("nora_pass_output", "output_kind", ("expression", "silence", "tool_call"), "failure"),
    ):
        name = f"ck_{table}_kind"
        op.drop_constraint(name, table, type_="check")
        allowed = (*kinds, extra) if widened else kinds
        op.create_check_constraint(name, table, f"{column} IN {allowed!s}")


def _history(table: str) -> None:
    op.execute(f"""
        CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON {table} FOR EACH ROW EXECUTE FUNCTION nora_row_history('unit', 'pass_id')
    """)
    op.execute(f"""
        CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON {table}
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate()
    """)


def upgrade() -> None:
    _checks(widened=True)
    op.create_index("uq_leftovers_pass", "graph_stimulus", ("unit", "occurrence"),
                    unique=True, postgresql_where=sa.text("kind = 'leftovers'"))
    op.create_table(
        "pending_pass_stimulus",
        sa.Column("unit", sa.Text, primary_key=True),
        sa.Column("pass_id", sa.Text, primary_key=True),
        sa.Column("proactive", sa.Boolean, nullable=False),
        sa.Column("eligible_at", sa.DateTime(timezone=True), nullable=False),
    )
    _history("pending_pass_stimulus")
    op.execute("LOCK TABLE debrief_obligation IN ACCESS EXCLUSIVE MODE")
    # A staged pass can precede its very first item. Preserve that fact without
    # inventing an outcome or reissuing the delivery.
    op.execute("""
        CREATE TEMP TABLE unfinished ON COMMIT DROP AS
        SELECT d.*, substr(room, strpos(room, ':') + 1) AS origin,
               'cutover:' || md5(json_build_array(unit, pass_id)::text) AS marker
        FROM debrief_obligation d WHERE state IN ('pending', 'parked')
    """)
    op.execute("""
        WITH inserted AS (
            INSERT INTO registry (id, unit, kind, table_name, occurred_at)
            SELECT marker, unit, 'item', 'nora_pass_output', created FROM unfinished d
            WHERE NOT EXISTS (SELECT FROM nora_act WHERE unit=d.unit AND pass=d.pass_id)
              AND NOT EXISTS (SELECT FROM nora_pass_output WHERE unit=d.unit AND pass=d.pass_id)
            RETURNING id, unit
        )
        INSERT INTO nora_pass_output (id, graph_id, unit, origin_room, pass, occasion,
            authority_intention, output_kind, content, asserted_at, occurred_at)
        SELECT marker, marker, d.unit, origin, pass_id, occasion, intention,
               'failure', jsonb_build_array('unsettled_at_cutover'), created, created
        FROM unfinished d JOIN inserted i ON i.id=d.marker AND i.unit=d.unit
    """)
    op.execute("""
        INSERT INTO graph_stimulus (unit, kind, graph_id, occurrence, eligible_at,
                                    source, room, cues, dependents)
        SELECT d.unit, 'leftovers', ids[1], d.pass_id, greatest(d.created, last_item),
               'engagement', origin, CASE WHEN d.occasion='proactive' AND veto
               THEN ARRAY['unresolved'] ELSE '{}'::text[] END, ids[2:]
        FROM unfinished d CROSS JOIN LATERAL (
            SELECT array_agg(graph_id ORDER BY asserted_at, graph_id) AS ids,
                   max(asserted_at) AS last_item,
                   bool_or(silence_reason IN ('cap_spent','empty_reply','doctrine_leak',
                                               'egress_block','held')) AS veto
            FROM (
                SELECT graph_id, asserted_at, silence_reason FROM nora_pass_output
                    WHERE unit=d.unit AND pass=d.pass_id
                UNION ALL SELECT graph_id, asserted_at, NULL FROM nora_act
                    WHERE unit=d.unit AND pass=d.pass_id
                UNION ALL SELECT o.graph_id, o.asserted_at, NULL FROM nora_act a
                    JOIN nora_act_outcome o ON o.act_id=a.id AND o.unit=a.unit
                    WHERE a.unit=d.unit AND a.pass=d.pass_id
            ) items
        ) refs
    """)
    op.drop_table("debrief_obligation")


def downgrade() -> None:
    # Refuse to silently discard new evidence on rollback.
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM pending_pass_stimulus)")):
        raise RuntimeError("pending pass stimuli must drain before downgrade")
    _checks(widened=False)
    op.drop_index("uq_leftovers_pass", table_name="graph_stimulus")
    op.drop_table("pending_pass_stimulus")
    op.execute("""
        CREATE TABLE debrief_obligation (
            unit text, pass_id text, room text NOT NULL, occasion text NOT NULL, intention text,
            state text NOT NULL DEFAULT 'pending', attempts int NOT NULL DEFAULT 0,
            created timestamptz NOT NULL, settled timestamptz, first_message_id bigint,
            last_message_id bigint, proposal_ids jsonb, PRIMARY KEY (unit, pass_id),
            CONSTRAINT ck_debrief_obligation_state CHECK (state IN ('pending','settled','parked')),
            CONSTRAINT ck_debrief_obligation_settled
                CHECK ((state='settled')=(settled IS NOT NULL)),
            CONSTRAINT ck_debrief_obligation_attempts CHECK (attempts >= 0),
            CONSTRAINT ck_debrief_obligation_window
                CHECK ((first_message_id IS NULL)=(last_message_id IS NULL))
        )
    """)
    op.create_index("idx_debrief_obligation_room", "debrief_obligation",
                    ("unit", "room", "created"))
    _history("debrief_obligation")
