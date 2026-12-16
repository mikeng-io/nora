"""Add indexed availability for Rollup rows built before an input was revoked."""

import sqlalchemy as sa
from alembic import op

revision = "0197_aggregate_revocations"
down_revision = "0196_query_reader_ready"
branch_labels = None
depends_on = None

_MESSAGE_ROOMS = {
    "rollup_daybook": "a.rooms ? touch.room",
    "rollup_tie": "a.build_lineage @> "
                  "jsonb_build_array(jsonb_build_array('message', NULL, touch.room))",
    "rollup_response": "concat(a.platform, ':', a.conversation_id) = touch.room",
}
_PRESENCE = {
    "presence_stays": ("a.subject_id = p_subject", "a.started_ts", "a.ended_ts"),
    "presence_trips": ("a.subject_id = p_subject", "a.started_ts", "a.ended_ts"),
    "presence_derived_places": ("a.subject_id = p_subject", "a.first_seen_ts", "a.last_seen_ts"),
    "presence_corridors": ("a.subject_id = p_subject", "NULL", "NULL"),
    "presence_occupancy": ("a.subject_id = p_subject", "NULL", "NULL"),
    "presence_place_rhythm": ("a.subject_id = p_subject", "NULL", "NULL"),
    "rollup_colocation": ("p_subject = ANY(a.persons)", "NULL", "NULL"),
    "rollup_outing": ("p_subject = ANY(a.persons)", "NULL", "NULL"),
    "rollup_daybook": (
        "a.person_id = p_subject OR p_subject = ANY(a.with_persons)", "NULL", "NULL",
    ),
    "rollup_tie": ("p_subject IN (a.person_a, a.person_b)", "NULL", "NULL"),
}
_PRESENCE_TARGETS = (
    "presence_stays", "presence_trips", "presence_derived_places", "presence_places",
    "presence_corridors", "presence_occupancy", "presence_place_rhythm",
)
_MESSAGE_TARGETS = ("messages", "message_edit", "message_reaction", "message_delete")
_OTHER_INPUTS = ("social_item", "social_poll", "source_health")


def _mark_selection(table: str, *conditions: str) -> str:
    key = (
        "jsonb_build_array(a.subject_id, a.place_id)::text"
        if table == "presence_place_rhythm" else "a.id::text"
    )
    where = " AND ".join(conditions)
    return f"""
        SELECT coalesce(a.unit, p_unit, ''), '{table}', {key}, a.build_id, p_at,
               p_restored
        FROM {table} a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> 'abandoned' AND ({where})
    """  # noqa: S608 — tables and clauses are fixed at migration time.


def _mark_messages() -> None:
    selections = " UNION ALL ".join(
        _mark_selection(table, f"(p_family IS NULL OR p_family = '{table}')",
            "EXISTS (SELECT FROM touches touch WHERE "
            "(touch.ts IS NULL OR (a.valid_from_ms <= touch.ts AND touch.ts <= a.valid_to_ms)) "
            f"AND (touch.room IS NULL OR {room}))")
        for table, room in _MESSAGE_ROOMS.items()
    )
    # The source builders join replies on platform, room and quote time, and
    # attach reactions, edits and deletes by the native parent ID.
    op.execute(f"""
        CREATE FUNCTION nora_mark_message_rollups(
            p_unit text, p_item jsonb, p_at timestamptz, p_restored boolean, p_family text
        ) RETURNS void LANGUAGE sql AS $$
            WITH parent AS (
                SELECT (p_item->>'id')::bigint AS id, p_item->>'platform' AS platform,
                       p_item->>'conversation_id' AS room, (p_item->>'ts')::bigint AS ts
            ), touches(room, ts) AS (
                SELECT CASE WHEN room IS NOT NULL THEN concat(platform, ':', room) END, ts
                FROM parent
                UNION ALL
                SELECT concat(r.platform, ':', r.conversation_id), r.ts FROM parent p
                JOIN messages r ON (r.platform, r.conversation_id, r.quoted_ts) =
                                   (p.platform, p.room, p.ts)
                UNION ALL
                SELECT concat(p.platform, ':', p.room), r.ts FROM parent p
                JOIN message_reaction r ON r.message_id = p.id
                UNION ALL
                SELECT concat(p.platform, ':', p.room), e.ts FROM parent p
                JOIN message_edit e ON e.message_id = p.id
                UNION ALL
                SELECT concat(p.platform, ':', p.room), d.ts FROM parent p
                JOIN message_delete d ON d.message_id = p.id
            )
            INSERT INTO graph_aggregate_revocation
                (unit, family, native_key, build_id, revoked_at, restored)
            {selections}
            ON CONFLICT (unit, family, native_key) DO UPDATE SET
                revoked_at = greatest(graph_aggregate_revocation.revoked_at, excluded.revoked_at),
                restored = graph_aggregate_revocation.restored OR excluded.restored;
        $$
    """)  # noqa: S608 — selections contain fixed migration identifiers and SQL.


