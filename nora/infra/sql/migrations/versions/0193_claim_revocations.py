"""Maintain the indexed claim revocation projection while old readers run."""

import sqlalchemy as sa
from alembic import op

revision = "0193_claim_revocations"
down_revision = "0192_replay_ready"
branch_labels = None
depends_on = None


def _projection() -> None:
    op.execute("""
        CREATE FUNCTION nora_graph_claim_family(p_unit text, p_id text) RETURNS SETOF text
        LANGUAGE sql STABLE STRICT AS $$
            WITH RECURSIVE preceding(id) AS (
                SELECT id FROM claim WHERE unit = p_unit AND id = p_id
                UNION
                SELECT c.replaces FROM claim c JOIN preceding p ON c.id = p.id
                 WHERE c.unit = p_unit AND c.replaces IS NOT NULL
            ), family(id) AS (
                SELECT id FROM preceding
                UNION
                SELECT c.id FROM claim c JOIN family f ON c.replaces = f.id
                 WHERE c.unit = p_unit
            )
            SELECT id FROM family
        $$
    """)
    op.execute("""
        CREATE FUNCTION nora_graph_refresh_claim_revocation(p_unit text, p_id text)
        RETURNS void LANGUAGE plpgsql VOLATILE STRICT AS $$
        DECLARE
            members text[];
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended(p_unit, 190193));
            SELECT array_agg(graph_id) INTO members
              FROM nora_graph_claim_family(p_unit, p_id) AS member(graph_id);
            IF members IS NULL THEN RETURN; END IF;
            IF EXISTS (SELECT FROM claim
                       WHERE unit = p_unit AND id = ANY(members) AND state = 'hidden')
            OR EXISTS (SELECT FROM forget_request
                       WHERE unit = p_unit AND state = 'live' AND targets && members) THEN
                INSERT INTO graph_claim_revocation(unit, graph_id)
                  SELECT p_unit, unnest(members) ON CONFLICT DO NOTHING;
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = ANY(members);
            ELSE
                DELETE FROM graph_claim_revocation
                  WHERE unit = p_unit AND graph_id = ANY(members);
            END IF;
        END
        $$
    """)


def _claim_triggers() -> None:
    op.execute("""
        CREATE FUNCTION nora_graph_inherit_claim_hide() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NEW; END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended(NEW.unit, 190193));
            IF NEW.state = 'live' AND (
                EXISTS (SELECT FROM graph_claim_revocation
                         WHERE unit = NEW.unit AND graph_id = NEW.replaces)
                OR nora_graph_revoked(NEW.unit, NEW.replaces)
            ) THEN
                NEW.state := 'hidden';
            END IF;
            RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER graph_claim_revocation_inherit BEFORE INSERT ON claim FOR EACH ROW
        EXECUTE FUNCTION nora_graph_inherit_claim_hide()
    """)
    op.execute("""
        CREATE FUNCTION nora_graph_sync_claim_revocation() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF current_setting('nora.row_history', true) <> 'off'
               OR current_setting('nora.row_history', true) IS NULL THEN
                PERFORM nora_graph_refresh_claim_revocation(NEW.unit, NEW.id);
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER graph_claim_revocation_insert AFTER INSERT ON claim FOR EACH ROW
        EXECUTE FUNCTION nora_graph_sync_claim_revocation()
    """)
    op.execute("""
        CREATE TRIGGER graph_claim_revocation_update AFTER UPDATE OF state ON claim FOR EACH ROW
        WHEN (OLD.state IS DISTINCT FROM NEW.state
              AND (OLD.state = 'hidden' OR NEW.state = 'hidden'))
        EXECUTE FUNCTION nora_graph_sync_claim_revocation()
    """)


def _forget_trigger() -> None:
    op.execute("""
        CREATE FUNCTION nora_graph_sync_forget_revocation() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            previous text[];
            next_targets text[];
            target_unit text;
            target_id text;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            IF TG_OP <> 'INSERT' AND OLD.state = 'live' THEN
                previous := OLD.targets;
            END IF;
            IF TG_OP <> 'DELETE' AND NEW.state = 'live' THEN
                next_targets := NEW.targets;
            END IF;
            target_unit := CASE WHEN TG_OP = 'DELETE' THEN OLD.unit ELSE NEW.unit END;
            FOR target_id IN SELECT DISTINCT unnest(previous || next_targets) ORDER BY 1 LOOP
                PERFORM nora_graph_refresh_claim_revocation(target_unit, target_id);
            END LOOP;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER graph_claim_revocation_forget
        AFTER INSERT OR UPDATE OF state, targets OR DELETE ON forget_request FOR EACH ROW
        EXECUTE FUNCTION nora_graph_sync_forget_revocation()
    """)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.create_table(
        "graph_claim_revocation",
        sa.Column("unit", sa.Text, primary_key=True),
        sa.Column("graph_id", sa.Text, primary_key=True),
    )
    _projection()
    _claim_triggers()
    _forget_trigger()


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("DROP TRIGGER graph_claim_revocation_forget ON forget_request")
    for trigger in ("update", "insert", "inherit"):
        op.execute(f"DROP TRIGGER graph_claim_revocation_{trigger} ON claim")
    op.execute("DROP FUNCTION nora_graph_sync_forget_revocation()")
    op.execute("DROP FUNCTION nora_graph_sync_claim_revocation()")
    op.execute("DROP FUNCTION nora_graph_inherit_claim_hide()")
    op.execute("DROP FUNCTION nora_graph_refresh_claim_revocation(text, text)")
    op.execute("DROP FUNCTION nora_graph_claim_family(text, text)")
    op.drop_table("graph_claim_revocation")
