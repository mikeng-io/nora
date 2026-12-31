"""Drop the table of who was held back while a change of access was being published elsewhere.

Nothing is published, and the release before this one neither reads nor writes it, so that one still
starts and works on this schema. Older releases read it with every question of access."""

from __future__ import annotations

from alembic import op

revision = "0251_no_authority_block"
down_revision = "0250_access_reader_statements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE managed_authority_block")
    op.execute("DELETE FROM row_history WHERE table_name = 'managed_authority_block'")


def downgrade() -> None:
    """Empty, as nobody waits for a change that is not published."""
    op.execute("""
        CREATE TABLE managed_authority_block (
            subject_id text, operation_id text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_managed_authority_block_subject UNIQUE NULLS NOT DISTINCT (subject_id),
            CONSTRAINT ck_managed_authority_block_subject_id CHECK (
                subject_id IS NULL
                OR length(btrim(subject_id)) > 0 AND subject_id = btrim(subject_id)),
            CONSTRAINT ck_managed_authority_block_operation_id CHECK (
                length(btrim(operation_id)) > 0))""")
    op.execute("CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE "
               "ON managed_authority_block FOR EACH ROW "
               "EXECUTE FUNCTION nora_row_history('subject_id')")
    op.execute("CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE "
               "ON managed_authority_block FOR EACH STATEMENT "
               "EXECUTE FUNCTION nora_row_history_refuse_truncate()")