def _mark_presence() -> None:
    selections = " UNION ALL ".join(
        _mark_selection(table, f"(p_subject IS NULL OR ({who}))",
                        f"({lo} IS NULL OR p_end IS NULL OR {lo} <= p_end)",
                        f"({hi} IS NULL OR p_start IS NULL OR {hi} >= p_start)")
        for table, (who, lo, hi) in _PRESENCE.items()
    )
    op.execute(f"""
        CREATE FUNCTION nora_mark_presence_rollups(
            p_unit text, p_subject text, p_start bigint, p_end bigint, p_at timestamptz,
            p_restored boolean
        ) RETURNS void LANGUAGE sql AS $$
            INSERT INTO graph_aggregate_revocation
                (unit, family, native_key, build_id, revoked_at, restored)
            {selections}
            ON CONFLICT (unit, family, native_key) DO UPDATE SET
                revoked_at = greatest(graph_aggregate_revocation.revoked_at, excluded.revoked_at),
                restored = graph_aggregate_revocation.restored OR excluded.restored;
        $$
    """)


def _mark_target() -> None:
    allowed = ", ".join(
        f"'{table}'" for table in (*_MESSAGE_TARGETS, *_PRESENCE_TARGETS, *_OTHER_INPUTS)
    )
    presence = ", ".join(f"'{table}'" for table in _PRESENCE_TARGETS)
    op.execute(f"""
        CREATE FUNCTION nora_mark_aggregate_target(
            p_unit text, p_graph text, p_native_message bigint, p_at timestamptz,
            p_restored boolean
        ) RETURNS void LANGUAGE plpgsql AS $$
        DECLARE
            source text;
            item jsonb;
            parent jsonb;
        BEGIN
            IF p_native_message IS NOT NULL THEN
                source := 'messages';
                SELECT to_jsonb(m) INTO item FROM messages m WHERE id = p_native_message;
            ELSE
                SELECT table_name INTO source FROM registry WHERE unit = p_unit AND id = p_graph;
                IF source IN ({allowed}) THEN
                    EXECUTE format('SELECT to_jsonb(t) FROM %I t WHERE unit = $1 AND graph_id = $2 '
                                   'ORDER BY to_jsonb(t)->>''recorded_at'' DESC NULLS LAST LIMIT 1',
                                   source)
                    INTO item USING p_unit, p_graph;
                    IF item IS NULL THEN
                        SELECT h.image INTO item FROM row_history h
                        WHERE h.table_name = source AND h.image->>'unit' = p_unit
                          AND coalesce(h.image->>'graph_id', h.image->>'id') = p_graph
                        ORDER BY h.recorded_at DESC, h.id DESC LIMIT 1;
                    END IF;
                ELSIF source IS NOT NULL THEN
                    RETURN;
                ELSE
                    -- An old source with no typed route cannot prove which family it fed.
                    IF NOT EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_graph) THEN
                        RETURN;
                    END IF;
                END IF;
            END IF;
            p_unit := coalesce(item->>'unit', p_unit);
            IF source IN ({presence}, 'source_health') OR source IS NULL THEN
                PERFORM nora_mark_presence_rollups(
                    p_unit, item->>'subject_id',
                    coalesce(item->>'started_ts', item->>'first_seen_ts')::bigint,
                    coalesce(item->>'ended_ts', item->>'last_seen_ts')::bigint,
                    p_at, p_restored);
            END IF;
            IF source IN ('message_edit', 'message_reaction', 'message_delete') THEN
                SELECT to_jsonb(m) INTO parent FROM messages m
                WHERE m.id = (item->>'message_id')::bigint;
                item := jsonb_build_object('platform', parent->>'platform',
                                           'conversation_id', parent->>'conversation_id',
                                           'ts', item->>'ts');
            END IF;
            IF source IN ('social_item', 'social_poll') THEN
                -- Account history supplies the posted-count coverage for the daybook.
                PERFORM nora_mark_message_rollups(p_unit, NULL, p_at, p_restored, 'rollup_daybook');
            ELSIF source = 'source_health' THEN
                PERFORM nora_mark_message_rollups(
                    p_unit, NULL, p_at, p_restored, 'rollup_response');
            ELSIF source NOT IN ({presence}) OR source IS NULL THEN
                PERFORM nora_mark_message_rollups(p_unit, item, p_at, p_restored, NULL);
            END IF;
            IF NOT p_restored THEN
                INSERT INTO graph_aggregate_revocation
                    (unit, family, native_key, build_id, revoked_at, restored)
                SELECT '', 'rollup_build', id::text, id, p_at, false FROM rollup_build
                WHERE status IN ('current', 'building') AND created_at <= p_at
                ON CONFLICT (unit, family, native_key) DO UPDATE SET
                    revoked_at = greatest(graph_aggregate_revocation.revoked_at,
                                          excluded.revoked_at);
            END IF;
        END
        $$
    """)  # noqa: S608 — the source list is fixed and statement data is bound.


