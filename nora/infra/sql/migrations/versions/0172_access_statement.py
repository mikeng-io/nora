"""Store access statements in Nora's record, reshape subject-wide blocks and add space scopes."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0172_access_statement"
down_revision = "0171_digital_activity"
branch_labels = None
depends_on = None

_SCOPE_CHECK_TABLES = (
    ("managed_membership", "ck_managed_membership_scope_kind"),
    ("managed_observation", "ck_managed_observation_scope_kind"),
    ("managed_scoped_name", "ck_managed_scoped_name_scope_kind"),
)


def _create_access_statement() -> None:
    op.create_table(
        "access_statement",
        sa.Column("subject_id", sa.Text, nullable=True),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("resource_kind", sa.Text, nullable=False),
        sa.Column("resource_key", sa.Text, nullable=False),
        sa.Column("effect", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("operation_id", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "subject_id",
            "action",
            "resource_kind",
            "resource_key",
            "effect",
            "source",
            name="uq_access_statement",
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint(
            "action IN ('speak','view','direct','manage_members','manage_grants','delegate')",
            name="ck_access_statement_action",
        ),
        sa.CheckConstraint(
            "resource_kind IN ('workspace','unit','space','group_room')",
            name="ck_access_statement_resource_kind",
        ),
        sa.CheckConstraint(
            "effect IN ('allow','deny')",
            name="ck_access_statement_effect",
        ),
        sa.CheckConstraint(
            "subject_id IS NOT NULL OR (effect = 'allow' AND action IN ('speak','view'))",
            name="ck_access_statement_anyone",
        ),
        sa.CheckConstraint(
            "action <> 'direct' OR (effect = 'allow' AND resource_kind = 'unit') "
            "OR (effect = 'deny' AND resource_kind IN ('unit','workspace'))",
            name="ck_access_statement_direct_resource",
        ),
        sa.CheckConstraint(
            "subject_id IS NULL OR "
            "(length(btrim(subject_id)) > 0 AND subject_id = btrim(subject_id))",
            name="ck_access_statement_subject_id",
        ),
        sa.CheckConstraint(
            "length(btrim(resource_key)) > 0 AND resource_key = btrim(resource_key)",
            name="ck_access_statement_resource_key",
        ),
        sa.CheckConstraint(
            "length(btrim(source)) > 0",
            name="ck_access_statement_source",
        ),
        sa.CheckConstraint(
            "length(btrim(operation_id)) > 0",
            name="ck_access_statement_operation_id",
        ),
    )
    op.execute(
        "CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE "
        "ON access_statement FOR EACH ROW "
        "EXECUTE FUNCTION nora_row_history("
        "'subject_id', 'action', 'resource_kind', 'resource_key', 'effect', 'source')"
    )
    op.execute(
        "CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE "
        "ON access_statement FOR EACH STATEMENT "
        "EXECUTE FUNCTION nora_row_history_refuse_truncate()"
    )


def _reshape_authority_block() -> None:
    op.execute("DROP TRIGGER IF EXISTS nora_row_history ON managed_authority_block")
    op.execute("DROP TRIGGER IF EXISTS nora_row_history_truncate ON managed_authority_block")
    op.drop_constraint("pk_managed_authority_block", "managed_authority_block", type_="primary")
    op.drop_column("managed_authority_block", "scope_kind")
    op.drop_column("managed_authority_block", "scope_id")
    op.drop_column("managed_authority_block", "reason")
    op.alter_column(
        "managed_authority_block",
        "person_id",
        new_column_name="subject_id",
        nullable=True,
    )
    op.execute(
        "DELETE FROM managed_authority_block a USING managed_authority_block b "
        "WHERE a.ctid < b.ctid AND a.subject_id IS NOT DISTINCT FROM b.subject_id"
    )
    op.execute(
        "ALTER TABLE managed_authority_block ADD CONSTRAINT uq_managed_authority_block_subject "
        "UNIQUE NULLS NOT DISTINCT (subject_id)"
    )
    op.create_check_constraint(
        "ck_managed_authority_block_subject_id",
        "managed_authority_block",
        "subject_id IS NULL OR (length(btrim(subject_id)) > 0 AND subject_id = btrim(subject_id))",
    )
    op.create_check_constraint(
        "ck_managed_authority_block_operation_id",
        "managed_authority_block",
        "length(btrim(operation_id)) > 0",
    )
    op.execute(
        "CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE "
        "ON managed_authority_block FOR EACH ROW "
        "EXECUTE FUNCTION nora_row_history('subject_id')"
    )
    op.execute(
        "CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE "
        "ON managed_authority_block FOR EACH STATEMENT "
        "EXECUTE FUNCTION nora_row_history_refuse_truncate()"
    )


def upgrade() -> None:
    _create_access_statement()
    _reshape_authority_block()
    for table, name in _SCOPE_CHECK_TABLES:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(
            name, table, "scope_kind IN ('workspace','unit','space','room')"
        )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM managed_authority_block")):
        raise RuntimeError("pending authority blocks must be reconciled before downgrade")
    for table, name in _SCOPE_CHECK_TABLES:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, "scope_kind IN ('workspace','unit','room')")

    op.drop_table("managed_authority_block")
    op.create_table(
        "managed_authority_block",
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("scope_kind", sa.Text, nullable=False),
        sa.Column("scope_id", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("operation_id", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint(
            "person_id", "scope_kind", "scope_id", name="pk_managed_authority_block"
        ),
    )
    op.execute(
        "CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE "
        "ON managed_authority_block FOR EACH ROW "
        "EXECUTE FUNCTION nora_row_history('person_id', 'scope_kind', 'scope_id')"
    )
    op.execute(
        "CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE "
        "ON managed_authority_block FOR EACH STATEMENT "
        "EXECUTE FUNCTION nora_row_history_refuse_truncate()"
    )

    op.drop_table("access_statement")
    op.execute("DELETE FROM row_history WHERE table_name = 'access_statement'")
