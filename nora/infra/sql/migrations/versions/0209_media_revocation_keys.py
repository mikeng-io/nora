"""Track the unit and source of each live media revocation."""

import sqlalchemy as sa
from alembic import op

revision = "0209_media_revocation_keys"
down_revision = "0208_search_vector_time"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "graph_media_revocation",
        sa.Column("unit", sa.Text(), primary_key=True),
        sa.Column("sha256", sa.Text(), primary_key=True),
        sa.Column("owner_kind", sa.Text(), primary_key=True),
        sa.Column("owner_id", sa.Text(), primary_key=True),
    )
    op.create_index("idx_graph_media_revocation_owner", "graph_media_revocation",
                    ["owner_kind", "owner_id"])
    op.create_index("idx_graph_media_revocation_digest", "graph_media_revocation", ["sha256"])
    _functions()
    _message_trigger()
    _forget_trigger()


def _functions() -> None:
    op.execute(r"""
        CREATE FUNCTION nora_attachment_digests(p_media text) RETURNS SETOF text
        LANGUAGE sql IMMUTABLE AS $$
            WITH decoded AS (
                SELECT CASE WHEN pg_input_is_valid(p_media, 'jsonb')
                            THEN p_media::jsonb END AS data
            )
            SELECT DISTINCT item->>'sha256' FROM decoded
            CROSS JOIN LATERAL jsonb_array_elements(
                CASE WHEN jsonb_typeof(data) = 'array' THEN data ELSE '[]'::jsonb END
            ) AS item WHERE item->>'sha256' ~ '^[0-9a-f]{64}$'
        $$;
        CREATE FUNCTION nora_forgotten_message_media(p_unit text, p_targets text[])
        RETURNS SETOF text LANGUAGE sql STABLE AS $$
            SELECT digest FROM messages m
            CROSS JOIN LATERAL nora_attachment_digests(m.media_json) AS digest
            WHERE m.unit = p_unit AND m.graph_id = ANY(p_targets)
            UNION
            SELECT digest FROM row_history h
            CROSS JOIN LATERAL nora_attachment_digests(h.image->>'media_json') AS digest
            WHERE h.table_name = 'messages' AND h.image->>'unit' = p_unit
              AND h.image->>'graph_id' = ANY(p_targets)
        $$;
        CREATE FUNCTION nora_media_revoked(p_unit text, p_sha text)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (SELECT FROM graph_media_revocation r
                           WHERE r.sha256 = p_sha AND (p_unit IS NULL OR r.unit = p_unit))
            OR EXISTS (SELECT FROM graph_restore_revocation r
                       WHERE r.key_kind = 'media_objects' AND r.key_value = p_sha
                         AND (p_unit IS NULL OR r.unit = p_unit OR r.unit = ''))
        $$;
        CREATE VIEW graph_media_revocation_candidates AS
            SELECT m.unit, digest AS sha256, 'hide'::text AS owner_kind, m.id::text AS owner_id
            FROM messages m
            CROSS JOIN LATERAL nora_attachment_digests(m.media_json) AS digest
            WHERE m.unit IS NOT NULL AND (m.hidden_at IS NOT NULL OR m.state = 'hidden')
            UNION ALL
            SELECT f.unit, digest, 'forget', f.id::text FROM forget_request f
            CROSS JOIN LATERAL nora_forgotten_message_media(f.unit, f.targets) AS digest
            WHERE f.state = 'live';
    """)


def _message_trigger() -> None:
    op.execute("""
        CREATE FUNCTION nora_sync_hidden_message_media() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            IF NEW.hidden_at IS NULL AND NEW.state <> 'hidden' THEN
                IF TG_OP = 'INSERT' THEN RETURN NULL; END IF;
                IF OLD.hidden_at IS NULL AND OLD.state <> 'hidden' THEN RETURN NULL; END IF;
            END IF;
            PERFORM pg_advisory_xact_lock(190203);
            IF NEW.hidden_at IS NULL AND NEW.state <> 'hidden' THEN
                DELETE FROM graph_media_revocation
                WHERE owner_kind = 'hide' AND owner_id = NEW.id::text;
            ELSIF NEW.unit IS NOT NULL THEN
                INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id)
                SELECT NEW.unit, digest, 'hide', NEW.id::text
                FROM nora_attachment_digests(NEW.media_json) AS digest
                ON CONFLICT DO NOTHING;
            END IF;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER graph_media_message_hide
        AFTER INSERT OR UPDATE OF hidden_at, state, unit, media_json ON messages
        FOR EACH ROW EXECUTE FUNCTION nora_sync_hidden_message_media();
    """)


def _forget_trigger() -> None:
    op.execute("""
        CREATE FUNCTION nora_sync_forgotten_media() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            PERFORM pg_advisory_xact_lock(190203);
            IF TG_OP <> 'INSERT' THEN
                DELETE FROM graph_media_revocation
                WHERE owner_kind = 'forget' AND owner_id = OLD.id::text;
            END IF;
            IF TG_OP <> 'DELETE' AND NEW.state = 'live' THEN
                INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id)
                SELECT NEW.unit, digest, 'forget', NEW.id::text
                FROM nora_forgotten_message_media(NEW.unit, NEW.targets) AS digest
                ON CONFLICT DO NOTHING;
            END IF;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER graph_media_forget
        AFTER INSERT OR UPDATE OF targets, state, unit OR DELETE ON forget_request
        FOR EACH ROW EXECUTE FUNCTION nora_sync_forgotten_media();
    """)


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM graph_media_revocation)")):
        raise RuntimeError("media revocations are in use")
    op.execute("DROP TRIGGER graph_media_forget ON forget_request")
    op.execute("DROP TRIGGER graph_media_message_hide ON messages")
    op.execute("DROP FUNCTION nora_sync_forgotten_media()")
    op.execute("DROP FUNCTION nora_sync_hidden_message_media()")
    op.execute("DROP FUNCTION nora_media_revoked(text, text)")
    op.execute("DROP VIEW graph_media_revocation_candidates")
    op.execute("DROP FUNCTION nora_forgotten_message_media(text, text[])")
    op.execute("DROP FUNCTION nora_attachment_digests(text)")
    op.drop_table("graph_media_revocation")