def _activate_input_writers() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("""
        CREATE FUNCTION nora_rollup_input_revoked() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            target text;
            instant timestamptz;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN
                RETURN NULL;
            END IF;
            PERFORM pg_advisory_xact_lock(190197);
            instant := clock_timestamp();
            IF TG_TABLE_NAME = 'forget_request' THEN
                FOREACH target IN ARRAY NEW.targets LOOP
                    PERFORM nora_mark_aggregate_target(NEW.unit, target, NULL, instant, false);
                END LOOP;
            ELSIF TG_TABLE_NAME = 'messages' THEN
                PERFORM nora_mark_aggregate_target(NEW.unit, NULL, NEW.id, instant, false);
            ELSE
                PERFORM nora_mark_aggregate_target(NEW.unit, NEW.graph_id, NULL, instant, false);
            END IF;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER rollup_input_forgotten AFTER INSERT OR UPDATE OF state, targets
            ON forget_request FOR EACH ROW WHEN (NEW.state = 'live')
            EXECUTE FUNCTION nora_rollup_input_revoked();
        CREATE TRIGGER rollup_message_hidden AFTER UPDATE OF hidden_at, state
            ON messages FOR EACH ROW WHEN (
                (NEW.hidden_at IS NOT NULL AND OLD.hidden_at IS DISTINCT FROM NEW.hidden_at)
                OR (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            ) EXECUTE FUNCTION nora_rollup_input_revoked();
        CREATE TRIGGER rollup_message_hidden_on_insert AFTER INSERT ON messages
            FOR EACH ROW WHEN (NEW.hidden_at IS NOT NULL OR NEW.state = 'hidden')
            EXECUTE FUNCTION nora_rollup_input_revoked();
    """)
    for table in _PRESENCE_TARGETS:
        op.execute(f"""
            CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON {table}
            FOR EACH ROW WHEN (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            EXECUTE FUNCTION nora_rollup_input_revoked()
        """)



def upgrade() -> None:
    op.create_table(
        "graph_aggregate_revocation",
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("family", sa.Text, nullable=False),
        sa.Column("native_key", sa.Text, nullable=False),
        sa.Column("build_id", sa.BigInteger, nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("restored", sa.Boolean, nullable=False),
        sa.PrimaryKeyConstraint("unit", "family", "native_key"),
    )
    op.create_index(
        "idx_graph_aggregate_revocation_build", "graph_aggregate_revocation", ["build_id"],
    )
    op.execute("""
        CREATE FUNCTION nora_aggregate_unavailable(p_unit text, p_family text, p_native text)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (SELECT FROM graph_aggregate_revocation r
                           WHERE r.unit IN (coalesce(p_unit, ''), '')
                             AND r.family = p_family AND r.native_key = p_native)
        $$
    """)
    _mark_messages()
    _mark_presence()
    _mark_target()
    _activate_input_writers()


def _drop_input_writers() -> None:
    op.execute("DROP TRIGGER rollup_input_forgotten ON forget_request")
    op.execute("DROP TRIGGER rollup_message_hidden ON messages")
    op.execute("DROP TRIGGER rollup_message_hidden_on_insert ON messages")
    for table in _PRESENCE_TARGETS:
        op.execute(f"DROP TRIGGER rollup_presence_hidden ON {table}")
    op.execute("DROP FUNCTION nora_rollup_input_revoked()")


def downgrade() -> None:
    _drop_input_writers()
    op.execute("DROP FUNCTION nora_mark_aggregate_target(text, text, bigint, timestamptz, boolean)")
    op.execute(
        "DROP FUNCTION nora_mark_presence_rollups"
        "(text, text, bigint, bigint, timestamptz, boolean)",
    )
    op.execute("DROP FUNCTION nora_mark_message_rollups(text, jsonb, timestamptz, boolean, text)")
    op.execute("DROP FUNCTION nora_aggregate_unavailable(text, text, text)")
    op.drop_table("graph_aggregate_revocation")
