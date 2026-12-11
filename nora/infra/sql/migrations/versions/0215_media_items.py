"""Make each visual media sighting a searchable graph item."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.media_items import derivation

revision = "0215_media_items"
down_revision = "0214_index_understanding"
branch_labels = None
depends_on = None

_PLANES = (
    "state", "exposure", "origin_room", "identities", "excluded_identities",
    "lineage", "occurred_at", "asserted_at", "valid_from", "valid_to",
)


def _table() -> None:
    op.create_table(
        "media_item",
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False, server_default=""),
        sa.Column("size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("filename", sa.Text()),
        sa.Column("role", sa.Text(), nullable=False, server_default=""),
        sa.Column("graph_id", sa.Text()),
        sa.Column("unit", sa.Text()),
        sa.Column("kind", sa.Text(), nullable=False, server_default="item"),
        sa.Column("basis", sa.Text(), nullable=False, server_default="observed"),
        sa.Column("state", sa.Text(), nullable=False, server_default="live"),
        sa.Column("exposure", sa.Text(), nullable=False, server_default="external"),
        sa.Column("writer", sa.Text(), nullable=False, server_default="SqlRecordStore"),
        sa.Column("origin_room", sa.Text()),
        sa.Column("identities", pg.ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("excluded_identities", pg.ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("lineage", pg.JSONB(), nullable=False, server_default="{}"),
        sa.Column("occurred_at", sa.DateTime(timezone=True)),
        sa.Column("asserted_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("valid_from", sa.DateTime(timezone=True)),
        sa.Column("valid_to", sa.DateTime(timezone=True)),
        sa.Column("replaces", sa.Text()),
        *(sa.Column(name, sa.Text()) for name in (
            "reasoning", "confidence", "occasion", "pass", "trace", "model",
            "rev_code", "rev_instruction", "rev_skill", "rev_config", "rev_identity",
            "rev_policy",
        )),
        sa.PrimaryKeyConstraint("message_id", "sha256", name="pk_media_item"),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"],
                                name="media_item_message_id_fkey", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["graph_id", "unit", "kind"], ["registry.id", "registry.unit", "registry.kind"],
            name="fk_media_item_graph_registry",
        ),
        sa.ForeignKeyConstraint(
            ["replaces", "unit", "kind"], ["registry.id", "registry.unit", "registry.kind"],
            name="fk_media_item_graph_replaces",
        ),
        sa.UniqueConstraint("replaces", name="uq_media_item_graph_replaces"),
        sa.CheckConstraint("split_part(media_type, '/', 1) IN ('image', 'video')",
                           name="ck_media_item_visual"),
        sa.CheckConstraint("kind = 'item'", name="ck_media_item_graph_kind"),
        sa.CheckConstraint("basis = 'observed'", name="ck_media_item_graph_basis"),
        sa.CheckConstraint("state IN ('live', 'tombstoned')",
                           name="ck_media_item_graph_state"),
        sa.CheckConstraint("exposure IN ('external', 'internal', 'operator')",
                           name="ck_media_item_graph_exposure"),
        sa.CheckConstraint(
            "reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')",
            name="ck_media_item_graph_reasoning",
        ),
        sa.CheckConstraint("confidence IS NULL OR confidence IN ('low', 'medium', 'high')",
                           name="ck_media_item_graph_confidence"),
        sa.CheckConstraint(
            "(basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)",
            name="ck_media_item_graph_inferred_detail",
        ),
    )
    op.execute("""
        ALTER TABLE media_item ADD CONSTRAINT ck_media_item_graph_pair
        CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID
    """)
    op.create_index("idx_media_item_digest", "media_item", ["sha256"])
    op.create_index("idx_media_item_message", "media_item", ["message_id"])
    op.create_index("idx_q_media_item_graph", "media_item", ["unit", "graph_id"])
    op.execute("""
        CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON media_item FOR EACH ROW EXECUTE FUNCTION nora_row_history('message_id', 'sha256')
    """)
    op.execute("""
        CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON media_item
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate()
    """)


def _edge_vocabulary() -> None:
    op.drop_constraint("ck_edge_type", "edge", type_="check")
    op.create_check_constraint(
        "ck_edge_type", "edge",
        "type IN ('cites', 'about', 'draws_on', 'rests_on', 'serves', 'watches',"
        " 'closed_by', 'merged_into', 'grades', 'carries')",
    )
    op.drop_constraint("ck_graph_search_embed_input", "graph_search", type_="check")
    op.create_check_constraint(
        "ck_graph_search_embed_input", "graph_search",
        "embed_input IS NULL OR embed_input IN ('text', 'bytes')",
    )


def _visibility() -> None:
    # One hold orders a bulk projection against revocation; a lock per item fills the shared
    # lock table. Item locks take its shared side and the holder skips them. Until this commits,
    # other sessions keep 0188's lock, but none can name an item this transaction creates.
    op.execute("""
        CREATE OR REPLACE FUNCTION nora_graph_visibility_lock(p_unit text, p_id text)
        RETURNS void LANGUAGE sql VOLATILE STRICT AS $$
            SELECT pg_advisory_xact_lock(hashtextextended(
                jsonb_build_array(p_unit, p_id)::text, 781507
            ))
            FROM (SELECT pg_advisory_xact_lock_shared(781507, 0)) AS every_item
            WHERE current_setting('nora.graph_visibility', true) IS DISTINCT FROM 'held'
        $$
    """)
    op.execute("""
        CREATE FUNCTION nora_graph_visibility_hold() RETURNS void LANGUAGE sql VOLATILE AS $$
            SELECT pg_advisory_xact_lock(781507, 0);
            SELECT set_config('nora.graph_visibility', 'held', true);
        $$
    """)


def _backfill() -> None:
    # The one derivation a restore and registration also run (`nora.infra.sql.media_items`).
    for statement in derivation():
        op.execute(statement)


def _projection() -> None:
    planes = ", ".join(_PLANES)
    values = ", ".join(f"candidate.{plane}" for plane in _PLANES)
    updates = ", ".join(f"{plane} = excluded.{plane}" for plane in _PLANES)
    op.execute("""
        ALTER FUNCTION nora_graph_search_refresh(text, text, text)
        RENAME TO nora_graph_search_refresh_before_media
    """)
    op.execute(f"""
        CREATE FUNCTION nora_graph_search_refresh(p_unit text, p_id text, p_source text)
        RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            image jsonb;
            visible boolean;
            candidate graph_search;
        BEGIN
            IF p_source IS DISTINCT FROM 'media_item' THEN
                PERFORM nora_graph_search_refresh_before_media(p_unit, p_id, p_source);
                RETURN;
            END IF;
            IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            SELECT to_jsonb(mi) || jsonb_build_object(
                'title', coalesce(mo.title, ''), 'description', coalesce(mo.description, '')
            ) INTO image
            FROM media_item mi
            LEFT JOIN media_objects mo ON mo.sha256 = mi.sha256
            WHERE mi.unit = p_unit AND mi.graph_id = p_id AND mi.state = 'live';
            visible := image IS NOT NULL
                AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
                            AND state = 'live')
                AND NOT nora_graph_revoked(p_unit, p_id, 'messages', image->>'message_id')
                AND NOT nora_media_revoked(p_unit, image->>'sha256');
            IF NOT visible THEN
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
                RETURN;
            END IF;
            candidate := nora_graph_search_project(
                p_unit, p_id, p_source, image, ARRAY['title', 'description']
            );
            INSERT INTO graph_search (unit, graph_id, table_name, text, {planes})
            VALUES (p_unit, p_id, p_source, coalesce(candidate.text, ''), {values})
            ON CONFLICT (graph_id, unit) DO UPDATE SET
                text = excluded.text, {updates},
                embedding = CASE WHEN graph_search.embed_input = 'bytes'
                                 THEN graph_search.embedding END,
                embedding_model = CASE WHEN graph_search.embed_input = 'bytes'
                                       THEN graph_search.embedding_model END,
                embedded_at = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embedded_at END,
                embed_attempts = CASE WHEN graph_search.embed_input = 'bytes'
                                      THEN graph_search.embed_attempts ELSE 0 END,
                embed_error = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embed_error END,
                embed_input = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embed_input END;
        END
        $$
    """)  # noqa: S608 -- fixed migration column names
    op.execute("""
        CREATE TRIGGER graph_search_media_item AFTER INSERT OR UPDATE OR DELETE
        ON media_item FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id')
    """)
    op.execute("""
        CREATE FUNCTION nora_media_reading_search_sync() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE row record;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            FOR row IN SELECT unit, graph_id FROM media_item
                       WHERE sha256 = NEW.sha256 AND unit IS NOT NULL AND graph_id IS NOT NULL
            LOOP
                PERFORM nora_graph_search_refresh(row.unit, row.graph_id, 'media_item');
            END LOOP;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER graph_search_media_reading
        AFTER INSERT OR UPDATE OF title, description ON media_objects
        FOR EACH ROW EXECUTE FUNCTION nora_media_reading_search_sync()
    """)
    op.execute("""
        CREATE FUNCTION nora_media_revocation_search_sync() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE row record;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                FOR row IN SELECT unit, graph_id FROM media_item
                           WHERE sha256 = OLD.sha256 AND unit = OLD.unit
                LOOP
                    PERFORM nora_graph_search_refresh(row.unit, row.graph_id, 'media_item');
                END LOOP;
            END IF;
            IF TG_OP <> 'DELETE' THEN
                DELETE FROM graph_search search USING media_item mi
                WHERE search.unit = mi.unit AND search.graph_id = mi.graph_id
                  AND mi.unit = NEW.unit AND mi.sha256 = NEW.sha256;
            END IF;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER graph_search_media_revocation
        AFTER INSERT OR UPDATE OR DELETE ON graph_media_revocation
        FOR EACH ROW EXECUTE FUNCTION nora_media_revocation_search_sync()
    """)


def upgrade() -> None:
    _visibility()
    _table()
    _edge_vocabulary()
    _projection()
    _backfill()


def downgrade() -> None:
    op.execute("DROP TRIGGER graph_search_media_revocation ON graph_media_revocation")
    op.execute("DROP FUNCTION nora_media_revocation_search_sync()")
    op.execute("DROP TRIGGER graph_search_media_reading ON media_objects")
    op.execute("DROP FUNCTION nora_media_reading_search_sync()")
    op.execute("DROP FUNCTION nora_graph_search_refresh(text, text, text)")
    op.execute("""
        ALTER FUNCTION nora_graph_search_refresh_before_media(text, text, text)
        RENAME TO nora_graph_search_refresh
    """)
    op.drop_constraint("ck_graph_search_embed_input", "graph_search", type_="check")
    op.create_check_constraint(
        "ck_graph_search_embed_input", "graph_search", "embed_input = 'text'",
    )
    op.drop_constraint("ck_edge_type", "edge", type_="check")
    op.create_check_constraint(
        "ck_edge_type", "edge",
        "type IN ('cites', 'about', 'draws_on', 'rests_on', 'serves', 'watches',"
        " 'closed_by', 'merged_into', 'grades')",
    )
    op.drop_table("media_item")
    op.execute("DROP FUNCTION nora_graph_visibility_hold()")
    op.execute("""
        CREATE OR REPLACE FUNCTION nora_graph_visibility_lock(p_unit text, p_id text)
        RETURNS void LANGUAGE sql VOLATILE STRICT AS $$
            SELECT pg_advisory_xact_lock(hashtextextended(
                jsonb_build_array(p_unit, p_id)::text, 781507
            ))
        $$
    """)
