"""Store exchange episodes and project their searchable transcript."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0213_graph_exchange"
down_revision = "0212_merge_resource_registry"
branch_labels = None
depends_on = None

_PLANES = (
    "state", "exposure", "origin_room", "identities", "excluded_identities",
    "lineage", "occurred_at", "asserted_at", "valid_from", "valid_to",
)


def upgrade() -> None:
    op.drop_constraint("ck_entity_pointer_kind", "entity")
    op.create_check_constraint(
        "ck_entity_pointer_kind", "entity",
        "pointer_kind IS NULL OR pointer_kind IN ('identity', 'room', 'unit', 'nora', 'source')",
    )
    op.create_table(
        "graph_exchange",
        *(sa.Column(name, sa.Text(), nullable=False) for name in (
            "unit", "graph_id", "platform", "conversation_id", "text",
        )),
        *(sa.Column(name, sa.BigInteger(), nullable=False) for name in (
            "first_ts", "first_id", "last_ts", "last_id",
        )),
        sa.Column("members", pg.ARRAY(sa.Text()), nullable=False),
        *(sa.Column(name, pg.ARRAY(sa.Text()), nullable=False, server_default="{}")
          for name in ("identities", "excluded_identities")),
        sa.Column("lineage", pg.JSONB(), nullable=False, server_default="{}"),
        *(sa.Column(name, sa.DateTime(timezone=True)) for name in (
            "occurred_at", "valid_from", "valid_to",
        )),
        sa.Column("asserted_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("kind", sa.Text(), nullable=False, server_default="aggregate"),
        sa.Column("basis", sa.Text(), nullable=False, server_default="computed"),
        sa.Column("state", sa.Text(), nullable=False, server_default="live"),
        sa.Column("exposure", sa.Text(), nullable=False, server_default="external"),
        sa.Column("writer", sa.Text(), nullable=False, server_default="SqlExchanges"),
        *(sa.Column(name, sa.Text()) for name in (
            "origin_room", "replaces", "reasoning", "confidence", "occasion", "pass",
            "trace", "model", "rev_code", "rev_instruction", "rev_skill", "rev_config",
            "rev_identity", "rev_policy",
        )),
        sa.PrimaryKeyConstraint("unit", "graph_id"),
        sa.ForeignKeyConstraint(
            ["graph_id", "unit", "kind"], ["registry.id", "registry.unit", "registry.kind"],
            name="fk_graph_exchange_graph_registry",
        ),
        sa.ForeignKeyConstraint(
            ["replaces", "unit", "kind"], ["registry.id", "registry.unit", "registry.kind"],
            name="fk_graph_exchange_graph_replaces",
        ),
        sa.UniqueConstraint("replaces", name="uq_graph_exchange_graph_replaces"),
        sa.CheckConstraint("kind = 'aggregate'", name="ck_graph_exchange_graph_kind"),
        sa.CheckConstraint("basis = 'computed'", name="ck_graph_exchange_graph_basis"),
        sa.CheckConstraint(
            "reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')",
            name="ck_graph_exchange_graph_reasoning",
        ),
        sa.CheckConstraint("confidence IS NULL OR confidence IN ('low', 'medium', 'high')",
                           name="ck_graph_exchange_graph_confidence"),
        sa.CheckConstraint(
            "(basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)",
            name="ck_graph_exchange_graph_inferred_detail",
        ),
        sa.CheckConstraint(
            "(unit IS NULL) = (graph_id IS NULL)", name="ck_graph_exchange_graph_pair",
        ),
        sa.CheckConstraint("state IN ('live', 'tombstoned')", name="ck_graph_exchange_graph_state"),
        sa.CheckConstraint("exposure IN ('external', 'internal', 'operator')",
                           name="ck_graph_exchange_graph_exposure"),
    )
    op.create_index("idx_q_graph_exchange_graph", "graph_exchange", ["unit", "graph_id"])
    op.create_index("idx_graph_exchange_room_start", "graph_exchange",
                    ["unit", "platform", "conversation_id", "first_ts", "first_id"])
    op.execute("""
        CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON graph_exchange FOR EACH ROW EXECUTE FUNCTION nora_row_history('unit', 'graph_id')
    """)
    op.execute("""
        CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON graph_exchange
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate()
    """)
    op.execute("""
        CREATE FUNCTION nora_exchange_revoked(p_unit text, p_members jsonb)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (
                SELECT FROM jsonb_array_elements_text(p_members) member(id)
                WHERE nora_graph_revoked(p_unit, member.id)
                   OR NOT EXISTS (SELECT FROM registry r
                                  WHERE (r.unit, r.id) = (p_unit, member.id)
                                    AND r.state = 'live')
            )
        $$
    """)
    _install_search_projection()


def _install_search_projection() -> None:
    op.execute("""
        ALTER FUNCTION nora_graph_search_refresh(text, text, text)
        RENAME TO nora_graph_search_refresh_before_exchange
    """)
    planes = ", ".join(_PLANES)
    values = ", ".join(f"candidate.{plane}" for plane in _PLANES)
    updates = ", ".join(f"{plane} = excluded.{plane}" for plane in _PLANES)
    op.execute(f"""
        CREATE FUNCTION nora_graph_search_refresh(p_unit text, p_id text, p_source text)
        RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE candidate graph_search;
        BEGIN
            IF p_source IS DISTINCT FROM 'graph_exchange' THEN
                PERFORM nora_graph_search_refresh_before_exchange(p_unit, p_id, p_source);
                RETURN;
            END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            SELECT p.* INTO candidate
            FROM graph_exchange e CROSS JOIN LATERAL
                nora_graph_search_project(
                    e.unit, e.graph_id, p_source, to_jsonb(e), ARRAY['text']
                ) p
            WHERE (e.unit, e.graph_id) = (p_unit, p_id) AND e.state = 'live';
            IF candidate.text IS NULL THEN
                DELETE FROM graph_search WHERE (unit, graph_id) = (p_unit, p_id);
            ELSE
                DELETE FROM graph_search WHERE (unit, graph_id) = (p_unit, p_id)
                    AND text IS DISTINCT FROM candidate.text;
                INSERT INTO graph_search (unit, graph_id, table_name, text, {planes})
                VALUES (p_unit, p_id, p_source, candidate.text, {values})
                ON CONFLICT (graph_id, unit) DO UPDATE SET {updates};
            END IF;
        END
        $$
    """)  # noqa: S608 -- all interpolations are fixed migration column names.
    op.execute("""
        CREATE TRIGGER graph_search_graph_exchange AFTER INSERT OR UPDATE OR DELETE
        ON graph_exchange FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id')
    """)


def downgrade() -> None:
    op.drop_constraint("ck_entity_pointer_kind", "entity")
    op.execute(
        "UPDATE entity SET pointer_kind = NULL, pointer_ref = NULL WHERE pointer_kind = 'source'"
    )
    op.create_check_constraint(
        "ck_entity_pointer_kind", "entity",
        "pointer_kind IS NULL OR pointer_kind IN ('identity', 'room', 'unit', 'nora')",
    )
    op.drop_table("graph_exchange")
    op.execute("DROP FUNCTION nora_exchange_revoked(text, jsonb)")
    op.execute("DELETE FROM graph_search WHERE table_name = 'graph_exchange'")
    op.execute("DROP FUNCTION nora_graph_search_refresh(text, text, text)")
    op.execute("""
        ALTER FUNCTION nora_graph_search_refresh_before_exchange(text, text, text)
        RENAME TO nora_graph_search_refresh
    """)
