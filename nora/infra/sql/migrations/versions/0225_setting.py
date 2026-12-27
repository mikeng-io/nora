"""Add `setting`: one typed value for each declared setting that is set, with the operation that
set it. The table starts empty, and nothing reads it until config.toml says so.
"""

from __future__ import annotations

from alembic import op

revision = "0225_setting"
down_revision = "0224_source_health_stretch"
branch_labels = None
depends_on = None

_TABLE = """
CREATE TABLE setting (
    name TEXT NOT NULL,
    text_value TEXT,
    number_value NUMERIC,
    flag_value BOOLEAN,
    operation_id TEXT NOT NULL,
    PRIMARY KEY (name),
    CONSTRAINT setting_operation_fkey FOREIGN KEY (operation_id)
        REFERENCES managed_operation (operation_id) ON DELETE RESTRICT,
    CONSTRAINT ck_setting_name CHECK (btrim(name) <> ''),
    CONSTRAINT ck_setting_one_value
        CHECK (num_nonnulls(text_value, number_value, flag_value) = 1)
);
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON setting
    FOR EACH ROW EXECUTE FUNCTION nora_row_history('name');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON setting
    FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
"""


def upgrade() -> None:
    op.get_bind().exec_driver_sql(_TABLE)


def downgrade() -> None:
    op.drop_table("setting")
