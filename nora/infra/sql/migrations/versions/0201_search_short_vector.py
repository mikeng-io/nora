"""Store the indexed vector prefix beside graph search's scope planes."""

from alembic import op

revision = "0201_search_short_vector"
down_revision = "0200_search_lineage_ready"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("ALTER TABLE graph_search ADD COLUMN embedding_prefix halfvec(256)")
    op.execute("ALTER TABLE graph_search ALTER COLUMN embedding_prefix SET STORAGE PLAIN")
    op.execute("""
        CREATE FUNCTION nora_graph_search_short_vector() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            NEW.embedding_prefix := subvector(NEW.embedding, 1, 256)::halfvec(256);
            RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER graph_search_short_vector
        BEFORE INSERT OR UPDATE OF embedding, embedding_prefix ON graph_search
        FOR EACH ROW EXECUTE FUNCTION nora_graph_search_short_vector()
    """)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("DROP TRIGGER graph_search_short_vector ON graph_search")
    op.execute("DROP FUNCTION nora_graph_search_short_vector()")
    op.execute("ALTER TABLE graph_search DROP COLUMN embedding_prefix")
